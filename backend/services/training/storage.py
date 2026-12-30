"""On-disk sample storage, path safety, and frozen dataset summaries for training runs.

Kept deliberately independent of `types.py` so storage and summary helpers remain a
narrow leaf module: callers pass duck-typed sample descriptors (or explicit kwargs to
`copy_single_sample`) and receive `CopiedSample` records with validated relative POSIX
paths under `{dataset}/.training_runs/{run_id}/samples/`.
"""
from __future__ import annotations

import logging
import os
import shutil
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image as PILImage
from PIL import ImageOps
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.media_types import IMAGE_EXTENSIONS
from backend.models import (
    AttributeAxis,
    Dataset,
    DatasetExport,
    DatasetVersion,
    Image,
    ImageAttribute,
    VersionImageState,
)
from backend.utils import (
    chunked,
    contained_path,
    replace_retrying,
    require_free_space,
    safe_dataset_path,
    unlink_retrying,
)

logger = logging.getLogger(__name__)

TRAINING_RUNS_DIR = ".training_runs"
SAMPLES_SUBDIR = "samples"

_SCORE_FIELDS: tuple[tuple[str, str], ...] = (
    ("aesthetic", "aesthetic_score"),
    ("blur", "blur_score"),
    ("noise", "noise_score"),
    ("uniformity", "uniformity_score"),
    ("watermark", "watermark_score"),
    ("nsfw", "nsfw_score"),
    ("style_similarity", "style_similarity_score"),
)
_SUMMARY_COL_NAMES: tuple[str, ...] = (
    "width",
    "height",
    "caption_text",
    *(col for _, col in _SCORE_FIELDS),
)


@dataclass(frozen=True)
class CopiedSample:
    """Metadata produced when a training sample image is copied into `.training_runs/`."""

    rel_path: str
    width: int | None
    height: int | None
    source_filename: str
    source_mtime_ns: int | None


def _datasets_root(base_dir: Path | None) -> Path:
    return base_dir if base_dir is not None else settings.datasets_dir


def _validate_run_id(run_id: str) -> str:
    invalid = (
        not isinstance(run_id, str)
        or not run_id
        or any(ch in run_id for ch in ("\x00", "/", "\\", ":"))
        or run_id in (".", "..")
    )
    if invalid:
        raise ValueError(f"Invalid training run id: {run_id!r}")
    return run_id


def validate_rel_path(rel_path: str) -> Path:
    """Validate a stored relative sample path under `.training_runs/`.

    Rejects empty strings, null bytes, backslashes, absolute or drive-qualified paths,
    `.` / `..` segments, empty segments, and any path that does not begin with
    `.training_runs/`. Returns a normalized relative `Path`.
    """
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise ValueError("Sample rel_path must be a non-empty string without null bytes")
    if "\\" in rel_path:
        raise ValueError("Sample rel_path must use POSIX '/' separators")
    win = PureWindowsPath(rel_path)
    if PurePosixPath(rel_path).is_absolute() or win.is_absolute() or bool(win.drive):
        raise ValueError("Sample rel_path must be relative")
    parts = rel_path.split("/")
    if len(parts) < 2 or parts[0] != TRAINING_RUNS_DIR:
        raise ValueError(f"Sample rel_path must start with '{TRAINING_RUNS_DIR}/'")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise ValueError("Sample rel_path contains invalid path segments")
    return Path(*parts)


