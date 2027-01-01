"""Idempotent, PM-013 staged Sync / Refresh for imported LoRA training runs.

Serialized per `run_id` via a refcounted `asyncio.Lock` so overlapping Sync
requests never race on SQLite UNIQUE constraints. Copies and stats run off the
event loop in the default thread pool; every new or replacement sample stages
into a brand-new filename ahead of `flush -> swap -> commit -> unlink old`, so
any mid-sync error rolls back both DB and disk cleanly without stranding files
or clobbering existing samples.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.database import utcnow
from backend.models import TrainingCheckpoint, TrainingRun, TrainingSample
from backend.services.training import storage
from backend.services.training.types import (
    ParsedCheckpoint,
    ParsedSample,
    SyncDiff,
    merge_clip_metrics,
    merge_loss_metrics,
)
from backend.utils import FileInUseError, InsufficientDiskSpaceError

_CKPT_SCALAR_LOSS_FIELDS = ("loss_mean", "lr", "epoch")

# Refcounted per-run locks: `_SYNC_LOCKS` serializes overlapping Sync calls
# across staging, while `_COMMIT_LOCKS` serializes only the short DB write phase
# between Sync and CLIP memorization checks (preventing copy-window races without
# blocking a check while Sync copies files off a slow disk or network share).
_SYNC_LOCKS: dict[str, tuple[asyncio.Lock, int]] = {}
_COMMIT_LOCKS: dict[str, tuple[asyncio.Lock, int]] = {}


@asynccontextmanager
async def _refcounted_lock(pool: dict[str, tuple[asyncio.Lock, int]], run_id: str) -> AsyncIterator[None]:
    lock, waiters = pool.get(run_id, (asyncio.Lock(), 0))
    pool[run_id] = (lock, waiters + 1)
    try:
        async with lock:
            yield
    finally:
        cur_lock, cur_waiters = pool[run_id]
        if cur_waiters <= 1:
            pool.pop(run_id, None)
        else:
            pool[run_id] = (cur_lock, cur_waiters - 1)


@asynccontextmanager
async def _run_sync_lock(run_id: str) -> AsyncIterator[None]:
    async with _refcounted_lock(_SYNC_LOCKS, run_id):
        yield


@asynccontextmanager
async def run_commit_lock(run_id: str) -> AsyncIterator[None]:
    """Serialize DB write-and-commit phases for a training run across Sync and CLIP checks."""
    async with _refcounted_lock(_COMMIT_LOCKS, run_id):
        yield


@dataclass(frozen=True)
class _PendingCopy:
    """One sample queued for PM-013 staging during Sync."""

    step: int
    prompt_index: int
    sample: ParsedSample
    existing: TrainingSample | None
    source_path: Path
    source_filename: str
    source_mtime_ns: int | None
    existing_rel_path: str | None


def _resolve_sync_checkpoints(
    parsed_checkpoints: tuple[ParsedCheckpoint, ...],
    selected_steps: list[int] | None,
    import_cfg: dict[str, Any],
) -> list[ParsedCheckpoint]:
    """Filter checkpoints for Sync, respecting steps excluded at initial import."""
    excluded = {int(s) for s in (import_cfg.get("excluded_steps") or ())}
    if selected_steps is not None:
        wanted = set(selected_steps)
        chosen = [c for c in parsed_checkpoints if c.step in wanted]
        if excluded:
            excluded -= {c.step for c in chosen}
            import_cfg["excluded_steps"] = sorted(excluded)
        return chosen
    if excluded:
        return [c for c in parsed_checkpoints if c.step not in excluded]
    return list(parsed_checkpoints)


def _probe_sync_paths(
    source_dir: Path,
    saved_cfg: str | None,
    saved_csv: str | None,
) -> tuple[bool, bool, bool]:
    """Probe source dir and optional saved config/CSV files off the event loop."""
    if not source_dir.is_dir():
        return (False, False, False)
    cfg_ok = Path(saved_cfg).is_file() if saved_cfg else False
    csv_ok = Path(saved_csv).is_file() if saved_csv else False
    return (True, cfg_ok, csv_ok)


def _is_legacy_filename_upgrade(
    trainer: str,
    existing: TrainingSample,
    p_sample: ParsedSample,
) -> bool:
    """True when a legacy generic basename row upgrades to a relative POSIX path."""
    return (
        trainer == "generic"
        and "/" not in existing.source_filename
        and "/" in p_sample.source_filename
        and p_sample.source_filename.rsplit("/", 1)[-1] == existing.source_filename
    )


def _match_samples_for_sync(
    trainer: str,
    chosen_ckpts: list[ParsedCheckpoint],
    existing_samples: list[TrainingSample],
) -> list[tuple[ParsedSample, TrainingSample | None, int]]:
    """Pair parsed samples with existing DB rows without positional index drift.

    For `generic`, runs two passes: (1) exact `(step, source_filename)` match on
    relative POSIX paths; (2) legacy basename-only fallback preferring matching
    `source_mtime_ns` (then FIFO) so nested subfolders never collide or drift.
    """
    ordered_existing = sorted(existing_samples, key=lambda row: row.prompt_index)
    if trainer != "generic":
        by_step_idx = {(s.step, s.prompt_index): s for s in ordered_existing}
        return [
            (p_sample, by_step_idx.get((p_sample.step, p_sample.prompt_index)), p_sample.prompt_index)
            for p_ckpt in chosen_ckpts
            for p_sample in p_ckpt.samples
        ]

    flat_parsed = [p_sample for p_ckpt in chosen_ckpts for p_sample in p_ckpt.samples]
    exact_queues: dict[tuple[int, str], list[TrainingSample]] = {}
    max_idx_by_step: dict[int, int] = {}
    for s in ordered_existing:
        exact_queues.setdefault((s.step, s.source_filename), []).append(s)
        prev = max_idx_by_step.get(s.step, -1)
        if s.prompt_index > prev:
            max_idx_by_step[s.step] = s.prompt_index

    paired: list[TrainingSample | None] = [None] * len(flat_parsed)
    claimed_ids: set[str] = set()

    # Pass 1: exact (step, relative POSIX source_filename).
    for idx, p_sample in enumerate(flat_parsed):
        queue = exact_queues.get((p_sample.step, p_sample.source_filename))
        if queue:
            row = queue.pop(0)
            paired[idx] = row
            claimed_ids.add(row.id)

    # Pass 2: legacy basename-only rows (`"/" not in existing.source_filename`),
    # preferring matching source_mtime_ns then FIFO order.
    legacy_queues: dict[tuple[int, str], list[TrainingSample]] = {}
    for s in ordered_existing:
        if s.id not in claimed_ids and "/" not in s.source_filename:
            legacy_queues.setdefault((s.step, s.source_filename), []).append(s)

    for idx, p_sample in enumerate(flat_parsed):
        if paired[idx] is not None or "/" not in p_sample.source_filename:
            continue
        base_name = p_sample.source_filename.rsplit("/", 1)[-1]
        queue = legacy_queues.get((p_sample.step, base_name))
        if not queue:
            continue
        chosen_pos = 0
        if p_sample.source_mtime_ns is not None:
            for q_idx, candidate in enumerate(queue):
                if candidate.source_mtime_ns == p_sample.source_mtime_ns:
                    chosen_pos = q_idx
                    break
        row = queue.pop(chosen_pos)
        paired[idx] = row
        claimed_ids.add(row.id)

    matched: list[tuple[ParsedSample, TrainingSample | None, int]] = []
    for p_sample, existing in zip(flat_parsed, paired):
        if existing is not None:
            assigned_idx = existing.prompt_index
        else:
            assigned_idx = max_idx_by_step.get(p_sample.step, -1) + 1
            max_idx_by_step[p_sample.step] = assigned_idx
        matched.append((p_sample, existing, assigned_idx))
    return matched


async def sync_run(
    db: AsyncSession,
    run_id: str,
    *,
    selected_steps: list[int] | None = None,
    loss_csv_path: Path | None = None,
    loss_csv_text: str | None = None,
) -> tuple[dict[str, Any], SyncDiff]:
    """Refresh an imported training run from `run.source_dir` safely (PM-013)."""
    from backend.services.training.service import (
        TrainingNotFoundError,
        TrainingValidationError,
        _make_checkpoint_row,
        _make_sample_row,
        _parse_in_executor,
        _require_dataset,
        get_run_detail,
    )

    async with _run_sync_lock(run_id):
        run_row = await db.get(TrainingRun, run_id)
        if run_row is None:
            raise TrainingNotFoundError("Training run not found")
        canonical_run_id = run_row.id
        ds = await _require_dataset(db, run_row.dataset_id)
        if run_row.status == "notes_only" or not run_row.source_dir:
            raise TrainingValidationError("Notes-only training runs have no source directory to sync")
        source_dir = Path(run_row.source_dir)
        import_cfg = dict(run_row.import_config_json or {})
        pre_warnings: list[str] = []

        saved_cfg = import_cfg.get("config_path")
        saved_csv = None if loss_csv_path is not None else import_cfg.get("loss_csv_path")
        loop = asyncio.get_running_loop()
        src_ok, cfg_ok, csv_ok = await loop.run_in_executor(
            None, _probe_sync_paths, source_dir, saved_cfg, saved_csv
        )
        if not src_ok:
            raise TrainingValidationError("Training run source directory is missing or unavailable on disk")

        effective_cfg: str | None = saved_cfg
        if saved_cfg and not cfg_ok:
            effective_cfg = None
            pre_warnings.append("Saved config file is no longer available on disk; kept stored settings")

        if loss_csv_path is not None:
            effective_csv: str | None = str(loss_csv_path)
            import_cfg["loss_csv_path"] = str(loss_csv_path)
        else:
            if saved_csv and not csv_ok:
                effective_csv = None
                pre_warnings.append("Saved loss CSV file is no longer available on disk; kept stored loss data")
            else:
                effective_csv = saved_csv

        parsed = await _parse_in_executor(
            run_row.trainer,
            source_dir,
            step_regex=import_cfg.get("step_regex"),
            sample_subdir=import_cfg.get("sample_subdir"),
            config_path=effective_cfg,
            loss_csv_path=effective_csv,
            loss_csv_text=loss_csv_text,
            manual_hyperparams=import_cfg.get("manual_hyperparams"),
        )

        # Keep `run_row` completely clean until Phase 2 (after `stage_sync_samples`
        # finishes) so SQLAlchemy autoflush never acquires SQLite's write lock
        # while copying sample files off the event loop.
        sync_warnings: list[str] = [*pre_warnings, *parsed.warnings]
        prev_loss_steps = (run_row.loss_summary_json or {}).get("total_steps")
        prev_loss_curve = run_row.loss_curve_json
        has_loss = bool(parsed.loss_curve)
        loss_updated = False
        new_loss_curve: list[dict[str, Any]] | None = None
        new_loss_summary: dict[str, Any] | None = None
        if has_loss:
            new_loss_steps = (parsed.loss_summary or {}).get("total_steps")
            loss_updated = (new_loss_steps != prev_loss_steps) or (parsed.loss_curve != prev_loss_curve)
            new_loss_curve = parsed.loss_curve
            new_loss_summary = parsed.loss_summary
        elif prev_loss_curve:
            sync_warnings.append("No loss data found during sync; kept previously stored loss curve and metrics")

        saved_cfg_missing = bool(saved_cfg and effective_cfg is None)
        update_hyperparams = bool(parsed.config_loaded and not saved_cfg_missing)
        new_hyperparams = dict(parsed.parsed_hyperparams) if update_hyperparams else None
        new_raw_config_text = parsed.raw_config_text if update_hyperparams else None
        if (
            not update_hyperparams
            and not saved_cfg_missing
            and run_row.parsed_hyperparams_json
            and (run_row.trainer == "aitoolkit" or saved_cfg)
        ):
            sync_warnings.append("No valid config parsed during sync; kept previously stored hyperparameters")

        new_base_model = (
            parsed.base_model
            if (not run_row.base_model and parsed.base_model is not None)
            else None
        )
        new_base_model_arch = (
            parsed.base_model_arch
            if (not run_row.base_model_arch and parsed.base_model_arch is not None)
            else None
        )
        promote_completed = bool(
            parsed.status_inferred
            and run_row.status in ("running", "stopped")
            and parsed.status == "completed"
        )

        existing_ckpts = {
            c.step: c
            for c in (
                await db.execute(select(TrainingCheckpoint).where(TrainingCheckpoint.run_id == canonical_run_id))
            ).scalars()
        }
        existing_sample_rows = list(
            (await db.execute(select(TrainingSample).where(TrainingSample.run_id == canonical_run_id))).scalars()
        )

        chosen_ckpts = _resolve_sync_checkpoints(parsed.checkpoints, selected_steps, import_cfg)
        matched_samples = _match_samples_for_sync(run_row.trainer, chosen_ckpts, existing_sample_rows)

        ds_folder = Path(ds.folder_path)

        # Check in executor whether stored copies for otherwise-unchanged samples still exist on disk.
        unchanged_candidates = [
            existing
            for p_sample, existing, _ in matched_samples
            if (
                existing is not None
                and (
                    existing.source_filename == p_sample.source_filename
                    or _is_legacy_filename_upgrade(run_row.trainer, existing, p_sample)
                )
                and existing.source_mtime_ns == p_sample.source_mtime_ns
            )
        ]
        missing_stored_ids: set[str] = set()
        if unchanged_candidates:
            def _find_missing() -> set[str]:
                return {
                    row.id
                    for row in unchanged_candidates
                    if not storage.sample_file_exists(ds_folder, row.rel_path)
                }

            missing_stored_ids = await loop.run_in_executor(None, _find_missing)

        pending_copies: list[_PendingCopy] = []
        legacy_filename_upgrades: list[tuple[TrainingSample, str]] = []
        for p_sample, existing, assigned_idx in matched_samples:
            name_matches = (
                existing is not None
                and (
                    existing.source_filename == p_sample.source_filename
                    or _is_legacy_filename_upgrade(run_row.trainer, existing, p_sample)
                )
            )
            unchanged = (
                existing is not None
                and name_matches
                and existing.source_mtime_ns == p_sample.source_mtime_ns
                and existing.id not in missing_stored_ids
            )
            if unchanged:
                if existing.source_filename != p_sample.source_filename:
                    legacy_filename_upgrades.append((existing, p_sample.source_filename))
                continue
            pending_copies.append(
                _PendingCopy(
                    step=p_sample.step,
                    prompt_index=assigned_idx,
                    sample=p_sample,
                    existing=existing,
                    source_path=p_sample.source_path,
                    source_filename=p_sample.source_filename,
                    source_mtime_ns=p_sample.source_mtime_ns,
                    existing_rel_path=existing.rel_path if existing is not None else None,
                )
            )

        # Phase 1 (PM-013): stage every new/changed sample into `.tmp_*` off the event loop.
        try:
            staged_list = await loop.run_in_executor(
                None, storage.stage_sync_samples, ds_folder, canonical_run_id, pending_copies
            )
        except (FileInUseError, InsufficientDiskSpaceError):
            raise
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise TrainingValidationError(str(exc)) from exc

        now = utcnow()
        ckpts_added = ckpts_updated = samples_added = samples_updated = 0
        dirty_clip_steps: set[int] = {item.step for item in pending_copies}
        newly_added_steps: set[int] = set()
        updated_ckpt_steps: set[int] = set()
        swapped_targets: list[Path] = []
        old_rel_paths: list[str] = []

        # Phase 2–4 (PM-013): serialize commit phase with any concurrent CLIP check,
        # re-read rows fresh (`populate_existing` + `undefer(clip_embedding)`) so
        # metrics/embeddings committed during staging are seen before Pass 1/Pass 2
        # and sample resets -> flush -> swap -> commit.
        try:
            async with run_commit_lock(canonical_run_id):
                fresh_run = (
                    await db.execute(
                        select(TrainingRun)
                        .where(TrainingRun.id == canonical_run_id)
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if fresh_run is None:
                    raise TrainingNotFoundError("Training run not found")
                run_row = fresh_run
                existing_ckpts = {
                    c.step: c
                    for c in (
                        await db.execute(
                            select(TrainingCheckpoint)
                            .where(TrainingCheckpoint.run_id == canonical_run_id)
                            .execution_options(populate_existing=True)
                        )
                    ).scalars()
                }
                existing_sample_rows = list(
                    (
                        await db.execute(
                            select(TrainingSample)
                            .options(undefer(TrainingSample.clip_embedding))
                            .where(TrainingSample.run_id == canonical_run_id)
                            .execution_options(populate_existing=True)
                        )
                    ).scalars()
                )
                existing_samples_by_id = {s.id: s for s in existing_sample_rows}

                if has_loss:
                    run_row.loss_curve_json = new_loss_curve
                    run_row.loss_summary_json = new_loss_summary
                if update_hyperparams and new_hyperparams is not None:
                    run_row.parsed_hyperparams_json = new_hyperparams
                    if new_raw_config_text is not None:
                        run_row.raw_config_text = new_raw_config_text
                if new_base_model is not None:
                    run_row.base_model = new_base_model
                if new_base_model_arch is not None:
                    run_row.base_model_arch = new_base_model_arch
                if promote_completed:
                    run_row.status = "completed"

                for ex_row, upgraded_rel_name in legacy_filename_upgrades:
                    live_row = existing_samples_by_id.get(ex_row.id)
                    if live_row is not None:
                        live_row.source_filename = upgraded_rel_name

                # Pass 1 (`chosen_ckpts`): create new checkpoints and merge loss metrics
                # while preserving stored CLIP/aesthetic keys and stripping hostile CSV keys.
                for p_ckpt in chosen_ckpts:
                    ckpt_row = existing_ckpts.get(p_ckpt.step)
                    if ckpt_row is None:
                        ckpt_row = _make_checkpoint_row(canonical_run_id, p_ckpt, now)
                        db.add(ckpt_row)
                        await db.flush()
                        existing_ckpts[p_ckpt.step] = ckpt_row
                        newly_added_steps.add(p_ckpt.step)
                        ckpts_added += 1
                    else:
                        changed = False
                        if has_loss:
                            for f in _CKPT_SCALAR_LOSS_FIELDS:
                                new_val = getattr(p_ckpt, f)
                                if getattr(ckpt_row, f) != new_val:
                                    setattr(ckpt_row, f, new_val)
                                    changed = True
                            merged_metrics = merge_loss_metrics(ckpt_row.metrics_json, p_ckpt.metrics_json)
                            if ckpt_row.metrics_json != merged_metrics:
                                ckpt_row.metrics_json = merged_metrics
                                changed = True
                        if p_ckpt.filename is not None and ckpt_row.filename != p_ckpt.filename:
                            ckpt_row.filename = p_ckpt.filename
                            changed = True
                        if changed:
                            updated_ckpt_steps.add(p_ckpt.step)

                # Pass 2 (ALL `existing_ckpts`, using sampled-step ordering): invalidate
                # CLIP/aesthetic keys on dirty steps, `clip_step0_delta` everywhere when
                # step 0's samples changed, and `clip_step_delta` on the next sampled step
                # after any dirty step (skipping weights-only checkpoints).
                if dirty_clip_steps:
                    sampled_steps = {s.step for s in existing_sample_rows} | dirty_clip_steps
                    ordered_sampled = sorted(sampled_steps)
                    prev_sampled = {
                        ordered_sampled[i]: ordered_sampled[i - 1]
                        for i in range(1, len(ordered_sampled))
                    }
                    step0_changed = 0 in dirty_clip_steps
                    for st in sorted(existing_ckpts):
                        if st in newly_added_steps:
                            continue
                        ckpt_row = existing_ckpts[st]
                        if not ckpt_row.metrics_json:
                            continue
                        if st in dirty_clip_steps:
                            updated_metrics = merge_clip_metrics(ckpt_row.metrics_json, None)
                        else:
                            drop_keys: list[str] = []
                            if step0_changed:
                                drop_keys.append("clip_step0_delta")
                            if prev_sampled.get(st) in dirty_clip_steps:
                                drop_keys.append("clip_step_delta")
                            if not drop_keys:
                                continue
                            updated_metrics = merge_clip_metrics(
                                ckpt_row.metrics_json,
                                None,
                                clear_prefixes=(),
                                clear_keys=drop_keys,
                            )
                        if ckpt_row.metrics_json != updated_metrics:
                            ckpt_row.metrics_json = updated_metrics
                            updated_ckpt_steps.add(st)

                ckpts_updated = len(updated_ckpt_steps)

                for item, staged in zip(pending_copies, staged_list):
                    ckpt_row = existing_ckpts[item.step]
                    copied_view = storage.CopiedSample(
                        rel_path=staged.rel_path,
                        width=staged.width,
                        height=staged.height,
                        source_filename=staged.source_filename,
                        source_mtime_ns=staged.source_mtime_ns,
                    )
                    live_existing = (
                        existing_samples_by_id.get(item.existing.id)
                        if item.existing is not None
                        else None
                    )
                    if live_existing is None:
                        row = _make_sample_row(
                            canonical_run_id, ckpt_row.id, item.sample, copied_view, now, prompt_index=item.prompt_index
                        )
                        db.add(row)
                        samples_added += 1
                    else:
                        ex = live_existing
                        if ex.rel_path and ex.rel_path != staged.rel_path:
                            old_rel_paths.append(ex.rel_path)
                        ex.rel_path, ex.width, ex.height = staged.rel_path, staged.width, staged.height
                        ex.source_filename, ex.source_mtime_ns = staged.source_filename, staged.source_mtime_ns
                        ex.prompt_text, ex.seed = item.sample.prompt_text, item.sample.seed
                        ex.clip_embedding = None
                        ex.nn_image_id = ex.nn_cosine = None
                        ex.nn_flagged = False
                        samples_updated += 1

                if samples_updated > 0:
                    await db.flush()
                    flagged_cnt = (
                        await db.execute(
                            select(func.count(TrainingSample.id)).where(
                                TrainingSample.run_id == canonical_run_id, TrainingSample.nn_flagged.is_(True)
                            )
                        )
                    ).scalar() or 0
                    run_row.memorization_flagged_count = int(flagged_cnt)

                run_row.import_config_json = import_cfg
                run_row.last_synced_at = run_row.updated_at = now
                await db.flush()

                for staged in staged_list:
                    await storage.replace_retrying(staged.tmp_path, staged.target_dst)
                    swapped_targets.append(staged.target_dst)

                await db.commit()
        except Exception:
            await db.rollback()
            cleanup_paths = [s.tmp_path for s in staged_list] + swapped_targets
            await loop.run_in_executor(None, storage.cleanup_staged_paths, cleanup_paths)
            raise

        # Phase 5 (PM-013): post-commit epilogue deletes superseded old files best-effort.
        await storage.unlink_superseded_samples(ds_folder, canonical_run_id, old_rel_paths)

        diff = SyncDiff(
            checkpoints_added=ckpts_added,
            checkpoints_updated=ckpts_updated,
            samples_added=samples_added,
            samples_updated=samples_updated,
            loss_steps_total=(run_row.loss_summary_json or {}).get("total_steps"),
            new_samples_need_clip_check=bool(samples_added or samples_updated),
            warnings=tuple(sync_warnings),
            loss_updated=loss_updated,
        )
        return await get_run_detail(
            db, canonical_run_id, include_raw_config=False, populate_existing=True
        ), diff
