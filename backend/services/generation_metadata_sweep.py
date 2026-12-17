"""Re-read ComfyUI generation metadata that an older parser wrote.

`comfy_metadata.COMFY_PARSER_VERSION` is stamped on every ComfyUI result. At startup
this sweep finds rows below the current version and re-extracts them from the file,
so the gallery and the analyst see the corrected prompt without anyone opening each
image (the detail route re-reads one image on demand as well). Never fatal.

The scan reads each ComfyUI row's JSON, which is large (~55 KB a row), so it runs
once per parser version: a clean finish records the version in
`ThresholdSettings.comfy_metadata_swept`, and later starts skip the scan. A row it
could not re-read (its file is gone, out of the tree, or carries no chunks) stays at
the old version, and the detail route re-reads it if the file ever comes back. A
failed sweep records nothing, so the next start tries again, and so does one that
could reach none of the files it needed (an unmounted share).
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import func, select, update

from backend import database
from backend.config import settings
from backend.models import Image
from backend.models.threshold_settings import ThresholdSettings
from backend.services.comfy_metadata import COMFY_PARSER_VERSION
from backend.services.threshold_service import DEFAULTS
from backend.services.image_service import extract_generation_metadata
from backend.utils import contained_path

log = logging.getLogger(__name__)

BATCH = 200


def _source():
    return func.json_extract(Image.generation_metadata, "$.source")


def _version():
    return func.coalesce(func.json_extract(Image.generation_metadata, "$.parser_version"), 1)


async def reparse_stale_comfy_metadata(session_factory=None) -> int:
    """Re-read every stale ComfyUI row; returns how many were updated. Never raises."""
    factory = session_factory or database.AsyncSessionLocal
    loop = asyncio.get_running_loop()
    updated = 0
    unreachable = 0
    last_id = ""
    try:
        async with factory() as session:
            row = await session.get(ThresholdSettings, 1)
            if row is not None and row.comfy_metadata_swept >= COMFY_PARSER_VERSION:
                return 0
        while True:
            async with factory() as session:
                rows = (await session.execute(
                    select(Image.id, Image.file_path)
                    .where(_source() == "comfyui", _version() < COMFY_PARSER_VERSION, Image.id > last_id)
                    .order_by(Image.id).limit(BATCH)
                )).all()
                if not rows:
                    break
                last_id = rows[-1][0]
                jobs = []
                for image_id, file_path in rows:
                    src = contained_path(file_path, settings.datasets_dir, context="comfy_metadata_sweep", ident=image_id)
                    if src is not None and src.is_file():
                        jobs.append((image_id, loop.run_in_executor(None, extract_generation_metadata, str(src))))
                    else:
                        unreachable += 1
                for image_id, fut in jobs:
                    try:
                        meta = await fut
                    except Exception:
                        continue
                    if not isinstance(meta, dict) or meta.get("source") != "comfyui":
                        continue
                    res = await session.execute(
                        update(Image)
                        .where(Image.id == image_id, _source() == "comfyui", _version() < COMFY_PARSER_VERSION)
                        # Not an edit of the image: leave `updated_at` as it was.
                        .values(generation_metadata=meta, updated_at=Image.updated_at)
                    )
                    updated += res.rowcount or 0
                await session.commit()
        if unreachable and not updated:
            # Every stale file was out of reach: most likely the datasets folder is a
            # share or drive that is not mounted yet. Recording the version now would
            # leave every row stale for good, so the next start tries again.
            log.warning("ComfyUI metadata re-read found none of %d files; will retry next start", unreachable)
            return 0
        async with factory() as session:
            row = await session.get(ThresholdSettings, 1)
            if row is None:
                row = ThresholdSettings(**DEFAULTS)
                session.add(row)
            row.comfy_metadata_swept = COMFY_PARSER_VERSION
            await session.commit()
    except Exception:
        log.exception("ComfyUI metadata re-read failed")
    if updated:
        log.info("Re-read generation metadata for %d ComfyUI images", updated)
    return updated
