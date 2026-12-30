"""M14-01 `.crucible-export.json` sidecar probing and DB verification.

External trainers (such as AI-Toolkit) record the dataset folder path in their
config — sometimes with mixed Windows/POSIX slashes. For Kohya and AI-Toolkit
exports Crucible writes `.crucible-export.json` directly inside the concept
folder alongside the images, whereas for Plain exports Crucible writes it in
`output_dir/` one level above `output_dir/images/`. This module probes
`<folder>/.crucible-export.json` first and then
`<folder.parent>/.crucible-export.json`, validates schema v1 within a 64 KB cap,
and verifies every referenced ID against Crucible's live database so dangling
IDs from deleted datasets, exports, or snapshots are never trusted.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.chat import ChatImageSet
from backend.models.dataset import Dataset
from backend.models.dataset_export import DatasetExport
from backend.models.versioning import DatasetVersion
from backend.services.training.types import SidecarLink

logger = logging.getLogger(__name__)

EXPORT_SIDECAR_FILENAME = ".crucible-export.json"
EXPORT_SIDECAR_SCHEMA_VERSION = 1
MAX_SIDECAR_BYTES = 64 * 1024


def _normalize_folder_candidates(dataset_folder_raw: str) -> list[Path]:
    """Normalize mixed slashes and build ordered candidate directories to probe.

    Handles both native OS paths and Windows-style backslashes when tested on
    POSIX hosts.
    """
    raw = (dataset_folder_raw or "").strip()
    if not raw or "\x00" in raw:
        return []

    primary = Path(raw)
    candidates: list[Path] = []
    if primary.exists():
        folder = primary
    elif "\\" in raw:
        alt = Path(raw.replace("\\", "/"))
        folder = alt if alt.exists() else primary
    else:
        folder = primary

    candidates.append(folder)
    parent = folder.parent
    if parent != folder:
        candidates.append(parent)
    return candidates


def _read_valid_sidecar(sidecar_path: Path) -> dict[str, Any] | None:
    """Read and validate one `.crucible-export.json` file, or return None."""
    try:
        if not sidecar_path.is_file():
            return None
        size = sidecar_path.stat().st_size
        if size > MAX_SIDECAR_BYTES:
            logger.warning(
                "Skipping oversized export sidecar %s (%d > %d bytes)",
                sidecar_path,
                size,
                MAX_SIDECAR_BYTES,
            )
            return None
        raw_text = sidecar_path.read_text(encoding="utf-8")
        doc = json.loads(raw_text)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        logger.debug("Ignoring unreadable export sidecar %s: %s", sidecar_path, exc)
        return None

    if not isinstance(doc, dict):
        return None
    version = doc.get("schema_version")
    if isinstance(version, bool) or version != EXPORT_SIDECAR_SCHEMA_VERSION:
        return None
    return doc


def probe_crucible_sidecar(dataset_folder_raw: str) -> tuple[dict[str, Any] | None, Path | None]:
    """Probe `<folder>/.crucible-export.json` then `<folder.parent>/.crucible-export.json`.

    Returns `(parsed_dict, sidecar_path)` for the first valid schema v1 sidecar
    found, or `(None, None)` if none exists or none is valid.
    """
    for directory in _normalize_folder_candidates(dataset_folder_raw):
        candidate = directory / EXPORT_SIDECAR_FILENAME
        doc = _read_valid_sidecar(candidate)
        if doc is not None:
            return (doc, candidate)
    return (None, None)


def _opt_str(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def _opt_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


async def resolve_sidecar_link(
    db: AsyncSession,
    raw_sidecar: dict[str, Any] | None,
    probed_path: Path | None,
) -> SidecarLink | None:
    """Verify sidecar IDs against Crucible's DB and return a populated `SidecarLink`.

    Never returns dangling IDs: if a referenced `DatasetExport`, `Dataset`,
    `DatasetVersion`, or `ChatImageSet` no longer exists in the DB, that field
    is cleared to `None` and the corresponding `matched_*` boolean is `False`.
    """
    if raw_sidecar is None:
        return None

    raw_export_id = _opt_str(raw_sidecar.get("export_id"))
    raw_dataset_id = _opt_str(raw_sidecar.get("dataset_id"))
    raw_version_id = _opt_str(raw_sidecar.get("version_id"))
    version_dirty = _opt_bool(raw_sidecar.get("version_dirty"))
    raw_image_set_id = _opt_str(raw_sidecar.get("image_set_id"))
    image_set_part = _opt_str(raw_sidecar.get("image_set_part"))
    export_kind = _opt_str(raw_sidecar.get("export_kind"))
    image_count = _opt_int(raw_sidecar.get("image_count"))
    stale = raw_sidecar.get("stale") is True

    # 1. Verify DatasetExport (scalar columns only — never hydrate `image_ids`).
    matched_export = False
    resolved_export_id: str | None = None
    candidate_dataset_id = raw_dataset_id
    candidate_version_id = raw_version_id
    candidate_image_set_id = raw_image_set_id

    if raw_export_id:
        exp_row = (
            await db.execute(
                select(
                    DatasetExport.id,
                    DatasetExport.dataset_id,
                    DatasetExport.version_id,
                    DatasetExport.version_dirty,
                    DatasetExport.image_set_id,
                    DatasetExport.image_set_part,
                    DatasetExport.export_kind,
                    DatasetExport.image_count,
                ).where(DatasetExport.id == raw_export_id)
            )
        ).first()
        if exp_row is not None:
            matched_export = True
            resolved_export_id = exp_row.id
            candidate_dataset_id = exp_row.dataset_id
            candidate_version_id = exp_row.version_id
            version_dirty = exp_row.version_dirty
            candidate_image_set_id = exp_row.image_set_id
            image_set_part = exp_row.image_set_part
            export_kind = exp_row.export_kind
            image_count = exp_row.image_count

    # 2. Verify Dataset exists.
    matched_dataset = False
    resolved_dataset_id: str | None = None
    dataset_name: str | None = None
    if candidate_dataset_id:
        ds_row = (
            await db.execute(
                select(Dataset.id, Dataset.name).where(Dataset.id == candidate_dataset_id)
            )
        ).first()
        if ds_row is not None:
            matched_dataset = True
            resolved_dataset_id = ds_row.id
            dataset_name = ds_row.name

    # 3. Verify DatasetVersion exists (and belongs to the matched dataset when known).
    resolved_version_id: str | None = None
    version_name: str | None = None
    if candidate_version_id:
        ver_stmt = select(DatasetVersion.id, DatasetVersion.name).where(
            DatasetVersion.id == candidate_version_id
        )
        if resolved_dataset_id is not None:
            ver_stmt = ver_stmt.where(DatasetVersion.dataset_id == resolved_dataset_id)
        ver_row = (await db.execute(ver_stmt)).first()
        if ver_row is not None:
            resolved_version_id = ver_row.id
            version_name = ver_row.name

    # 4. Verify ChatImageSet exists so no dangling set ID leaks.
    resolved_image_set_id: str | None = None
    resolved_image_set_part: str | None = None
    if candidate_image_set_id:
        set_stmt = select(ChatImageSet.id).where(ChatImageSet.id == candidate_image_set_id)
        if resolved_dataset_id is not None:
            set_stmt = set_stmt.where(ChatImageSet.dataset_id == resolved_dataset_id)
        if (await db.execute(set_stmt)).scalar_one_or_none() is not None:
            resolved_image_set_id = candidate_image_set_id
            resolved_image_set_part = image_set_part

    return SidecarLink(
        export_id=resolved_export_id,
        dataset_id=resolved_dataset_id,
        dataset_name=dataset_name,
        version_id=resolved_version_id,
        version_name=version_name,
        version_dirty=version_dirty,
        image_set_id=resolved_image_set_id,
        image_set_part=resolved_image_set_part,
        export_kind=export_kind,
        image_count=image_count,
        stale=stale,
        matched_export=matched_export,
        matched_dataset=matched_dataset,
        sidecar_path=str(probed_path) if probed_path is not None else None,
    )
