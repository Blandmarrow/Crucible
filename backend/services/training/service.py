"""Business logic for M14 Phase 5a training run preview, import, sync, and CRUD.

Zero router or FastAPI imports: raises domain exceptions (`TrainingNotFoundError`,
`TrainingValidationError`, `TrainingTimeoutError`) that `routers/training.py`
translates to HTTP status codes, while `storage.resolve_sample_path` and
`utils.FileInUseError` propagate their containment / locked-file semantics cleanly.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from backend.database import utcnow
from backend.models import (
    BackgroundJob,
    Dataset,
    DatasetExport,
    DatasetVersion,
    TrainingCheckpoint,
    TrainingRun,
    TrainingSample,
)
from backend.services.training import storage
from backend.services.training.importers import get_importer
from backend.services.training.sidecar import probe_crucible_sidecar, resolve_sidecar_link
from backend.services.training.types import (
    DEFAULT_MEMORIZATION_THRESHOLD,
    VALID_RUN_STATUSES,
    VALID_TRAINERS,
    ParsedCheckpoint,
    ParsedRun,
    ParsedSample,
    SidecarLink,
    SyncDiff,
)
from backend.utils import regex_error

logger = logging.getLogger(__name__)

_SAMPLE_OUT_FIELDS = (
    "id", "run_id", "checkpoint_id", "step", "prompt_index", "prompt_text",
    "seed", "rel_path", "source_filename", "source_mtime_ns", "width", "height",
    "nn_image_id", "nn_cosine", "nn_flagged", "created_at",
)
_CKPT_OUT_FIELDS = (
    "id", "run_id", "step", "epoch", "filename", "loss_mean", "lr",
    "metrics_json", "notes", "created_at",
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
_PREVIEW_SAMPLE_FIELDS = ("step", "prompt_index", "prompt_text", "seed", "source_filename", "timestamp_ms")
_PREVIEW_CKPT_FIELDS = ("step", "epoch", "filename", "loss_mean", "lr", "metrics_json")
_CKPT_SYNC_FIELDS = ("loss_mean", "lr", "metrics_json", "filename", "epoch")


class TrainingNotFoundError(LookupError):
    """Raised when a dataset, training run, checkpoint, or sample cannot be found."""


class TrainingValidationError(ValueError):
    """Raised on invalid training run arguments, paths, or cross-dataset links."""


class TrainingTimeoutError(TimeoutError):
    """Raised when user-supplied regex matching exceeds its time budget."""


async def _require_dataset(db: AsyncSession, dataset_id: str) -> Dataset:
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        raise TrainingNotFoundError("Dataset not found")
    return ds


async def _validate_dataset_child(
    db: AsyncSession, model: type[Any], row_id: str | None, dataset_id: str, label: str
) -> Any:
    if row_id is None:
        return None
    row = await db.get(model, row_id)
    if row is None or row.dataset_id != dataset_id:
        raise TrainingValidationError(f"{label} not found in this dataset")
    return row


async def _validate_parent_run(
    db: AsyncSession, dataset_id: str, parent_run_id: str | None, *, self_run_id: str | None = None
) -> TrainingRun | None:
    if parent_run_id is None:
        return None
    if self_run_id is not None and parent_run_id == self_run_id:
        raise TrainingValidationError("A training run cannot be its own parent")
    parent = await _validate_dataset_child(db, TrainingRun, parent_run_id, dataset_id, "Parent training run")
    if self_run_id is not None:
        seen = {self_run_id, parent.id}
        cur_id = parent.parent_run_id
        while cur_id is not None:
            if cur_id in seen:
                raise TrainingValidationError("Parent training run link would create a cycle")
            seen.add(cur_id)
            ancestor = await db.get(TrainingRun, cur_id)
            cur_id = ancestor.parent_run_id if ancestor is not None else None
    return parent


def _validate_status(status: str) -> str:
    if status not in VALID_RUN_STATUSES:
        raise TrainingValidationError(
            f"Invalid status {status!r}; expected one of {', '.join(VALID_RUN_STATUSES)}"
        )
    return status


def _as_opt_path(raw: Path | str | None) -> Path | None:
    return Path(raw) if raw is not None and str(raw).strip() else None


async def _parse_in_executor(trainer: str, source_dir: Path, **options: Any) -> ParsedRun:
    if trainer not in VALID_TRAINERS:
        raise TrainingValidationError(
            f"Unsupported trainer {trainer!r}; expected one of {', '.join(VALID_TRAINERS)}"
        )
    if not source_dir.is_dir():
        raise TrainingValidationError(f"Training run folder does not exist: {source_dir}")
    cfg_path = _as_opt_path(options.get("config_path"))
    csv_path = _as_opt_path(options.get("loss_csv_path"))
    if cfg_path is not None and not cfg_path.is_file():
        raise TrainingValidationError(f"Config file not found: {cfg_path}")
    if csv_path is not None and not csv_path.is_file():
        raise TrainingValidationError(f"Loss CSV file not found: {csv_path}")

    importer = get_importer(trainer)
    cleaned = {k: v for k, v in options.items() if v is not None}
    if cfg_path is not None:
        cleaned["config_path"] = cfg_path
    if csv_path is not None:
        cleaned["loss_csv_path"] = csv_path

    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(None, lambda: importer.parse_run(source_dir, **cleaned))
    except TimeoutError as exc:
        raise TrainingTimeoutError(str(exc)) from exc
    except (ValueError, regex_error, OSError) as exc:
        raise TrainingValidationError(str(exc)) from exc


async def _probe_sidecar_for_folders(
    db: AsyncSession, dataset_folders: tuple[str, ...], *, dataset_id: str
) -> SidecarLink | None:
    """Probe candidate dataset folders for `.crucible-export.json` (M14-01)."""
    if not dataset_folders:
        return None
    loop = asyncio.get_running_loop()
    first_matched: SidecarLink | None = None
    first_found: SidecarLink | None = None

    for raw_folder in dataset_folders:
        raw_sidecar, probed_path = await loop.run_in_executor(None, probe_crucible_sidecar, raw_folder)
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


def _serialize_sample(sample: TrainingSample) -> dict[str, Any]:
    return {k: getattr(sample, k) for k in _SAMPLE_OUT_FIELDS}


def _serialize_checkpoint(ckpt: TrainingCheckpoint, samples: list[dict[str, Any]]) -> dict[str, Any]:
    return {**{k: getattr(ckpt, k) for k in _CKPT_OUT_FIELDS}, "samples": samples}


def _serialize_run_summary(
    run: TrainingRun,
    *,
    checkpoint_count: int,
    sample_count: int,
    version_name: str | None,
    parent_run_name: str | None,
) -> dict[str, Any]:
    return {
        **{k: getattr(run, k) for k in _RUN_OUT_FIELDS},
        "parsed_hyperparams_json": run.parsed_hyperparams_json or {},
        "dataset_summary_json": run.dataset_summary_json or {},
        "version_name": version_name,
        "parent_run_name": parent_run_name,
        "checkpoint_count": checkpoint_count,
        "sample_count": sample_count,
    }


def _make_checkpoint_row(run_id: str, ckpt: ParsedCheckpoint, now: datetime) -> TrainingCheckpoint:
    return TrainingCheckpoint(
        run_id=run_id, step=ckpt.step, epoch=ckpt.epoch, filename=ckpt.filename,
        loss_mean=ckpt.loss_mean, lr=ckpt.lr, metrics_json=ckpt.metrics_json,
        notes="", created_at=now,
    )


def _make_sample_row(
    run_id: str, ckpt_id: str, sample: ParsedSample, copied: storage.CopiedSample, now: datetime
) -> TrainingSample:
    return TrainingSample(
        run_id=run_id, checkpoint_id=ckpt_id, step=sample.step, prompt_index=sample.prompt_index,
        prompt_text=sample.prompt_text, seed=sample.seed, rel_path=copied.rel_path,
        source_filename=copied.source_filename, source_mtime_ns=copied.source_mtime_ns,
        width=copied.width, height=copied.height, created_at=now,
    )


def _filter_checkpoints(
    checkpoints: tuple[ParsedCheckpoint, ...], selected_steps: list[int] | None
) -> list[ParsedCheckpoint]:
    if selected_steps is None:
        return list(checkpoints)
    wanted = set(selected_steps)
    return [c for c in checkpoints if c.step in wanted]


async def _load_link_names(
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


async def preview_import(
    db: AsyncSession, dataset_id: str, *,
    trainer: str, source_dir: Path, step_regex: str | None = None,
    sample_subdir: str | None = None, config_path: Path | None = None,
    loss_csv_path: Path | None = None, loss_csv_text: str | None = None,
    manual_hyperparams: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Preview an external training run folder with zero disk copies and zero DB writes."""
    await _require_dataset(db, dataset_id)
    parsed = await _parse_in_executor(
        trainer, Path(source_dir),
        step_regex=step_regex, sample_subdir=sample_subdir, config_path=config_path,
        loss_csv_path=loss_csv_path, loss_csv_text=loss_csv_text, manual_hyperparams=manual_hyperparams,
    )
    sidecar_link = await _probe_sidecar_for_folders(db, parsed.dataset_folders, dataset_id=dataset_id)
    preview_ckpts = [
        {
            **{k: getattr(c, k) for k in _PREVIEW_CKPT_FIELDS},
            "sample_count": len(c.samples),
            "samples": [{k: getattr(s, k) for k in _PREVIEW_SAMPLE_FIELDS} for s in c.samples],
        }
        for c in parsed.checkpoints
    ]
    return {
        "trainer": parsed.trainer, "name": parsed.name, "status": parsed.status,
        "base_model": parsed.base_model, "base_model_arch": parsed.base_model_arch,
        "parsed_hyperparams": parsed.parsed_hyperparams,
        "has_raw_config": parsed.raw_config_text is not None,
        "checkpoints": preview_ckpts, "total_checkpoints": len(preview_ckpts),
        "total_samples": sum(c["sample_count"] for c in preview_ckpts),
        "loss_curve": parsed.loss_curve, "loss_summary": parsed.loss_summary,
        "sidecar_link": dataclasses.asdict(sidecar_link) if sidecar_link is not None else None,
        "warnings": list(parsed.warnings),
    }


