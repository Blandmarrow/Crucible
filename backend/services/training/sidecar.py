"""M14-01 `.crucible-export.json` sidecar probing and DB verification.

External trainers (such as AI-Toolkit and Kohya) record the dataset folder path
in their config — sometimes with mixed Windows/POSIX slashes. This module probes:
1. `<folder>/.crucible-export.json`
2. Immediate sorted child directories of `<folder>` matching `^\\d+_.+` (Kohya
   concept folders under `train_data_dir`), linking only when exactly one valid
   sidecar is found and stopping without falling through when multiple match
3. `<folder.parent>/.crucible-export.json`

Validates schema v1 within a 64 KB cap and verifies every referenced ID against
Crucible's live database so dangling IDs from deleted datasets, exports, or
snapshots are never trusted.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.chat import ChatImageSet
from backend.models.dataset import Dataset
from backend.models.dataset_export import DatasetExport
from backend.models.versioning import DatasetVersion
from backend.services.training.types import ParsedRun, SidecarLink

logger = logging.getLogger(__name__)

EXPORT_SIDECAR_FILENAME = ".crucible-export.json"
EXPORT_SIDECAR_SCHEMA_VERSION = 1
MAX_SIDECAR_BYTES = 64 * 1024
_KOHYA_CONCEPT_DIR_RE = re.compile(r"^\d+_.+")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _resolve_folder_path(dataset_folder_raw: str) -> Path | None:
    """Normalize mixed slashes for native OS or Windows-style backslash paths."""
    raw = (dataset_folder_raw or "").strip()
    if not raw or "\x00" in raw:
        return None
    primary = Path(raw)
    if primary.exists():
        return primary
    if "\\" in raw:
        alt = Path(raw.replace("\\", "/"))
        if alt.exists():
            return alt
    return primary


def _normalize_folder_candidates(dataset_folder_raw: str) -> list[Path]:
    """Build ordered `(folder, parent)` candidate directories (legacy helper)."""
    folder = _resolve_folder_path(dataset_folder_raw)
    if folder is None:
        return []
    candidates = [folder]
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
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        logger.debug("Ignoring unreadable export sidecar %s: %s", sidecar_path, exc)
        return None

    if not isinstance(doc, dict):
        return None
    version = doc.get("schema_version")
    if isinstance(version, bool) or version != EXPORT_SIDECAR_SCHEMA_VERSION:
        return None
    return doc


def probe_crucible_sidecar(dataset_folder_raw: str) -> tuple[dict[str, Any] | None, Path | None]:
    """Probe `<folder>`, immediate Kohya `N_name` children, then `<folder.parent>`.

    Returns `(parsed_dict, sidecar_path)` for the first valid schema v1 sidecar
    found, or `(None, None)` if none exists, none is valid, or multiple Kohya
    concept subdirectories contain valid sidecars.
    """
    folder = _resolve_folder_path(dataset_folder_raw)
    if folder is None:
        return (None, None)

    direct = folder / EXPORT_SIDECAR_FILENAME
    doc = _read_valid_sidecar(direct)
    if doc is not None:
        return (doc, direct)

    if folder.is_dir():
        try:
            children = sorted(folder.iterdir(), key=lambda p: p.name)
        except OSError:
            children = []
        concept_matches: list[tuple[dict[str, Any], Path]] = []
        for child in children:
            if not _KOHYA_CONCEPT_DIR_RE.match(child.name) or not child.is_dir():
                continue
            candidate = child / EXPORT_SIDECAR_FILENAME
            child_doc = _read_valid_sidecar(candidate)
            if child_doc is not None:
                concept_matches.append((child_doc, candidate))
        if len(concept_matches) == 1:
            return concept_matches[0]
        if len(concept_matches) > 1:
            return (None, None)

    parent = folder.parent
    if parent != folder:
        parent_candidate = parent / EXPORT_SIDECAR_FILENAME
        parent_doc = _read_valid_sidecar(parent_candidate)
        if parent_doc is not None:
            return (parent_doc, parent_candidate)
    return (None, None)


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def is_sidecar_newer_than_run(
    sidecar_created_at: datetime | None,
    earliest_file_mtime_ns: int | None,
    *,
    tolerance_ms: int = 50,
) -> bool:
    """Return True if the export sidecar post-dates the run's earliest file (+ tolerance)."""
    if sidecar_created_at is None or earliest_file_mtime_ns is None:
        return False
    sidecar_utc = (
        sidecar_created_at.replace(tzinfo=timezone.utc)
        if sidecar_created_at.tzinfo is None
        else sidecar_created_at.astimezone(timezone.utc)
    )
    delta = sidecar_utc - _EPOCH_UTC
    sidecar_ns = (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
    return sidecar_ns > earliest_file_mtime_ns + tolerance_ms * 1_000_000


def sidecar_auto_link_warning(
    link: SidecarLink | None,
    earliest_file_mtime_ns: int | None,
    *,
    preview: bool,
) -> str | None:
    """Return a skip warning when a sidecar should not auto-link, else None."""
    if link is None:
        return None
    action = "import will not auto-link this export" if preview else "skipped auto-linking export"
    if link.stale:
        return f"Export sidecar is marked stale; {action}"
    if is_sidecar_newer_than_run(link.created_at, earliest_file_mtime_ns):
        return (
            "Export sidecar was created after this training run's earliest file; "
            f"{action}"
        )
    return None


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
    created_at = _parse_iso_utc(raw_sidecar.get("created_at"))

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
        created_at=created_at,
    )


