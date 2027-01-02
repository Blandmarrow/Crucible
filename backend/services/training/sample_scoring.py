"""Optional sample aesthetic scoring and checkpoint trajectory persistence for training runs.

Design invariants:
- **Zero top-level ML/torch imports:** `backend.ml.aesthetic_scorer` and
  `backend.ml.model_manager` are imported lazily inside functions only so CI stays
  torch-free and `test_router_import_guard.py` / `test_gpu_executor_guard.py` pass.
- **Strict GPU lease discipline (PM-023/PM-035):** V2.5 GPU scoring loads
  `"aesthetic_v2_5"`, immediately enters `with model_manager.lease(entry):`, runs
  `score_images_batch(..., model="v2_5")`, and respects `auto_unload_after_scoring`
  in `finally` (ignoring `ModelInUseError`).
- **Immutable `metrics_json` merging:** never mutates stored JSON dicts in place;
  always replaces via `merge_clip_metrics` so SQLAlchemy detects dirty state and
  concurrently raced steps are skipped cleanly.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import math
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from pathlib import Path

import numpy as np
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import TrainingCheckpoint, TrainingRun, TrainingSample
from backend.services.training import storage
from backend.services.training.trajectories import (
    _TRAJ_DECIMALS,
    TrajectorySampleInput,
    compute_checkpoint_trajectories_sync,
    filter_raced_trajectories,
)
from backend.services.training.types import merge_clip_metrics

logger = logging.getLogger(__name__)

__all__ = [
    "compute_and_persist_trajectories",
    "detect_raced_additions",
    "persist_checkpoint_trajectories",
    "persist_v2_5_trajectories",
    "score_samples_laion_cpu_optional",
    "score_samples_v2_5_gpu",
]


async def score_samples_laion_cpu_optional(
    sample_vectors: np.ndarray,
) -> list[float | None] | None:
    """Run optional zero-VRAM CPU LAION scoring on cached CLIP embeddings.

    Returns `None` gracefully when `torch`/scorer is unavailable or local weights
    are not cached (`download_if_missing=False`).
    """
    arr = np.asarray(sample_vectors, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] == 0:
        return None
    try:
        from backend.ml.aesthetic_scorer import score_clip_embeddings_laion_cpu
    except ImportError:
        logger.debug("training.sample_scoring: aesthetic_scorer unavailable; skipping CPU LAION")
        return None

    loop = asyncio.get_running_loop()
    fn = functools.partial(score_clip_embeddings_laion_cpu, arr, download_if_missing=False)
    try:
        return await loop.run_in_executor(None, fn)
    except Exception:
        logger.warning("training.sample_scoring: CPU LAION scoring failed; skipping", exc_info=True)
        return None


async def score_samples_v2_5_gpu(
    db: AsyncSession,
    run: TrainingRun,
    dataset_folder: Path,
    samples: Sequence[TrainingSample],
    *,
    job_id: str | None = None,
    progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> dict[str, float]:
    """Score training samples with GPU Aesthetic Predictor V2.5 under a model lease.

    Enforces `storage.resolve_sample_path` containment, skips missing/out-of-tree
    files, runs `score_images_batch(..., model="v2_5")` on the single GPU thread,
    and unloads `"aesthetic_v2_5"` in `finally` when `auto_unload_after_scoring` is on.
    """
    valid_sample_ids: list[str] = []
    valid_paths: list[str] = []
    for sample in samples:
        try:
            resolved = storage.resolve_sample_path(dataset_folder, sample.rel_path)
        except (HTTPException, ValueError, OSError):
            logger.warning(
                "training.sample_scoring: refusing out-of-tree path for sample %s: %r",
                sample.id,
                sample.rel_path,
            )
            continue
        if not resolved.is_file():
            logger.warning(
                "training.sample_scoring: missing sample file for V2.5 scoring %s: %s",
                sample.id,
                resolved,
            )
            continue
        valid_sample_ids.append(sample.id)
        valid_paths.append(str(resolved))

    if not valid_paths:
        return {}

    from backend.ml.aesthetic_scorer import score_images_batch
    from backend.ml.model_manager import ModelInUseError, model_manager
    from backend.services.threshold_service import get_thresholds

    auto_unload = bool((await get_thresholds(db)).auto_unload_after_scoring)
    loop = asyncio.get_running_loop()

    async def _on_progress(done: int) -> None:
        if progress is not None:
            await progress(done, len(valid_paths))

    entry = None
    scores: list[float | None] = []
    try:
        entry = await model_manager.load_aesthetic_v2_5(
            job_id=job_id, loop=loop, dataset_id=run.dataset_id
        )
        with model_manager.lease(entry):
            scores = await score_images_batch(
                valid_paths,
                entry,
                job_id=job_id,
                model="v2_5",
                progress=_on_progress if progress is not None else None,
            )
    finally:
        if auto_unload and entry is not None:
            entry = None
            try:
                await model_manager.unload("aesthetic_v2_5")
            except ModelInUseError:
                logger.info(
                    "Auto-unload after training V2.5 scoring: aesthetic_v2_5 leased elsewhere (job %s)",
                    job_id,
                )
            except Exception:
                logger.exception(
                    "Auto-unload of aesthetic_v2_5 failed after training check (job %s)",
                    job_id,
                )

    scored: dict[str, float] = {}
    for sample_id, raw in zip(valid_sample_ids, scores):
        if raw is not None:
            fval = float(raw)
            if math.isfinite(fval):
                scored[sample_id] = fval
    if len(scored) < len(valid_paths):
        logger.warning(
            "training.sample_scoring: Aesthetic V2.5 scoring failed for %d/%d sample(s) (run %s, job %s)",
            len(valid_paths) - len(scored),
            len(valid_paths),
            run.id,
            job_id,
        )
    return scored


async def detect_raced_additions(
    db: AsyncSession,
    run_id: str,
    known_sample_steps: Mapping[str, int],
) -> set[int]:
    """Return sampled steps raced by concurrent Sync sample insertions or step reassignments.

    Weights-only checkpoints (no samples) do not affect CLIP trajectories or
    previous-sampled-step deltas, so only sample additions/moves mark a step raced.
    """
    raced: set[int] = set()
    current_samples = (
        await db.execute(
            select(TrainingSample.id, TrainingSample.step).where(TrainingSample.run_id == run_id)
        )
    ).all()
    for sid, step in current_samples:
        cur_step = int(step)
        prev_step = known_sample_steps.get(sid)
        if prev_step is None:
            raced.add(cur_step)
        elif prev_step != cur_step:
            raced.add(cur_step)
            raced.add(prev_step)
    return raced


async def persist_checkpoint_trajectories(
    db: AsyncSession,
    run_id: str,
    trajectories: Mapping[int, Mapping[str, float]],
    raced_steps: Collection[int],
    *,
    clear_laion: bool = True,
    clear_v2_5: bool = False,
) -> int:
    """Persist computed trajectory metrics onto `TrainingCheckpoint.metrics_json`.

    Skips steps in `raced_steps`, clears dependent `clip_step0_delta` /
    `clip_step_delta` on downstream sampled checkpoints, and merges immutably
    (preserving existing `laion_aesthetic_*` when `clear_laion=False` and
    `v2_5_aesthetic_*` when `clear_v2_5=False`). Returns the count of updated rows.
    """
    ckpts = list(
        (
            await db.execute(
                select(TrainingCheckpoint)
                .where(TrainingCheckpoint.run_id == run_id)
                .order_by(TrainingCheckpoint.step.asc())
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
    )
    if not ckpts:
        return 0

    all_steps = [ckpt.step for ckpt in ckpts]
    raced = {int(s) for s in raced_steps}
    db_sampled_steps = {
        int(st)
        for st in (
            await db.execute(
                select(TrainingSample.step)
                .where(TrainingSample.run_id == run_id)
                .distinct()
            )
        ).scalars().all()
    }
    base_steps = db_sampled_steps if db_sampled_steps else set(all_steps)
    ordered_steps = sorted(base_steps | {int(st) for st in trajectories} | raced)
    filtered = filter_raced_trajectories(trajectories, ordered_steps, raced)
    prev_by_step = {ordered_steps[i]: ordered_steps[i - 1] for i in range(1, len(ordered_steps))}
    step0_raced = 0 in raced
    clear_prefixes_list = ["clip_"]
    if clear_laion:
        clear_prefixes_list.append("laion_aesthetic_")
    if clear_v2_5:
        clear_prefixes_list.append("v2_5_aesthetic_")
    write_clear_prefixes = tuple(clear_prefixes_list)

    updated = 0
    for ckpt in ckpts:
        step = ckpt.step
        if step in raced:
            continue
        if step in filtered:
            new_metrics = merge_clip_metrics(
                ckpt.metrics_json,
                filtered[step],
                clear_prefixes=write_clear_prefixes,
            )
            if ckpt.metrics_json != new_metrics:
                ckpt.metrics_json = new_metrics
                updated += 1
        elif ckpt.metrics_json:
            drop_keys: list[str] = []
            if step0_raced:
                drop_keys.append("clip_step0_delta")
            if prev_by_step.get(step) in raced:
                drop_keys.append("clip_step_delta")
            if not drop_keys:
                continue
            new_metrics = merge_clip_metrics(
                ckpt.metrics_json,
                None,
                clear_prefixes=(),
                clear_keys=drop_keys,
            )
            if ckpt.metrics_json != new_metrics:
                ckpt.metrics_json = new_metrics
                updated += 1
    return updated


async def persist_v2_5_trajectories(
    db: AsyncSession,
    run_id: str,
    valid_samples: Sequence[TrainingSample],
    v2_5_scores: Mapping[str, float],
    raced_steps: Collection[int],
) -> tuple[int, int]:
    """Persist per-checkpoint `v2_5_aesthetic_mean`/`min` without wiping failed steps.

    Steps in `raced_steps` are skipped. Steps where all samples failed V2.5 are left
    untouched so earlier V2.5 values survive. Steps with a partial failure keep any
    previously stored V2.5 values rather than silently replacing a full mean with a
    subset; steps without prior V2.5 values store the scored subset.
    Returns `(checkpoints_updated, samples_scored)`.
    """
    raced = {int(s) for s in raced_steps}
    samples_by_step: dict[int, list[TrainingSample]] = {}
    for sample in valid_samples:
        samples_by_step.setdefault(int(sample.step), []).append(sample)

    per_step_update: dict[int, tuple[dict[str, float], bool]] = {}
    scored_samples = 0
    for step, step_samples in samples_by_step.items():
        if step in raced:
            continue
        vals = [
            float(v2_5_scores[s.id])
            for s in step_samples
            if s.id in v2_5_scores and math.isfinite(float(v2_5_scores[s.id]))
        ]
        if not vals:
            continue
        scored_samples += len(vals)
        had_failure = len(vals) < len(step_samples)
        per_step_update[step] = (
            {
                "v2_5_aesthetic_mean": round(float(np.mean(vals)), _TRAJ_DECIMALS),
                "v2_5_aesthetic_min": round(float(np.min(vals)), _TRAJ_DECIMALS),
            },
            had_failure,
        )

    if not per_step_update:
        return 0, 0

    ckpts = list(
        (
            await db.execute(
                select(TrainingCheckpoint)
                .where(TrainingCheckpoint.run_id == run_id)
                .order_by(TrainingCheckpoint.step.asc())
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
    )
    updated = 0
    for ckpt in ckpts:
        entry = per_step_update.get(ckpt.step)
        if entry is None:
            continue
        metrics, had_failure = entry
        has_existing = isinstance(ckpt.metrics_json, dict) and (
            "v2_5_aesthetic_mean" in ckpt.metrics_json or "v2_5_aesthetic_min" in ckpt.metrics_json
        )
        if had_failure and has_existing:
            continue
        new_metrics = merge_clip_metrics(
            ckpt.metrics_json,
            metrics,
            clear_prefixes=("v2_5_aesthetic_",),
        )
        if ckpt.metrics_json != new_metrics:
            ckpt.metrics_json = new_metrics
            updated += 1
    return updated, scored_samples


async def compute_and_persist_trajectories(
    db: AsyncSession,
    run_id: str,
    valid_samples: Sequence[TrainingSample],
    match_cosines: Mapping[str, float | None],
    sample_vectors: np.ndarray,
    corpus_vectors: np.ndarray | None = None,
    sampled_steps: Sequence[int] = (),
    raced_steps: Collection[int] = (),
    *,
    corpus_centroid: np.ndarray | None = None,
    laion_scores: Mapping[str, float] | None = None,
    v2_5_scores: Mapping[str, float] | None = None,
    clear_laion: bool = True,
    clear_v2_5: bool = False,
) -> tuple[int, int, int]:
    """Compute checkpoint trajectories on the CPU executor and persist them to DB.

    Returns `(trajectories_updated, laion_aesthetic_scored, v2_5_aesthetic_scored)`.
    """
    traj_inputs = [
        TrajectorySampleInput(
            sample_id=s.id,
            step=s.step,
            prompt_index=s.prompt_index,
            nn_cosine=match_cosines.get(s.id),
        )
        for s in valid_samples
    ]
    loop = asyncio.get_running_loop()
    trajectories = await loop.run_in_executor(
        None,
        functools.partial(
            compute_checkpoint_trajectories_sync,
            traj_inputs,
            sample_vectors,
            corpus_vectors,
            corpus_centroid=corpus_centroid,
            laion_scores=laion_scores,
            v2_5_scores=v2_5_scores,
            sampled_steps=sampled_steps,
        ),
    )
    trajectories_updated = await persist_checkpoint_trajectories(
        db,
        run_id,
        trajectories,
        raced_steps,
        clear_laion=clear_laion,
        clear_v2_5=clear_v2_5,
    )
    raced = set(raced_steps)
    laion_scored = (
        sum(1 for s in valid_samples if s.step not in raced and s.id in laion_scores)
        if laion_scores
        else 0
    )
    v2_5_scored = (
        sum(1 for s in valid_samples if s.step not in raced and s.id in v2_5_scores)
        if v2_5_scores
        else 0
    )
    return trajectories_updated, laion_scored, v2_5_scored