def resolve_sample_path(
    dataset_folder: Path,
    rel_path: str,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Resolve a stored sample `rel_path` inside `dataset_folder`, refusing escapes (403).

    Verifies containment against both `datasets_dir` (via `utils.safe_dataset_path`) and
    `{dataset_folder}/.training_runs` so neither `..` segments nor symlinks can escape
    into another dataset or outside `datasets_dir`.
    """
    try:
        rel = validate_rel_path(rel_path)
    except ValueError as exc:
        raise HTTPException(403, "Access denied") from exc

    ds_dir = Path(dataset_folder)
    root = _datasets_root(base_dir)
    try:
        resolved = safe_dataset_path(str(ds_dir / rel), root)
        safe_dataset_path(str(resolved), ds_dir / TRAINING_RUNS_DIR)
    except HTTPException:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(403, "Access denied") from exc
    return resolved


def ensure_run_samples_dir(
    dataset_folder: Path,
    run_id: str,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Validate containment and create `{dataset}/.training_runs/{run_id}/samples/`."""
    _validate_run_id(run_id)
    root = _datasets_root(base_dir)
    ds_dir = Path(dataset_folder)
    runs_root = ds_dir / TRAINING_RUNS_DIR
    run_dir = runs_root / run_id
    samples_dir = run_dir / SAMPLES_SUBDIR

    for path_to_check in (ds_dir, runs_root, run_dir, samples_dir):
        ctx = "training.ensure_run_samples_dir"
        if contained_path(str(path_to_check), root, context=ctx, ident=run_id) is None:
            raise ValueError(f"Training run path resolves outside datasets_dir: {path_to_check}")

    samples_dir.mkdir(parents=True, exist_ok=True)
    safe_samples = contained_path(str(samples_dir), root, context="training.ensure_run_samples_dir", ident=run_id)
    if safe_samples is None or not safe_samples.is_relative_to(runs_root.resolve()):
        raise ValueError(f"Training samples directory escaped dataset root: {samples_dir}")
    return samples_dir


def _normalize_sample_suffix(source_path: Path, source_filename: str = "") -> str:
    """Return a safe lowercase image extension (falling back to `.png` if unknown)."""
    for candidate in (source_path.suffix, Path(source_filename).suffix if source_filename else ""):
        ext = candidate.lower().strip()
        if ext in IMAGE_EXTENSIONS:
            return ext
    return ".png"


def _pick_sample_filename(
    samples_dir: Path,
    step: int,
    prompt_index: int,
    ext: str,
    planned: set[str],
) -> str:
    """Return a collision-safe filename `step_{step:09d}_{prompt_index:03d}[_NNN]{ext}`."""
    base = f"step_{max(0, int(step)):09d}_{max(0, int(prompt_index)):03d}"
    candidate = f"{base}{ext}"
    if candidate not in planned and not (samples_dir / candidate).exists():
        planned.add(candidate)
        return candidate
    counter = 1
    while True:
        candidate = f"{base}_{counter:03d}{ext}"
        if candidate not in planned and not (samples_dir / candidate).exists():
            planned.add(candidate)
            return candidate
        counter += 1


def _sample_rel_posix(run_id: str, filename: str) -> str:
    return PurePosixPath(TRAINING_RUNS_DIR, run_id, SAMPLES_SUBDIR, filename).as_posix()


def _read_image_dimensions(path: Path) -> tuple[int | None, int | None]:
    """Read EXIF-transposed `(width, height)` and close all PIL handles in `try/finally`."""
    img: PILImage.Image | None = None
    transposed: PILImage.Image | None = None
    try:
        img = PILImage.open(path)
        transposed = ImageOps.exif_transpose(img)
        return int(transposed.width), int(transposed.height)
    except Exception:
        logger.warning("training.storage: could not read dimensions for %s", path, exc_info=True)
        return None, None
    finally:
        if transposed is not None and transposed is not img:
            transposed.close()
        if img is not None:
            img.close()


def _validate_destination(
    dst: Path,
    samples_dir: Path,
    root: Path,
    *,
    context: str,
    run_id: str,
) -> Path:
    safe_dst = contained_path(str(dst), root, context=context, ident=run_id)
    if safe_dst is None or not safe_dst.is_relative_to(samples_dir.resolve()):
        raise ValueError(f"Sample destination resolves outside run samples dir: {dst}")
    return safe_dst


def copy_run_samples(
    dataset_folder: Path,
    run_id: str,
    items: Sequence[Any],
    *,
    base_dir: Path | None = None,
) -> list[CopiedSample]:
    """Copy a batch of parsed sample images into `{dataset}/.training_runs/{run_id}/samples/`.

    Each item must expose `.source_path` (`Path`), `.step` (`int`), `.prompt_index`
    (`int`), `.source_filename` (`str`), and `.source_mtime_ns` (`int | None`).
    Checks free disk space once up front, validates every destination via
    `contained_path`, copies bytes, reads EXIF-transposed `(width, height)`, and returns
    `CopiedSample` rows with POSIX relative paths. Cleans up already-copied files if an
    item raises mid-batch.
    """
    _validate_run_id(run_id)
    if not items:
        return []

    source_paths: list[Path] = []
    total_bytes = 0
    for item in items:
        src = Path(item.source_path)
        if not src.is_file():
            raise FileNotFoundError(f"Training sample source not found: {src}")
        total_bytes += src.stat().st_size
        source_paths.append(src)

    root = _datasets_root(base_dir)
    ds_dir = Path(dataset_folder)
    require_free_space(ds_dir, needed_bytes=total_bytes)
    samples_dir = ensure_run_samples_dir(ds_dir, run_id, base_dir=root)

    planned: set[str] = set()
    written: list[Path] = []
    copied: list[CopiedSample] = []

    try:
        for item, src in zip(items, source_paths):
            ext = _normalize_sample_suffix(src, getattr(item, "source_filename", ""))
            filename = _pick_sample_filename(samples_dir, int(item.step), int(item.prompt_index), ext, planned)
            safe_dst = _validate_destination(
                samples_dir / filename, samples_dir, root, context="training.copy_run_samples", run_id=run_id
            )
            shutil.copy2(src, safe_dst)
            written.append(safe_dst)
            width, height = _read_image_dimensions(safe_dst)
            copied.append(
                CopiedSample(
                    rel_path=_sample_rel_posix(run_id, filename),
                    width=width,
                    height=height,
                    source_filename=str(item.source_filename),
                    source_mtime_ns=item.source_mtime_ns,
                )
            )
    except Exception:
        for path in written:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("training.storage: failed to clean up %s after copy error", path)
        raise

    return copied


async def copy_single_sample(
    dataset_folder: Path,
    run_id: str,
    *,
    source_path: Path,
    step: int,
    prompt_index: int,
    source_filename: str,
    source_mtime_ns: int | None = None,
    existing_rel_path: str | None = None,
    base_dir: Path | None = None,
    check_free_space: bool = True,
) -> CopiedSample:
    """Copy or atomically replace one sample image (for Sync / Refresh).

    When `existing_rel_path` is provided and shares the normalized suffix, copies into a
    temp file in `samples/` and swaps it into place via `utils.replace_retrying` so open
    preview handles on Windows raise `FileInUseError` (HTTP 409) instead of failing raw.
    When the extension changed, writes a collision-safe new file and unlinks the old file
    via `utils.unlink_retrying`.
    """
    _validate_run_id(run_id)
    src = Path(source_path)
    if not src.is_file():
        raise FileNotFoundError(f"Training sample source not found: {src}")

    root = _datasets_root(base_dir)
    ds_dir = Path(dataset_folder)
    if check_free_space:
        require_free_space(ds_dir, needed_bytes=src.stat().st_size)

    samples_dir = ensure_run_samples_dir(ds_dir, run_id, base_dir=root)
    ext = _normalize_sample_suffix(src, source_filename)
    ctx = "training.copy_single_sample"

    old_to_unlink: Path | None = None
    target_dst: Path | None = None
    rel_posix = ""

    if existing_rel_path:
        existing_rel = validate_rel_path(existing_rel_path)
        safe_existing = _validate_destination(ds_dir / existing_rel, samples_dir, root, context=ctx, run_id=run_id)
        if existing_rel.suffix.lower() == ext:
            target_dst = safe_existing
            rel_posix = existing_rel.as_posix()
        else:
            old_to_unlink = safe_existing

    if target_dst is None:
        filename = _pick_sample_filename(samples_dir, step, prompt_index, ext, set())
        target_dst = _validate_destination(samples_dir / filename, samples_dir, root, context=ctx, run_id=run_id)
        rel_posix = _sample_rel_posix(run_id, filename)

    safe_tmp = _validate_destination(
        samples_dir / f".tmp_{uuid4().hex}{ext}", samples_dir, root, context=ctx, run_id=run_id
    )
    try:
        shutil.copy2(src, safe_tmp)
        await replace_retrying(safe_tmp, target_dst)
    except Exception:
        try:
            safe_tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    if old_to_unlink is not None and old_to_unlink != target_dst:
        try:
            await unlink_retrying(old_to_unlink, missing_ok=True)
        except Exception:
            try:
                target_dst.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    width, height = _read_image_dimensions(target_dst)
    return CopiedSample(
        rel_path=rel_posix,
        width=width,
        height=height,
        source_filename=str(source_filename),
        source_mtime_ns=source_mtime_ns,
    )


async def delete_run_files(
    dataset_folder: Path,
    run_id: str,
    *,
    base_dir: Path | None = None,
) -> None:
    """Delete all copied files under `{dataset}/.training_runs/{run_id}/`.

    Gates the run directory and every file/subdirectory through `utils.contained_path`
    and unlinks files through `await utils.unlink_retrying(...)` so a Windows handle
    lock propagates `FileInUseError` (HTTP 409) *before* any DB row is deleted.
    """
    _validate_run_id(run_id)
    root = _datasets_root(base_dir)
    ds_dir = Path(dataset_folder)
    runs_root = ds_dir / TRAINING_RUNS_DIR
    run_dir = runs_root / run_id
    ctx = "training.delete_run_files"

    if not run_dir.exists() and not run_dir.is_symlink():
        return

    safe_run_dir = contained_path(str(run_dir), root, context=ctx, ident=run_id)
    if safe_run_dir is None:
        return

    resolved_runs_root = runs_root.resolve()
    if safe_run_dir == resolved_runs_root or not safe_run_dir.is_relative_to(resolved_runs_root):
        logger.warning("%s %s: refusing to delete path outside %s: %s", ctx, run_id, resolved_runs_root, safe_run_dir)
        return

    # Walk bottom-up without following directory symlinks.
    for dirpath, dirnames, filenames in os.walk(safe_run_dir, topdown=False, followlinks=False):
        current = Path(dirpath)
        for fname in filenames:
            safe_file = contained_path(str(current / fname), root, context=ctx, ident=run_id)
            if safe_file is not None and safe_file.is_relative_to(safe_run_dir):
                await unlink_retrying(safe_file, missing_ok=True)
        for dname in dirnames:
            dpath = current / dname
            safe_sub = contained_path(str(dpath), root, context=ctx, ident=run_id)
            if safe_sub is None or not safe_sub.is_relative_to(safe_run_dir):
                continue
            if dpath.is_symlink():
                await unlink_retrying(dpath, missing_ok=True)
            else:
                try:
                    safe_sub.rmdir()
                except OSError:
                    logger.warning("%s %s: could not remove subdir %s", ctx, run_id, safe_sub)

    try:
        safe_run_dir.rmdir()
    except OSError:
        logger.warning("%s %s: could not remove run dir %s", ctx, run_id, safe_run_dir)


def _aggregate_rows(
    rows: Sequence[Any],
) -> tuple[int, int, dict[str, Any], dict[str, float], dict[str, int]]:
    """Aggregate counts, resolution summary, and score means over image/state rows."""
    captioned_count = 0
    short_sides: list[int] = []
    long_sides: list[int] = []
    aspect_buckets = {"portrait": 0, "square": 0, "landscape": 0}
    score_sums: dict[str, float] = {k: 0.0 for k, _ in _SCORE_FIELDS}
    score_counts: dict[str, int] = {k: 0 for k, _ in _SCORE_FIELDS}

    for row in rows:
        if (row.caption_text or "").strip():
            captioned_count += 1
        w, h = row.width, row.height
        if w and h and w > 0 and h > 0:
            short_sides.append(min(w, h))
            long_sides.append(max(w, h))
            if abs(w - h) / max(w, h) <= 0.05:
                aspect_buckets["square"] += 1
            elif h > w:
                aspect_buckets["portrait"] += 1
            else:
                aspect_buckets["landscape"] += 1
        for key, col_name in _SCORE_FIELDS:
            val = getattr(row, col_name, None)
            if val is not None:
                score_sums[key] += float(val)
                score_counts[key] += 1

    resolution: dict[str, Any] = {
        "min_short_side": min(short_sides) if short_sides else None,
        "median_short_side": int(statistics.median(short_sides)) if short_sides else None,
        "max_short_side": max(short_sides) if short_sides else None,
        "min_long_side": min(long_sides) if long_sides else None,
        "median_long_side": int(statistics.median(long_sides)) if long_sides else None,
        "max_long_side": max(long_sides) if long_sides else None,
        "aspect_buckets": aspect_buckets,
    }
    score_means = {
        key: round(score_sums[key] / score_counts[key], 4)
        for key, _ in _SCORE_FIELDS
        if score_counts[key] > 0
    }
    score_coverage = {key: score_counts[key] for key, _ in _SCORE_FIELDS if score_counts[key] > 0}
    return len(rows), captioned_count, resolution, score_means, score_coverage


async def _load_live_attribute_counts(
    db: AsyncSession,
    dataset_id: str,
    image_ids: Sequence[str] | None = None,
) -> tuple[dict[str, dict[str, int]], int]:
    """Return `({axis_key: {value_key: count}}, axis_count)` for a dataset or id subset."""
    axes = (
        await db.execute(
            select(AttributeAxis.id, AttributeAxis.key)
            .where(AttributeAxis.dataset_id == dataset_id)
            .order_by(AttributeAxis.sort_order, AttributeAxis.key)
        )
    ).all()
    if not axes:
        return {}, 0

    axis_key_by_id = {row.id: row.key for row in axes}
    axis_ids = list(axis_key_by_id)
    counts: dict[str, dict[str, int]] = defaultdict(dict)
    batches: list[Sequence[str] | None] = (
        [None] if image_ids is None else list(chunked(list(dict.fromkeys(image_ids))))
    )

    for id_batch in batches:
        stmt = (
            select(ImageAttribute.axis_id, ImageAttribute.value_key, func.count(ImageAttribute.id))
            .where(ImageAttribute.axis_id.in_(axis_ids))
            .group_by(ImageAttribute.axis_id, ImageAttribute.value_key)
        )
        if id_batch is not None:
            stmt = stmt.where(ImageAttribute.image_id.in_(id_batch))
        for axis_id, value_key, cnt in (await db.execute(stmt)).all():
            axis_key = axis_key_by_id.get(axis_id)
            if axis_key is not None:
                counts[axis_key][value_key] = counts[axis_key].get(value_key, 0) + int(cnt)

    ordered = {k: dict(sorted(v.items())) for k, v in sorted(counts.items()) if v}
    return ordered, len(axes)


def _aggregate_snapshot_attributes(
    state_rows: Sequence[Any],
) -> tuple[dict[str, dict[str, int]], bool]:
    """Count `{axis_key: {value_key: count}}` from `VersionImageState.attributes`."""
    has_recorded = False
    counts: dict[str, dict[str, int]] = defaultdict(dict)
    for row in state_rows:
        attrs = row.attributes
        if attrs is None:
            continue
        has_recorded = True
        if not isinstance(attrs, dict):
            continue
        for axis_key, items in attrs.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("value_key"):
                    vkey = str(item["value_key"])
                    counts[str(axis_key)][vkey] = counts[str(axis_key)].get(vkey, 0) + 1
    ordered = {k: dict(sorted(v.items())) for k, v in sorted(counts.items()) if v}
    return ordered, has_recorded


async def build_dataset_summary(
    db: AsyncSession,
    dataset_id: str,
    *,
    export_id: str | None = None,
    version_id: str | None = None,
) -> dict[str, Any]:
    """Freeze compact dataset statistics partitioned into `numbers`, `tags`, and `identity`.

    Scope precedence mirrors M14-02: linked `export_id`'s `image_ids` -> linked
    `version_id`'s present `VersionImageState` rows -> live `Image` rows. Never stores
    host filesystem paths (`folder_path`, `output_dir`).
    """
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        return {"numbers": {"source": "live", "image_count": 0}, "tags": {}, "identity": {}}

    export_row = await db.get(DatasetExport, export_id) if export_id else None
    if export_row is not None and export_row.dataset_id != dataset_id:
        export_row = None

    effective_version_id = version_id or (export_row.version_id if export_row else None)
    version_row = await db.get(DatasetVersion, effective_version_id) if effective_version_id else None
    if version_row is not None and version_row.dataset_id != dataset_id:
        version_row = None

    image_cols = tuple(getattr(Image, name) for name in _SUMMARY_COL_NAMES)
    export_image_count: int | None = None

    if export_row is not None and export_row.image_ids:
        source = "export"
        unique_ids = list(dict.fromkeys(str(i) for i in export_row.image_ids))
        export_image_count = len(unique_ids)
        rows = []
        for id_batch in chunked(unique_ids):
            stmt = select(*image_cols).where(Image.dataset_id == dataset_id, Image.id.in_(id_batch))
            rows.extend((await db.execute(stmt)).all())
        attr_counts, axis_count = await _load_live_attribute_counts(db, dataset_id, unique_ids)
    elif version_row is not None:
        source = "version"
        state_cols = (*(getattr(VersionImageState, name) for name in _SUMMARY_COL_NAMES), VersionImageState.attributes)
        rows = (
            await db.execute(
                select(*state_cols).where(
                    VersionImageState.version_id == version_row.id,
                    VersionImageState.is_present.is_(True),
                )
            )
        ).all()
        attr_counts, has_recorded = _aggregate_snapshot_attributes(rows)
        axis_count = len(attr_counts) if has_recorded else 0
    else:
        source = "live"
        rows = (await db.execute(select(*image_cols).where(Image.dataset_id == dataset_id))).all()
        attr_counts, axis_count = await _load_live_attribute_counts(db, dataset_id)

    image_count, captioned_count, resolution, score_means, score_coverage = _aggregate_rows(rows)
    numbers: dict[str, Any] = {
        "source": source,
        "image_count": image_count,
        "captioned_count": captioned_count,
        "captioned_ratio": round(captioned_count / image_count, 4) if image_count else 0.0,
        "resolution": resolution,
        "score_means": score_means,
        "score_coverage": score_coverage,
        "target_resolution": ds.target_resolution,
        "caption_token_limit": ds.caption_token_limit,
        "version_dirty": export_row.version_dirty if export_row is not None else None,
        "export_kind": export_row.export_kind if export_row is not None else None,
    }
    if export_image_count is not None:
        numbers["export_image_count"] = export_image_count
        missing_live = max(0, export_image_count - image_count)
        if missing_live:
            numbers["missing_live_count"] = missing_live

    identity: dict[str, Any] = {
        "dataset_id": dataset_id,
        "dataset_name": ds.name,
        "goal": ds.goal or "",
        "version_id": version_row.id if version_row else None,
        "version_name": version_row.name if version_row else None,
        "export_id": export_row.id if export_row else None,
        "export_created_at": export_row.created_at.isoformat() if export_row and export_row.created_at else None,
        "version_created_at": version_row.created_at.isoformat() if version_row and version_row.created_at else None,
    }
    return {
        "numbers": numbers,
        "tags": {"attributes": attr_counts, "axis_count": axis_count},
        "identity": identity,
    }
