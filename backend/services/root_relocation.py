"""Automatic dataset-path relocation after moving the Crucible folder.

Every dataset, image, video, thumbnail, poster and snapshot row in SQLite stores
an absolute path under `settings.datasets_dir` (`PATH_COLUMNS` in
`services/root_spelling.py`). When a user moves the Crucible installation folder
(or moves `data/datasets` and updates `DATASETS_DIR`), those stored paths still
name the old folder, so every serve/edit route fails the containment guard even
though the files moved right alongside the database.

`relocate_datasets_root`, called from `main.py`'s lifespan right after
`settle_root_spelling` and before the orphan sweep, repairs this automatically
when — and ONLY when — every safety check proves the dataset tree really moved
to `settings.datasets_dir`:

1. Every `Dataset.folder_path` is a native absolute path on this OS and shares
   one single parent directory `old_root` (no mixed roots, no foreign-OS paths).
2. `old_root` genuinely differs from `target_root` (not the same path and not
   `os.path.samefile`, which belongs to `root_spelling.py`).
3. `target_root` exists, and for every dataset row `<slug>` both
   `target_root / <slug>` and `target_root / <slug> / "images"` exist on disk.
4. For every dataset that has `Image` or `Video` rows in the database, sampled
   stored files (up to 10 images + 10 videos per dataset, first and last by id)
   rebased onto `target_root` exist on disk (at least one file and >= 50% of
   the sample), proving the folder holds the matching dataset rather than an
   unrelated folder with the same slug name.
5. An integrity-checked named backup (`backups/<stem>.pre-relocate.db`, outside
   the rotating backup pool) succeeds before any row is written.

Any failed check leaves every row untouched so the orphan sweep's existing
refusals fire safely. `updated_at` is preserved across the rewrite.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from sqlalchemy import select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from backend import utils
from backend.config import settings
from backend.models import Dataset, Image, Video
from backend.services.root_spelling import PATH_COLUMNS, _same_folder, _separators
from backend.utils import chunked

logger = logging.getLogger(__name__)

BACKUP_TAG = "relocate"

# How many rows from each end (first + last by id) to sample per dataset when
# proving on-disk file content matches the database.
_SAMPLE_EACH_END = 5


def _root_key(path_str: str) -> str:
    s = path_str.replace(os.altsep, os.sep) if os.altsep else path_str
    return s.casefold() if utils.PATHS_FOLD_CASE else s


def _is_native_abs(path_str: str) -> bool:
    if not path_str:
        return False
    return Path(path_str).is_absolute()


def rebase_path(value: str | None, old_root: str, target_root: str) -> str | None:
    """Rewrite `value` from `old_root` onto `target_root`, or None if outside `old_root`.

    Respects directory boundaries so `<old_root>X/...` never matches `<old_root>`.
    Matches `old_root` case-insensitively when `utils.PATHS_FOLD_CASE` is True,
    exact otherwise.
    """
    if not value or not old_root or len(value) <= len(old_root):
        return None
    head = value[: len(old_root)]
    if _root_key(head) != _root_key(old_root):
        return None
    seps = _separators()
    if old_root.endswith(seps):
        rel = value[len(old_root):].lstrip("".join(seps))
    else:
        if value[len(old_root)] not in seps:
            return None
        rel = value[len(old_root) + 1:]
    if not rel:
        return None
    if target_root.endswith(seps):
        return target_root + rel
    return target_root + os.sep + rel


def _take_backup() -> Path:
    from backend.services.db_maintenance import write_named_backup_sync

    return write_named_backup_sync(BACKUP_TAG)


async def _sample_dataset_files(db: AsyncSession, dataset_id: str) -> list[str]:
    """Return up to 2*_SAMPLE_EACH_END image paths + 2*_SAMPLE_EACH_END video paths."""
    sampled: list[str] = []
    seen: set[str] = set()
    for model in (Image, Video):
        first_rows = (
            await db.execute(
                select(model.file_path)
                .where(model.dataset_id == dataset_id, model.file_path.is_not(None))
                .order_by(model.id.asc())
                .limit(_SAMPLE_EACH_END)
            )
        ).scalars().all()
        last_rows = (
            await db.execute(
                select(model.file_path)
                .where(model.dataset_id == dataset_id, model.file_path.is_not(None))
                .order_by(model.id.desc())
                .limit(_SAMPLE_EACH_END)
            )
        ).scalars().all()
        for p in (*first_rows, *last_rows):
            if p and p not in seen:
                seen.add(p)
                sampled.append(p)
    return sampled


async def relocate_datasets_root(
    db: AsyncSession,
    target_root: Path | None = None,
) -> int | None:
    """Rebase stored dataset paths onto `target_root` (default `settings.datasets_dir`)
    when the install or datasets folder was moved.

    Returns the number of row-column updates written (0 when nothing needed or
    conditions were not met), or None when relocation was eligible but declined
    because the pre-relocation database backup failed.
    """
    target = target_root if target_root is not None else settings.datasets_dir
    if not target.is_absolute():
        logger.warning(
            "Dataset relocation skipped: target datasets root %r is not an absolute path",
            str(target),
        )
        return 0
    target_str = str(target)

    ds_rows = (await db.execute(select(Dataset.id, Dataset.folder_path))).all()
    if not ds_rows:
        await db.rollback()
        return 0

    # Gate 1: every dataset folder_path must be a native absolute path sharing one parent.
    parent_by_key: dict[str, str] = {}
    ds_slugs: list[tuple[str, str]] = []
    for ds_id, fp in ds_rows:
        if not _is_native_abs(fp):
            await db.rollback()
            logger.debug("Dataset relocation skipped: non-native path %r", fp)
            return 0
        p = Path(fp)
        parent_str = str(p.parent)
        slug = p.name
        if not slug or parent_str == fp:
            await db.rollback()
            logger.debug("Dataset relocation skipped: malformed dataset path %r", fp)
            return 0
        parent_by_key.setdefault(_root_key(parent_str), parent_str)
        ds_slugs.append((ds_id, slug))

    if len(parent_by_key) != 1:
        await db.rollback()
        logger.debug(
            "Dataset relocation skipped: datasets span %d distinct parent directories",
            len(parent_by_key),
        )
        return 0

    old_root_key, old_root = next(iter(parent_by_key.items()))

    # Gate 2: root must genuinely differ (case-only drift belongs to root_spelling).
    if old_root_key == _root_key(target_str) or _same_folder(old_root, target_str):
        await db.rollback()
        return 0

    # Gate 3: every dataset folder + its images/ subdir must exist under target_root.
    if not target.is_dir():
        await db.rollback()
        return 0
    for _ds_id, slug in ds_slugs:
        ds_dir = target / slug
        if not ds_dir.is_dir() or not (ds_dir / "images").is_dir():
            await db.rollback()
            logger.warning(
                "Dataset relocation skipped (%s -> %s): expected folder %s was not found",
                old_root, target_str, ds_dir / "images",
            )
            return 0

    # Gate 4: verify sampled image/video files actually exist at their rebased paths.
    # For a dataset with 0 images and 0 videos in DB, also refuse if target's images/
    # folder holds files (prevents adopting another install's populated dataset of the same name).
    for ds_id, slug in ds_slugs:
        sampled = await _sample_dataset_files(db, ds_id)
        if not sampled:
            images_dir = target / slug / "images"
            try:
                has_files = any(p.is_file() for p in images_dir.iterdir())
            except OSError:
                has_files = True
            if has_files:
                await db.rollback()
                logger.warning(
                    "Dataset relocation skipped (%s -> %s): empty dataset '%s' points at "
                    "non-empty folder %s",
                    old_root, target_str, slug, images_dir,
                )
                return 0
            continue
        matched = 0
        for raw in sampled:
            rebased = rebase_path(raw, old_root, target_str)
            if rebased and Path(rebased).is_file():
                matched += 1
        if matched == 0 or matched * 2 < len(sampled):
            await db.rollback()
            logger.warning(
                "Dataset relocation skipped (%s -> %s): dataset '%s' matched only %d/%d "
                "sampled file(s) on disk",
                old_root, target_str, slug, matched, len(sampled),
            )
            return 0

    # Build update plan across all six PATH_COLUMNS, preserving updated_at.
    plan: list[tuple[type, str, list[dict]]] = []
    for model, attr in PATH_COLUMNS:
        col = getattr(model, attr)
        keep_stamp = hasattr(model, "updated_at")
        cols = [model.id, col] + ([model.updated_at] if keep_stamp else [])
        rows = (await db.execute(select(*cols).where(col.is_not(None)))).all()
        updates: list[dict] = []
        for row in rows:
            new_val = rebase_path(row[1], old_root, target_str)
            if new_val is None or new_val == row[1]:
                continue
            entry = {"id": row[0], attr: new_val}
            if keep_stamp:
                entry["updated_at"] = row[2]
            updates.append(entry)
        if updates:
            plan.append((model, attr, updates))

    # Close the read transaction before another sqlite3 connection copies the DB file.
    await db.rollback()

    if not plan:
        return 0

    # Gate 5: integrity-checked backup must succeed before any write.
    try:
        backup = await asyncio.get_running_loop().run_in_executor(None, _take_backup)
    except Exception:
        logger.warning(
            "Datasets appear to have moved (%s -> %s), but the pre-relocation database "
            "backup failed, so stored paths were left unchanged",
            old_root, target_str, exc_info=True,
        )
        return None

    for model, _attr, updates in plan:
        for chunk in chunked(updates, 1000):
            await db.execute(sa_update(model), list(chunk))
    await db.commit()

    total = sum(len(u) for _m, _a, u in plan)
    logger.warning(
        "Relocated %d stored path(s) from %s to %s (%s). Backup taken first: %s",
        total, old_root, target_str,
        ", ".join(f"{m.__tablename__}.{a}: {len(u)}" for m, a, u in plan),
        backup,
    )
    return total
