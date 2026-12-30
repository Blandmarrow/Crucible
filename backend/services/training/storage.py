"""On-disk sample storage, path safety, and frozen dataset summaries for training runs.

Kept deliberately independent of `types.py` so storage and summary helpers remain a
narrow leaf module: callers pass duck-typed sample descriptors (or explicit kwargs to
`copy_single_sample`) and receive `CopiedSample` records with validated relative POSIX
paths under `{dataset}/.training_runs/{run_id}/samples/`.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image as PILImage
from PIL import ImageOps

from backend.config import settings
from backend.media_types import IMAGE_EXTENSIONS
from backend.services.training.summary import build_dataset_summary
from backend.utils import (
    contained_path,
    replace_retrying,
    require_free_space,
    safe_dataset_path,
    unlink_retrying,
)

logger = logging.getLogger(__name__)

TRAINING_RUNS_DIR = ".training_runs"
SAMPLES_SUBDIR = "samples"

__all__ = [
    "CopiedSample",
    "SAMPLES_SUBDIR",
    "StagedSample",
    "TRAINING_RUNS_DIR",
    "build_dataset_summary",
    "cleanup_staged_paths",
    "copy_run_samples",
    "copy_single_sample",
    "delete_run_files",
    "ensure_run_samples_dir",
    "resolve_sample_path",
    "sample_file_exists",
    "stage_sync_samples",
    "unlink_superseded_samples",
    "validate_rel_path",
]


@dataclass(frozen=True)
class CopiedSample:
    """Metadata produced when a training sample image is copied into `.training_runs/`."""

    rel_path: str
    width: int | None
    height: int | None
    source_filename: str
    source_mtime_ns: int | None


@dataclass(frozen=True)
class StagedSample:
    """One sample copied to a `.tmp_*` file ahead of DB flush, swap, and commit (PM-013)."""

    tmp_path: Path
    target_dst: Path
    rel_path: str
    width: int | None
    height: int | None
    source_filename: str
    source_mtime_ns: int | None
    old_rel_path: str | None = None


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


def sample_file_exists(
    dataset_folder: Path,
    rel_path: str,
    *,
    base_dir: Path | None = None,
) -> bool:
    """Return True when a stored sample `rel_path` safely resolves to an existing file."""
    try:
        resolved = resolve_sample_path(dataset_folder, rel_path, base_dir=base_dir)
        return resolved.is_file()
    except (HTTPException, ValueError, OSError):
        return False


def _cleanup_empty_run_dirs(samples_dir: Path) -> None:
    """Best-effort remove empty `samples/` and `{run_id}/` dirs after a failed copy."""
    for folder in (samples_dir, samples_dir.parent):
        try:
            folder.rmdir()
        except OSError:
            break


def cleanup_staged_paths(paths: Sequence[Path]) -> None:
    """Best-effort unlink of temporary or uncommitted staged sample files."""
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("training.storage: failed to clean up staged file %s", path)


def _validate_destination(
    dst: Path,
    samples_dir: Path,
    root: Path,
    *,
    context: str,
    run_id: str,
) -> Path:
    safe_samples_dir = contained_path(str(samples_dir), root, context=context, ident=run_id)
    safe_dst = contained_path(str(dst), root, context=context, ident=run_id)
    if safe_samples_dir is None or safe_dst is None or not safe_dst.is_relative_to(safe_samples_dir):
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
        _cleanup_empty_run_dirs(samples_dir)
        raise

    return copied


def stage_sync_samples(
    dataset_folder: Path,
    run_id: str,
    items: Sequence[Any],
    *,
    base_dir: Path | None = None,
) -> list[StagedSample]:
    """Stage new and replacement samples into `.tmp_*` files for PM-013 Sync.

    Synchronous (call via `loop.run_in_executor`). Every item gets a brand-new
    collision-safe `target_dst` so existing live files are never overwritten or
    unlinked before DB commit. Cleans up all written `.tmp_*` files on any error.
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
    written_tmps: list[Path] = []
    staged: list[StagedSample] = []
    ctx = "training.stage_sync_samples"

    try:
        for item, src in zip(items, source_paths):
            ext = _normalize_sample_suffix(src, getattr(item, "source_filename", ""))
            filename = _pick_sample_filename(samples_dir, int(item.step), int(item.prompt_index), ext, planned)
            target_dst = _validate_destination(samples_dir / filename, samples_dir, root, context=ctx, run_id=run_id)
            safe_tmp = _validate_destination(
                samples_dir / f".tmp_{uuid4().hex}{ext}", samples_dir, root, context=ctx, run_id=run_id
            )
            shutil.copy2(src, safe_tmp)
            written_tmps.append(safe_tmp)
            width, height = _read_image_dimensions(safe_tmp)
            staged.append(
                StagedSample(
                    tmp_path=safe_tmp,
                    target_dst=target_dst,
                    rel_path=_sample_rel_posix(run_id, filename),
                    width=width,
                    height=height,
                    source_filename=str(item.source_filename),
                    source_mtime_ns=item.source_mtime_ns,
                    old_rel_path=getattr(item, "existing_rel_path", None),
                )
            )
    except Exception:
        cleanup_staged_paths(written_tmps)
        raise

    return staged


async def unlink_superseded_samples(
    dataset_folder: Path,
    run_id: str,
    rel_paths: Sequence[str],
    *,
    base_dir: Path | None = None,
) -> None:
    """Post-commit epilogue: best-effort unlink superseded sample copies (PM-013)."""
    if not rel_paths:
        return
    _validate_run_id(run_id)
    root = _datasets_root(base_dir)
    ds_dir = Path(dataset_folder)
    samples_dir = ds_dir / TRAINING_RUNS_DIR / run_id / SAMPLES_SUBDIR
    ctx = "training.unlink_superseded_samples"
    for rel in rel_paths:
        try:
            rel_obj = validate_rel_path(rel)
            safe_old = _validate_destination(ds_dir / rel_obj, samples_dir, root, context=ctx, run_id=run_id)
            await unlink_retrying(safe_old, missing_ok=True)
        except Exception:
            logger.warning("%s %s: failed to unlink superseded sample %s", ctx, run_id, rel, exc_info=True)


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
    """Copy or atomically replace one sample image (offloads disk I/O to executor)."""
    _validate_run_id(run_id)
    src = Path(source_path)
    root = _datasets_root(base_dir)
    ds_dir = Path(dataset_folder)
    ctx = "training.copy_single_sample"
    loop = asyncio.get_running_loop()

    def _prepare_tmp() -> tuple[Path, Path, str, Path | None]:
        if not src.is_file():
            raise FileNotFoundError(f"Training sample source not found: {src}")
        if check_free_space:
            require_free_space(ds_dir, needed_bytes=src.stat().st_size)
        samples_dir = ensure_run_samples_dir(ds_dir, run_id, base_dir=root)
        ext = _normalize_sample_suffix(src, source_filename)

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
        shutil.copy2(src, safe_tmp)
        return safe_tmp, target_dst, rel_posix, old_to_unlink

    safe_tmp, target_dst, rel_posix, old_to_unlink = await loop.run_in_executor(None, _prepare_tmp)
    try:
        await replace_retrying(safe_tmp, target_dst)
    except Exception:
        cleanup_staged_paths((safe_tmp,))
        raise

    if old_to_unlink is not None and old_to_unlink != target_dst:
        try:
            await unlink_retrying(old_to_unlink, missing_ok=True)
        except Exception:
            cleanup_staged_paths((target_dst,))
            raise

    width, height = await loop.run_in_executor(None, _read_image_dimensions, target_dst)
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