async def probe_sidecar_for_folders(
    db: AsyncSession,
    dataset_folders: tuple[str, ...],
    *,
    dataset_id: str,
) -> SidecarLink | None:
    """Probe candidate dataset folders for `.crucible-export.json` (M14-01)."""
    if not dataset_folders:
        return None
    loop = asyncio.get_running_loop()
    first_matched: SidecarLink | None = None
    first_found: SidecarLink | None = None

    for raw_folder in dataset_folders:
        raw_sidecar, probed_path = await loop.run_in_executor(
            None, probe_crucible_sidecar, raw_folder
        )
        if raw_sidecar is None:
            continue
        link = await resolve_sidecar_link(db, raw_sidecar, probed_path)
        if link is None:
            continue
        if link.matched_dataset and link.dataset_id == dataset_id:
            return link
        if first_matched is None and (link.matched_export or link.matched_dataset):
            first_matched = link
        if first_found is None:
            first_found = link

    return first_matched or first_found


async def resolve_import_links(
    db: AsyncSession,
    dataset_id: str,
    parsed: ParsedRun,
    *,
    export_id: str | None,
    version_id: str | None,
    version_dirty: bool | None,
    explicit_export: DatasetExport | None,
    export_id_explicit: bool = False,
    version_id_explicit: bool = False,
    version_dirty_explicit: bool = False,
) -> tuple[str | None, str | None, bool | None, list[str]]:
    """Resolve effective `(export_id, version_id, version_dirty, warnings)` for an import."""
    warnings: list[str] = []
    if explicit_export is not None:
        eff_version_id = version_id if version_id_explicit else (
            version_id if version_id is not None else explicit_export.version_id
        )
        if (
            eff_version_id is not None
            and explicit_export.version_id is not None
            and eff_version_id != explicit_export.version_id
        ):
            warnings.append(
                "Selected export belongs to a different snapshot than the selected version_id"
            )
            eff_dirty = version_dirty if version_dirty_explicit else None
        elif version_id_explicit and eff_version_id is None:
            eff_dirty = version_dirty if version_dirty_explicit else None
        else:
            eff_dirty = version_dirty if version_dirty_explicit else (
                version_dirty if version_dirty is not None else explicit_export.version_dirty
            )
        return export_id, eff_version_id, eff_dirty, warnings

    if export_id_explicit and version_id_explicit:
        return None, version_id, version_dirty, warnings

    link = await probe_sidecar_for_folders(db, parsed.dataset_folders, dataset_id=dataset_id)
    if link is not None and link.matched_dataset and link.dataset_id == dataset_id:
        skip_warning = sidecar_auto_link_warning(link, parsed.earliest_file_mtime_ns, preview=False)
        if skip_warning is not None:
            if not export_id_explicit:
                warnings.append(skip_warning)
        elif version_id is not None and (
            (link.matched_export and link.version_id != version_id)
            or (link.version_id is not None and link.version_id != version_id)
        ):
            if not export_id_explicit:
                warnings.append(
                    "Export sidecar belongs to a different snapshot than the selected version_id; "
                    "skipped auto-linking export"
                )
        else:
            if not export_id_explicit and link.matched_export and link.export_id is not None:
                export_id = link.export_id
            if not version_id_explicit and version_id is None and link.version_id is not None:
                version_id = link.version_id
            if (
                not version_dirty_explicit
                and version_dirty is None
                and link.version_dirty is not None
                and (not version_id_explicit or version_id == link.version_id)
            ):
                version_dirty = link.version_dirty
    return export_id, version_id, version_dirty, warnings
