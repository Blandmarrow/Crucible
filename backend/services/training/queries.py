"""Read queries and response serializers for M14 Phase 5a training runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import math

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.models import (
    Dataset,
    DatasetVersion,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
)
from backend.services.training import storage

_SAMPLE_OUT_FIELDS = (
    "id", "run_id", "checkpoint_id", "step", "prompt_index", "prompt_text",
    "seed", "rel_path", "source_filename", "source_mtime_ns", "width", "height",
    "nn_image_id", "nn_cosine", "nn_flagged", "created_at",
)
_CKPT_OUT_FIELDS = (
    "id", "run_id", "step", "epoch", "filename", "loss_mean", "lr",
    "metrics_json", "notes", "verdict", "created_at",
)
_RUN_OUT_FIELDS = (
    "id", "dataset_id", "parent_run_id", "version_id", "version_dirty",
    "export_id", "name", "trainer", "status", "base_model", "base_model_arch",
    "source_dir", "loss_curve_json", "loss_summary_json", "notes",
    "memorization_checked_at", "memorization_corpus_source",
    "memorization_corpus_count", "memorization_corpus_embedded",
    "memorization_threshold", "memorization_flagged_count",
    "last_synced_at", "created_at", "updated_at",
)


def serialize_sample(sample: TrainingSample) -> dict[str, Any]:
    return {k: getattr(sample, k) for k in _SAMPLE_OUT_FIELDS}


def serialize_checkpoint(ckpt: TrainingCheckpoint, samples: list[dict[str, Any]]) -> dict[str, Any]:
    return {**{k: getattr(ckpt, k) for k in _CKPT_OUT_FIELDS}, "samples": samples}


def _nonneg_step_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    step = int(value)
    return step if step >= 0 else None


def _compute_current_step(
    run: TrainingRun, max_checkpoint_step: int | None
) -> int | None:
    """Return the furthest observed step: max(loss log last step, highest checkpoint step)."""
    candidates: list[int] = []
    if max_checkpoint_step is not None and max_checkpoint_step >= 0:
        candidates.append(int(max_checkpoint_step))

    summary = run.loss_summary_json
    log_step: int | None = None
    if isinstance(summary, dict):
        log_step = _nonneg_step_int(summary.get("last_step"))
    if log_step is None and isinstance(run.loss_curve_json, list):
        for pt in run.loss_curve_json:
            if isinstance(pt, dict):
                s = _nonneg_step_int(pt.get("step"))
                if s is not None and (log_step is None or s > log_step):
                    log_step = s
    if log_step is not None:
        candidates.append(log_step)

    return max(candidates) if candidates else None


def serialize_run_summary(
    run: TrainingRun,
    *,
    checkpoint_count: int,
    sample_count: int,
    unchecked_sample_count: int = 0,
    version_name: str | None,
    parent_run_name: str | None,
    max_checkpoint_step: int | None = None,
    best_checkpoint_step: int | None = None,
    sweet_spot_steps: list[int] | None = None,
) -> dict[str, Any]:
    return {
        **{k: getattr(run, k) for k in _RUN_OUT_FIELDS},
        "parsed_hyperparams_json": run.parsed_hyperparams_json or {},
        "dataset_summary_json": run.dataset_summary_json or {},
        "version_name": version_name,
        "parent_run_name": parent_run_name,
        "checkpoint_count": checkpoint_count,
        "sample_count": sample_count,
        "unchecked_sample_count": unchecked_sample_count,
        "current_step": _compute_current_step(run, max_checkpoint_step),
        "best_checkpoint_step": best_checkpoint_step,
        "sweet_spot_steps": list(sweet_spot_steps) if sweet_spot_steps else [],
    }


async def load_link_names(
    db: AsyncSession, version_ids: list[str], parent_ids: list[str]
) -> tuple[dict[str, str], dict[str, str]]:
    version_names = (
        dict((await db.execute(select(DatasetVersion.id, DatasetVersion.name).where(DatasetVersion.id.in_(version_ids)))).all())
        if version_ids else {}
    )
    parent_names = (
        dict((await db.execute(select(TrainingRun.id, TrainingRun.name).where(TrainingRun.id.in_(parent_ids)))).all())
        if parent_ids else {}
    )
    return version_names, parent_names


async def list_runs(db: AsyncSession, dataset_id: str) -> list[dict[str, Any]]:
    """Return lightweight training run summaries for `dataset_id` (newest first)."""
    from backend.services.training.service import _require_dataset

    await _require_dataset(db, dataset_id)
    runs = (await db.execute(
        select(TrainingRun).where(TrainingRun.dataset_id == dataset_id).order_by(TrainingRun.created_at.desc())
    )).scalars().all()
    if not runs:
        return []

    run_ids = [r.id for r in runs]
    ckpt_rows = (await db.execute(
        select(
            TrainingCheckpoint.run_id,
            func.count(TrainingCheckpoint.id),
            func.max(TrainingCheckpoint.step),
        )
        .where(TrainingCheckpoint.run_id.in_(run_ids))
        .group_by(TrainingCheckpoint.run_id)
    )).all()
    ckpt_counts = {rid: int(cnt) for rid, cnt, _ in ckpt_rows}
    ckpt_max_steps = {
        rid: int(max_step) for rid, _, max_step in ckpt_rows if max_step is not None
    }
    sample_rows = (await db.execute(
        select(
            TrainingSample.run_id,
            func.count(TrainingSample.id),
            func.sum(case((TrainingSample.nn_cosine.is_(None), 1), else_=0)),
        )
        .where(TrainingSample.run_id.in_(run_ids)).group_by(TrainingSample.run_id)
    )).all()
    sample_counts = {rid: int(cnt) for rid, cnt, _ in sample_rows}
    unchecked_counts = {rid: int(unc or 0) for rid, _, unc in sample_rows}
    sweet_spot_rows = (await db.execute(
        select(TrainingCheckpoint.run_id, TrainingCheckpoint.step)
        .where(
            TrainingCheckpoint.run_id.in_(run_ids),
            TrainingCheckpoint.verdict == "sweet_spot",
        )
        .order_by(TrainingCheckpoint.step.asc())
    )).all()
    sweet_spots_by_run: dict[str, list[int]] = {}
    for rid, step in sweet_spot_rows:
        sweet_spots_by_run.setdefault(rid, []).append(int(step))
    version_names, parent_names = await load_link_names(
        db,
        list({r.version_id for r in runs if r.version_id is not None}),
        list({r.parent_run_id for r in runs if r.parent_run_id is not None}),
    )
    return [
        serialize_run_summary(
            r,
            checkpoint_count=ckpt_counts.get(r.id, 0),
            sample_count=sample_counts.get(r.id, 0),
            unchecked_sample_count=unchecked_counts.get(r.id, 0),
            version_name=version_names.get(r.version_id) if r.version_id else None,
            parent_run_name=parent_names.get(r.parent_run_id) if r.parent_run_id else None,
            max_checkpoint_step=ckpt_max_steps.get(r.id),
            best_checkpoint_step=(sweet_spots_by_run[r.id][0] if r.id in sweet_spots_by_run else None),
            sweet_spot_steps=sweet_spots_by_run.get(r.id, []),
        )
        for r in runs
    ]


async def get_run_detail(
    db: AsyncSession,
    run_id: str,
    *,
    include_raw_config: bool = False,
    populate_existing: bool = False,
) -> dict[str, Any]:
    """Return full run detail with ordered checkpoints and samples."""
    from backend.services.training.service import TrainingNotFoundError

    stmt = select(TrainingRun).where(TrainingRun.id == run_id)
    if include_raw_config:
        stmt = stmt.options(undefer(TrainingRun.raw_config_text))
    if populate_existing:
        stmt = stmt.execution_options(populate_existing=True)
    run_row = (await db.execute(stmt)).scalar_one_or_none()
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")

    version_names, parent_names = await load_link_names(
        db,
        [run_row.version_id] if run_row.version_id else [],
        [run_row.parent_run_id] if run_row.parent_run_id else [],
    )
    ckpt_stmt = (
        select(TrainingCheckpoint)
        .where(TrainingCheckpoint.run_id == run_id)
        .order_by(TrainingCheckpoint.step.asc())
    )
    sample_stmt = (
        select(TrainingSample)
        .where(TrainingSample.run_id == run_id)
        .order_by(TrainingSample.step.asc(), TrainingSample.prompt_index.asc())
    )
    if populate_existing:
        ckpt_stmt = ckpt_stmt.execution_options(populate_existing=True)
        sample_stmt = sample_stmt.execution_options(populate_existing=True)
    ckpts = (await db.execute(ckpt_stmt)).scalars().all()
    samples = (await db.execute(sample_stmt)).scalars().all()

    samples_by_ckpt: dict[str, list[dict[str, Any]]] = {}
    for s in samples:
        samples_by_ckpt.setdefault(s.checkpoint_id, []).append(serialize_sample(s))

    sweet_spot_steps = [int(c.step) for c in ckpts if c.verdict == "sweet_spot"]
    max_ckpt_step = max((int(c.step) for c in ckpts), default=None)
    summary = serialize_run_summary(
        run_row, checkpoint_count=len(ckpts), sample_count=len(samples),
        unchecked_sample_count=sum(1 for s in samples if s.nn_cosine is None),
        version_name=version_names.get(run_row.version_id) if run_row.version_id else None,
        parent_run_name=parent_names.get(run_row.parent_run_id) if run_row.parent_run_id else None,
        max_checkpoint_step=max_ckpt_step,
        best_checkpoint_step=(sweet_spot_steps[0] if sweet_spot_steps else None),
        sweet_spot_steps=sweet_spot_steps,
    )
    summary["raw_config_text"] = run_row.raw_config_text if include_raw_config else None
    summary["checkpoints"] = [serialize_checkpoint(c, samples_by_ckpt.get(c.id, [])) for c in ckpts]
    summary["warnings"] = []
    return summary


async def get_sample_file_path(db: AsyncSession, sample_id: str) -> Path:
    """Resolve and validate the on-disk path of a copied `TrainingSample`."""
    from backend.services.training.service import TrainingNotFoundError, _require_dataset

    sample = await db.get(TrainingSample, sample_id)
    if sample is None:
        raise TrainingNotFoundError("Training sample not found")
    run_row = await db.get(TrainingRun, sample.run_id)
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")
    ds: Dataset = await _require_dataset(db, run_row.dataset_id)
    resolved = storage.resolve_sample_path(Path(ds.folder_path), sample.rel_path)
    if not resolved.is_file():
        raise TrainingNotFoundError("Training sample file not found on disk")
    return resolved