async def _resolve_import_links(
    db: AsyncSession, dataset_id: str, parsed: ParsedRun, *,
    export_id: str | None, version_id: str | None, version_dirty: bool | None,
    explicit_export: DatasetExport | None,
) -> tuple[str | None, str | None, bool | None]:
    if explicit_export is not None:
        return (
            export_id,
            version_id if version_id is not None else explicit_export.version_id,
            version_dirty if version_dirty is not None else explicit_export.version_dirty,
        )
    link = await _probe_sidecar_for_folders(db, parsed.dataset_folders, dataset_id=dataset_id)
    if link is not None and link.matched_dataset and link.dataset_id == dataset_id:
        if link.matched_export and link.export_id is not None:
            export_id = link.export_id
        if version_id is None and link.version_id is not None:
            version_id = link.version_id
        if version_dirty is None and link.version_dirty is not None:
            version_dirty = link.version_dirty
    return export_id, version_id, version_dirty


async def import_run(
    db: AsyncSession, dataset_id: str, *,
    trainer: str, source_dir: Path, name: str | None = None, status: str | None = None,
    parent_run_id: str | None = None, version_id: str | None = None,
    version_dirty: bool | None = None, export_id: str | None = None,
    notes: str = "", selected_steps: list[int] | None = None,
    step_regex: str | None = None, sample_subdir: str | None = None,
    config_path: Path | None = None, loss_csv_path: Path | None = None,
    loss_csv_text: str | None = None, manual_hyperparams: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Import an external training run, copying selected samples and persisting DB rows."""
    ds = await _require_dataset(db, dataset_id)
    if status is not None:
        _validate_status(status)
    await _validate_parent_run(db, dataset_id, parent_run_id)
    await _validate_dataset_child(db, DatasetVersion, version_id, dataset_id, "Dataset snapshot")
    explicit_export = await _validate_dataset_child(db, DatasetExport, export_id, dataset_id, "Dataset export")

    src_dir, cfg_path, csv_path = Path(source_dir), _as_opt_path(config_path), _as_opt_path(loss_csv_path)
    parsed = await _parse_in_executor(
        trainer, src_dir,
        step_regex=step_regex, sample_subdir=sample_subdir, config_path=cfg_path,
        loss_csv_path=csv_path, loss_csv_text=loss_csv_text, manual_hyperparams=manual_hyperparams,
    )
    eff_export_id, eff_version_id, eff_version_dirty = await _resolve_import_links(
        db, dataset_id, parsed,
        export_id=export_id, version_id=version_id, version_dirty=version_dirty, explicit_export=explicit_export,
    )

    chosen_ckpts = _filter_checkpoints(parsed.checkpoints, selected_steps)
    flat_pairs = [(ckpt.step, s) for ckpt in chosen_ckpts for s in ckpt.samples]
    run_id = str(uuid4())
    ds_folder = Path(ds.folder_path)
    try:
        copied_list = await asyncio.get_running_loop().run_in_executor(
            None, storage.copy_run_samples, ds_folder, run_id, [s for _, s in flat_pairs]
        )
    except (FileNotFoundError, ValueError) as exc:
        raise TrainingValidationError(str(exc)) from exc

    copied_by_key = {(step, s.prompt_index): c for (step, s), c in zip(flat_pairs, copied_list)}
    try:
        dataset_summary = await storage.build_dataset_summary(
            db, dataset_id, export_id=eff_export_id, version_id=eff_version_id
        )
        import_config: dict[str, Any] = {
            "step_regex": step_regex, "sample_subdir": sample_subdir,
            "config_path": str(cfg_path) if cfg_path else None,
            "loss_csv_path": str(csv_path) if csv_path else None,
            "selected_steps_mode": "all" if selected_steps is None else "explicit",
        }
        if manual_hyperparams is not None:
            import_config["manual_hyperparams"] = dict(manual_hyperparams)

        now = utcnow()
        db.add(TrainingRun(
            id=run_id, dataset_id=dataset_id, parent_run_id=parent_run_id,
            version_id=eff_version_id, version_dirty=eff_version_dirty, export_id=eff_export_id,
            name=(name or "").strip() or parsed.name, trainer=parsed.trainer,
            status=status or parsed.status, base_model=parsed.base_model,
            base_model_arch=parsed.base_model_arch, source_dir=str(src_dir),
            import_config_json=import_config, parsed_hyperparams_json=dict(parsed.parsed_hyperparams),
            dataset_summary_json=dataset_summary, loss_curve_json=parsed.loss_curve,
            loss_summary_json=parsed.loss_summary, raw_config_text=parsed.raw_config_text,
            notes=notes or "", last_synced_at=now, created_at=now, updated_at=now,
        ))
        await db.flush()

        for ckpt in chosen_ckpts:
            ckpt_row = _make_checkpoint_row(run_id, ckpt, now)
            db.add(ckpt_row)
            await db.flush()
            for sample in ckpt.samples:
                db.add(_make_sample_row(run_id, ckpt_row.id, sample, copied_by_key[(ckpt.step, sample.prompt_index)], now))

        await db.commit()
    except Exception:
        await db.rollback()
        try:
            await storage.delete_run_files(ds_folder, run_id)
        except Exception:
            logger.warning("training.service: cleanup failed after import error for %s", run_id, exc_info=True)
        raise

    return await get_run_detail(db, run_id, include_raw_config=False)


async def _sync_sample_row(
    db: AsyncSession, ds_folder: Path, run_id: str, ckpt_id: str,
    p_sample: ParsedSample, existing: TrainingSample | None, now: datetime,
) -> tuple[TrainingSample | None, int, int]:
    """Copy a new or changed sample during Sync, leaving unchanged rows untouched."""
    if (
        existing is not None
        and existing.source_filename == p_sample.source_filename
        and existing.source_mtime_ns == p_sample.source_mtime_ns
    ):
        return None, 0, 0

    try:
        copied = await storage.copy_single_sample(
            ds_folder, run_id, source_path=p_sample.source_path, step=p_sample.step,
            prompt_index=p_sample.prompt_index, source_filename=p_sample.source_filename,
            source_mtime_ns=p_sample.source_mtime_ns,
            existing_rel_path=existing.rel_path if existing is not None else None,
        )
    except (FileNotFoundError, ValueError) as exc:
        raise TrainingValidationError(str(exc)) from exc
    if existing is None:
        row = _make_sample_row(run_id, ckpt_id, p_sample, copied, now)
        db.add(row)
        return row, 1, 0

    existing.rel_path, existing.width, existing.height = copied.rel_path, copied.width, copied.height
    existing.source_filename, existing.source_mtime_ns = copied.source_filename, copied.source_mtime_ns
    existing.prompt_text, existing.seed = p_sample.prompt_text, p_sample.seed
    existing.clip_embedding = None
    existing.nn_image_id = existing.nn_cosine = None
    existing.nn_flagged = False
    return None, 0, 1


async def sync_run(
    db: AsyncSession,
    run_id: str,
    *,
    selected_steps: list[int] | None = None,
    loss_csv_path: Path | None = None,
    loss_csv_text: str | None = None,
) -> tuple[dict[str, Any], SyncDiff]:
    """Refresh an imported training run from `run.source_dir`, preserving notes & cached embeddings."""
    run_row = await db.get(TrainingRun, run_id)
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")
    ds = await _require_dataset(db, run_row.dataset_id)
    if not run_row.source_dir or not Path(run_row.source_dir).is_dir():
        raise TrainingValidationError("Training run source directory is missing or unavailable on disk")

    import_cfg = dict(run_row.import_config_json or {})
    effective_csv = str(loss_csv_path) if loss_csv_path is not None else import_cfg.get("loss_csv_path")
    if loss_csv_path is not None:
        import_cfg["loss_csv_path"] = str(loss_csv_path)

    parsed = await _parse_in_executor(
        run_row.trainer, Path(run_row.source_dir),
        step_regex=import_cfg.get("step_regex"), sample_subdir=import_cfg.get("sample_subdir"),
        config_path=import_cfg.get("config_path"), loss_csv_path=effective_csv,
        loss_csv_text=loss_csv_text, manual_hyperparams=import_cfg.get("manual_hyperparams"),
    )

    run_row.loss_curve_json, run_row.loss_summary_json = parsed.loss_curve, parsed.loss_summary
    run_row.parsed_hyperparams_json = dict(parsed.parsed_hyperparams)
    if parsed.raw_config_text is not None:
        run_row.raw_config_text = parsed.raw_config_text
    if parsed.base_model is not None:
        run_row.base_model = parsed.base_model
    if parsed.base_model_arch is not None:
        run_row.base_model_arch = parsed.base_model_arch
    if run_row.status in ("running", "stopped") and parsed.status == "completed":
        run_row.status = "completed"
    run_row.import_config_json = import_cfg

    existing_ckpts = {
        c.step: c for c in (await db.execute(select(TrainingCheckpoint).where(TrainingCheckpoint.run_id == run_id))).scalars()
    }
    existing_samples = {
        (s.step, s.prompt_index): s for s in (await db.execute(select(TrainingSample).where(TrainingSample.run_id == run_id))).scalars()
    }

    ds_folder, now = Path(ds.folder_path), utcnow()
    ckpts_added = ckpts_updated = samples_added = samples_updated = 0

    for p_ckpt in _filter_checkpoints(parsed.checkpoints, selected_steps):
        ckpt_row = existing_ckpts.get(p_ckpt.step)
        if ckpt_row is None:
            ckpt_row = _make_checkpoint_row(run_id, p_ckpt, now)
            db.add(ckpt_row)
            await db.flush()
            existing_ckpts[p_ckpt.step] = ckpt_row
            ckpts_added += 1
        elif any(getattr(ckpt_row, f) != getattr(p_ckpt, f) for f in _CKPT_SYNC_FIELDS):
            for f in _CKPT_SYNC_FIELDS:
                setattr(ckpt_row, f, getattr(p_ckpt, f))
            ckpts_updated += 1

        for p_sample in p_ckpt.samples:
            key = (p_sample.step, p_sample.prompt_index)
            created_row, add_n, upd_n = await _sync_sample_row(
                db, ds_folder, run_id, ckpt_row.id, p_sample, existing_samples.get(key), now
            )
            if created_row is not None:
                existing_samples[key] = created_row
            samples_added += add_n
            samples_updated += upd_n

    if samples_updated > 0:
        await db.flush()
        flagged_cnt = (await db.execute(
            select(func.count(TrainingSample.id)).where(
                TrainingSample.run_id == run_id, TrainingSample.nn_flagged.is_(True)
            )
        )).scalar() or 0
        run_row.memorization_flagged_count = int(flagged_cnt)

    run_row.last_synced_at = run_row.updated_at = now
    await db.commit()

    diff = SyncDiff(
        checkpoints_added=ckpts_added, checkpoints_updated=ckpts_updated,
        samples_added=samples_added, samples_updated=samples_updated,
        loss_steps_total=(parsed.loss_summary or {}).get("total_steps"),
        new_samples_need_clip_check=bool(samples_added or samples_updated),
        warnings=parsed.warnings,
    )
    return await get_run_detail(db, run_id, include_raw_config=False), diff


async def list_runs(db: AsyncSession, dataset_id: str) -> list[dict[str, Any]]:
    """Return lightweight training run summaries for `dataset_id` (newest first)."""
    await _require_dataset(db, dataset_id)
    runs = (await db.execute(
        select(TrainingRun).where(TrainingRun.dataset_id == dataset_id).order_by(TrainingRun.created_at.desc())
    )).scalars().all()
    if not runs:
        return []

    run_ids = [r.id for r in runs]
    ckpt_counts = dict((await db.execute(
        select(TrainingCheckpoint.run_id, func.count(TrainingCheckpoint.id))
        .where(TrainingCheckpoint.run_id.in_(run_ids)).group_by(TrainingCheckpoint.run_id)
    )).all())
    sample_counts = dict((await db.execute(
        select(TrainingSample.run_id, func.count(TrainingSample.id))
        .where(TrainingSample.run_id.in_(run_ids)).group_by(TrainingSample.run_id)
    )).all())
    version_names, parent_names = await _load_link_names(
        db,
        list({r.version_id for r in runs if r.version_id is not None}),
        list({r.parent_run_id for r in runs if r.parent_run_id is not None}),
    )
    return [
        _serialize_run_summary(
            r,
            checkpoint_count=int(ckpt_counts.get(r.id, 0)),
            sample_count=int(sample_counts.get(r.id, 0)),
            version_name=version_names.get(r.version_id) if r.version_id else None,
            parent_run_name=parent_names.get(r.parent_run_id) if r.parent_run_id else None,
        )
        for r in runs
    ]


async def get_run_detail(
    db: AsyncSession, run_id: str, *, include_raw_config: bool = False
) -> dict[str, Any]:
    """Return full run detail with ordered checkpoints and samples."""
    stmt = select(TrainingRun).where(TrainingRun.id == run_id)
    if include_raw_config:
        stmt = stmt.options(undefer(TrainingRun.raw_config_text))
    run_row = (await db.execute(stmt)).scalar_one_or_none()
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")

    version_names, parent_names = await _load_link_names(
        db,
        [run_row.version_id] if run_row.version_id else [],
        [run_row.parent_run_id] if run_row.parent_run_id else [],
    )
    ckpts = (await db.execute(
        select(TrainingCheckpoint).where(TrainingCheckpoint.run_id == run_id).order_by(TrainingCheckpoint.step.asc())
    )).scalars().all()
    samples = (await db.execute(
        select(TrainingSample).where(TrainingSample.run_id == run_id)
        .order_by(TrainingSample.step.asc(), TrainingSample.prompt_index.asc())
    )).scalars().all()

    samples_by_ckpt: dict[str, list[dict[str, Any]]] = {}
    for s in samples:
        samples_by_ckpt.setdefault(s.checkpoint_id, []).append(_serialize_sample(s))

    summary = _serialize_run_summary(
        run_row, checkpoint_count=len(ckpts), sample_count=len(samples),
        version_name=version_names.get(run_row.version_id) if run_row.version_id else None,
        parent_run_name=parent_names.get(run_row.parent_run_id) if run_row.parent_run_id else None,
    )
    summary["raw_config_text"] = run_row.raw_config_text if include_raw_config else None
    summary["checkpoints"] = [_serialize_checkpoint(c, samples_by_ckpt.get(c.id, [])) for c in ckpts]
    return summary


async def update_run(db: AsyncSession, run_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    """Patch mutable metadata fields on a `TrainingRun`."""
    run_row = await db.get(TrainingRun, run_id)
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")

    if "name" in updates:
        cleaned_name = (updates["name"] or "").strip()
        if not cleaned_name:
            raise TrainingValidationError("Training run name cannot be empty")
        run_row.name = cleaned_name
    if "status" in updates and updates["status"] is not None:
        run_row.status = _validate_status(updates["status"])
    if "notes" in updates:
        run_row.notes = updates["notes"] or ""
    if "parent_run_id" in updates:
        await _validate_parent_run(db, run_row.dataset_id, updates["parent_run_id"], self_run_id=run_row.id)
        run_row.parent_run_id = updates["parent_run_id"]
    if "version_id" in updates:
        await _validate_dataset_child(db, DatasetVersion, updates["version_id"], run_row.dataset_id, "Dataset snapshot")
        run_row.version_id = updates["version_id"]
    if "version_dirty" in updates:
        run_row.version_dirty = updates["version_dirty"]
    if "export_id" in updates:
        await _validate_dataset_child(db, DatasetExport, updates["export_id"], run_row.dataset_id, "Dataset export")
        run_row.export_id = updates["export_id"]
    for field in ("base_model", "base_model_arch"):
        if field in updates:
            val = updates[field]
            setattr(run_row, field, val.strip() if isinstance(val, str) and val.strip() else None)

    run_row.updated_at = utcnow()
    await db.commit()
    return await get_run_detail(db, run_id, include_raw_config=False)


async def update_checkpoint(
    db: AsyncSession, run_id: str, checkpoint_id: str, *, notes: str
) -> dict[str, Any]:
    """Update notes on one `TrainingCheckpoint` and return its serialized view."""
    ckpt = await db.get(TrainingCheckpoint, checkpoint_id)
    if ckpt is None or ckpt.run_id != run_id:
        raise TrainingNotFoundError("Training checkpoint not found")
    ckpt.notes = notes or ""
    run_row = await db.get(TrainingRun, run_id)
    if run_row is not None:
        run_row.updated_at = utcnow()
    await db.commit()
    await db.refresh(ckpt)
    samples = (await db.execute(
        select(TrainingSample).where(TrainingSample.checkpoint_id == ckpt.id).order_by(TrainingSample.prompt_index.asc())
    )).scalars().all()
    return _serialize_checkpoint(ckpt, [_serialize_sample(s) for s in samples])


async def delete_run(db: AsyncSession, run_id: str) -> None:
    """Delete a training run files-first so Windows lock errors return 409 safely."""
    run_row = await db.get(TrainingRun, run_id)
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")
    ds = await db.get(Dataset, run_row.dataset_id)
    if ds is not None:
        await storage.delete_run_files(Path(ds.folder_path), run_row.id)
    await db.delete(run_row)
    await db.commit()


async def get_sample_file_path(db: AsyncSession, sample_id: str) -> Path:
    """Resolve and validate the on-disk path of a copied `TrainingSample`."""
    sample = await db.get(TrainingSample, sample_id)
    if sample is None:
        raise TrainingNotFoundError("Training sample not found")
    run_row = await db.get(TrainingRun, sample.run_id)
    if run_row is None:
        raise TrainingNotFoundError("Training run not found")
    ds = await _require_dataset(db, run_row.dataset_id)
    resolved = storage.resolve_sample_path(Path(ds.folder_path), sample.rel_path)
    if not resolved.is_file():
        raise TrainingNotFoundError("Training sample file not found on disk")
    return resolved


async def enqueue_memorization_check(
    db: AsyncSession, run_id: str, *,
    threshold: float = DEFAULT_MEMORIZATION_THRESHOLD, force_reembed: bool = False, label: str | None = None,
) -> BackgroundJob:
    """Enqueue the CLIP nearest-neighbor memorization check background job."""
    if not (0.0 < float(threshold) <= 1.0):
        raise TrainingValidationError("threshold must be in (0.0, 1.0]")
    from backend.services.training.memorization import (
        enqueue_memorization_check as _enqueue_memorization_check,
    )

    try:
        return await _enqueue_memorization_check(
            db, run_id, threshold=threshold, force_reembed=force_reembed, label=label
        )
    except LookupError as exc:
        raise TrainingNotFoundError(str(exc)) from exc
    except ValueError as exc:
        raise TrainingValidationError(str(exc)) from exc
