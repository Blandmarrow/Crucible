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

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from backend.services.training.loss_parser import (
    downsample_loss_curve,
    parse_loss_csv,
    summarize_loss_series,
)
from backend.services.training.queries import (
    get_run_detail,
    get_sample_file_path,
    list_runs,
    serialize_checkpoint,
    serialize_sample,
)
from backend.services.training.sanitize import (
    sanitize_hyperparams,
    sanitize_model_name_or_path,
)
from backend.services.training.sidecar import probe_crucible_sidecar, resolve_sidecar_link
from backend.services.training.sync import sync_run
from backend.services.training.types import (
    DEFAULT_MEMORIZATION_THRESHOLD,
    VALID_RUN_STATUSES,
    VALID_TRAINERS,
    ParsedCheckpoint,
    ParsedRun,
    ParsedSample,
    SidecarLink,
)
from backend.utils import FileInUseError, InsufficientDiskSpaceError, regex_error

logger = logging.getLogger(__name__)

__all__ = [
    "TrainingNotFoundError",
    "TrainingTimeoutError",
    "TrainingValidationError",
    "delete_run",
    "enqueue_memorization_check",
    "get_run_detail",
    "get_sample_file_path",
    "import_run",
    "list_runs",
    "preview_import",
    "sync_run",
    "update_checkpoint",
    "update_run",
]

_PREVIEW_SAMPLE_FIELDS = ("step", "prompt_index", "prompt_text", "seed", "source_filename", "timestamp_ms")
_PREVIEW_CKPT_FIELDS = ("step", "epoch", "filename", "loss_mean", "lr", "metrics_json")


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


def _make_checkpoint_row(run_id: str, ckpt: ParsedCheckpoint, now: datetime) -> TrainingCheckpoint:
    return TrainingCheckpoint(
        run_id=run_id, step=ckpt.step, epoch=ckpt.epoch, filename=ckpt.filename,
        loss_mean=ckpt.loss_mean, lr=ckpt.lr, metrics_json=ckpt.metrics_json,
        notes="", created_at=now,
    )


def _make_sample_row(
    run_id: str,
    ckpt_id: str,
    sample: ParsedSample,
    copied: storage.CopiedSample,
    now: datetime,
    *,
    prompt_index: int | None = None,
) -> TrainingSample:
    return TrainingSample(
        run_id=run_id, checkpoint_id=ckpt_id, step=sample.step,
        prompt_index=sample.prompt_index if prompt_index is None else prompt_index,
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
    warnings = list(parsed.warnings)
    if sidecar_link is not None and sidecar_link.stale:
        warnings.append("Export sidecar is marked stale; import will not auto-link this export")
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
        "warnings": warnings,
    }


async def _resolve_import_links(
    db: AsyncSession, dataset_id: str, parsed: ParsedRun, *,
    export_id: str | None, version_id: str | None, version_dirty: bool | None,
    explicit_export: DatasetExport | None,
    export_id_explicit: bool = False,
    version_id_explicit: bool = False,
    version_dirty_explicit: bool = False,
) -> tuple[str | None, str | None, bool | None, list[str]]:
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

    link = await _probe_sidecar_for_folders(db, parsed.dataset_folders, dataset_id=dataset_id)
    if link is not None and link.matched_dataset and link.dataset_id == dataset_id:
        if link.stale:
            if not export_id_explicit:
                warnings.append("Export sidecar is marked stale; skipped auto-linking export")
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


async def _create_notes_only_run(
    db: AsyncSession,
    dataset_id: str,
    *,
    trainer: str,
    name: str | None,
    parent_run_id: str | None,
    version_id: str | None,
    version_dirty: bool | None,
    export_id: str | None,
    explicit_export: DatasetExport | None,
    version_id_explicit: bool = False,
    version_dirty_explicit: bool = False,
    notes: str,
    base_model: str | None,
    base_model_arch: str | None,
    loss_csv_path: Path | None,
    loss_csv_text: str | None,
    manual_hyperparams: dict[str, Any] | None,
) -> dict[str, Any]:
    """Create a `notes_only` training run without a trainer folder on disk."""
    if trainer not in VALID_TRAINERS:
        raise TrainingValidationError(
            f"Unsupported trainer {trainer!r}; expected one of {', '.join(VALID_TRAINERS)}"
        )
    cleaned_name = (name or "").strip()
    if not cleaned_name:
        raise TrainingValidationError("Training run name is required for notes-only runs")

    warnings: list[str] = []
    eff_export_id = export_id
    eff_version_id = (
        version_id
        if version_id_explicit
        else (version_id if version_id is not None else (explicit_export.version_id if explicit_export else None))
    )
    if (
        explicit_export is not None
        and eff_version_id is not None
        and explicit_export.version_id is not None
        and eff_version_id != explicit_export.version_id
    ):
        warnings.append("Selected export belongs to a different snapshot than the selected version_id")
        eff_version_dirty = version_dirty if version_dirty_explicit else None
    elif version_id_explicit and eff_version_id is None:
        eff_version_dirty = version_dirty if version_dirty_explicit else None
    else:
        eff_version_dirty = (
            version_dirty
            if version_dirty_explicit
            else (version_dirty if version_dirty is not None else (explicit_export.version_dirty if explicit_export else None))
        )

    loss_curve: list[dict[str, Any]] | None = None
    loss_summary: dict[str, Any] | None = None
    if (loss_csv_text is not None and loss_csv_text.strip()) or loss_csv_path is not None:
        csv_source: Path | str = loss_csv_text if (loss_csv_text is not None and loss_csv_text.strip()) else loss_csv_path  # type: ignore[assignment]
        loop = asyncio.get_running_loop()
        try:
            series = await loop.run_in_executor(None, parse_loss_csv, csv_source)
        except (ValueError, OSError) as exc:
            raise TrainingValidationError(str(exc)) from exc
        warnings.extend(series.warnings)
        if series.points:
            loss_curve = downsample_loss_curve(series.points)
            loss_summary = summarize_loss_series(series)

    parsed_hp = sanitize_hyperparams(manual_hyperparams) if isinstance(manual_hyperparams, dict) else {}
    dataset_summary = await storage.build_dataset_summary(
        db, dataset_id, export_id=eff_export_id, version_id=eff_version_id
    )
    run_id = str(uuid4())
    now = utcnow()
    db.add(TrainingRun(
        id=run_id, dataset_id=dataset_id, parent_run_id=parent_run_id,
        version_id=eff_version_id, version_dirty=eff_version_dirty, export_id=eff_export_id,
        name=cleaned_name, trainer=trainer, status="notes_only",
        base_model=sanitize_model_name_or_path(base_model) if base_model else None,
        base_model_arch=base_model_arch.strip() if isinstance(base_model_arch, str) and base_model_arch.strip() else None,
        source_dir=None, import_config_json=None,
        parsed_hyperparams_json=parsed_hp, dataset_summary_json=dataset_summary,
        loss_curve_json=loss_curve, loss_summary_json=loss_summary,
        raw_config_text=None, notes=notes or "",
        last_synced_at=None, created_at=now, updated_at=now,
    ))
    await db.commit()
    detail = await get_run_detail(db, run_id, include_raw_config=False)
    detail["warnings"] = warnings
    return detail


async def import_run(
    db: AsyncSession, dataset_id: str, *,
    trainer: str = "generic", source_dir: Path | None = None, name: str | None = None,
    status: str | None = None, parent_run_id: str | None = None,
    version_id: str | None = None, version_dirty: bool | None = None,
    export_id: str | None = None,
    export_id_explicit: bool = False,
    version_id_explicit: bool = False,
    version_dirty_explicit: bool = False,
    notes: str = "", selected_steps: list[int] | None = None,
    excluded_steps: list[int] | None = None,
    step_regex: str | None = None, sample_subdir: str | None = None,
    config_path: Path | None = None, loss_csv_path: Path | None = None,
    loss_csv_text: str | None = None, manual_hyperparams: dict[str, Any] | None = None,
    base_model: str | None = None, base_model_arch: str | None = None,
) -> dict[str, Any]:
    """Import an external training run (or create a notes-only run), persisting DB rows."""
    ds = await _require_dataset(db, dataset_id)
    if status is not None:
        _validate_status(status)
    await _validate_parent_run(db, dataset_id, parent_run_id)
    await _validate_dataset_child(db, DatasetVersion, version_id, dataset_id, "Dataset snapshot")
    explicit_export = await _validate_dataset_child(db, DatasetExport, export_id, dataset_id, "Dataset export")

    cfg_path, csv_path = _as_opt_path(config_path), _as_opt_path(loss_csv_path)
    if source_dir is None or not str(source_dir).strip():
        if status != "notes_only":
            raise TrainingValidationError("source_dir is required unless status is 'notes_only'")
        return await _create_notes_only_run(
            db, dataset_id,
            trainer=trainer, name=name, parent_run_id=parent_run_id,
            version_id=version_id, version_dirty=version_dirty,
            export_id=export_id, explicit_export=explicit_export,
            version_id_explicit=version_id_explicit, version_dirty_explicit=version_dirty_explicit,
            notes=notes, base_model=base_model, base_model_arch=base_model_arch,
            loss_csv_path=csv_path, loss_csv_text=loss_csv_text,
            manual_hyperparams=manual_hyperparams,
        )

    src_dir = Path(source_dir)
    parsed = await _parse_in_executor(
        trainer, src_dir,
        step_regex=step_regex, sample_subdir=sample_subdir, config_path=cfg_path,
        loss_csv_path=csv_path, loss_csv_text=loss_csv_text, manual_hyperparams=manual_hyperparams,
    )
    eff_export_id, eff_version_id, eff_version_dirty, link_warnings = await _resolve_import_links(
        db, dataset_id, parsed,
        export_id=export_id, version_id=version_id, version_dirty=version_dirty,
        explicit_export=explicit_export,
        export_id_explicit=export_id_explicit,
        version_id_explicit=version_id_explicit,
        version_dirty_explicit=version_dirty_explicit,
    )

    chosen_ckpts = _filter_checkpoints(parsed.checkpoints, selected_steps)
    chosen_steps = {c.step for c in chosen_ckpts}
    if excluded_steps is not None:
        resolved_excluded_steps = sorted({int(s) for s in excluded_steps} - chosen_steps)
    elif selected_steps is not None:
        resolved_excluded_steps = sorted({c.step for c in parsed.checkpoints} - chosen_steps)
    else:
        resolved_excluded_steps = []
    flat_pairs = [(ckpt.step, s) for ckpt in chosen_ckpts for s in ckpt.samples]
    run_id = str(uuid4())
    ds_folder = Path(ds.folder_path)
    try:
        copied_list = await asyncio.get_running_loop().run_in_executor(
            None, storage.copy_run_samples, ds_folder, run_id, [s for _, s in flat_pairs]
        )
    except (FileInUseError, InsufficientDiskSpaceError):
        await storage.delete_run_files(ds_folder, run_id)
        raise
    except (FileNotFoundError, ValueError, OSError) as exc:
        try:
            await storage.delete_run_files(ds_folder, run_id)
        except Exception:
            logger.warning("training.service: cleanup failed after copy error for %s", run_id, exc_info=True)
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
            "excluded_steps": resolved_excluded_steps,
        }
        if manual_hyperparams is not None:
            import_config["manual_hyperparams"] = sanitize_hyperparams(dict(manual_hyperparams))

        eff_base_model = (
            sanitize_model_name_or_path(base_model)
            if base_model and base_model.strip()
            else parsed.base_model
        )
        eff_base_arch = (
            base_model_arch.strip()
            if isinstance(base_model_arch, str) and base_model_arch.strip()
            else parsed.base_model_arch
        )

        now = utcnow()
        db.add(TrainingRun(
            id=run_id, dataset_id=dataset_id, parent_run_id=parent_run_id,
            version_id=eff_version_id, version_dirty=eff_version_dirty, export_id=eff_export_id,
            name=(name or "").strip() or parsed.name, trainer=parsed.trainer,
            status=status or parsed.status, base_model=eff_base_model,
            base_model_arch=eff_base_arch, source_dir=str(src_dir),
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

    detail = await get_run_detail(db, run_id, include_raw_config=False)
    detail["warnings"] = [*parsed.warnings, *link_warnings]
    return detail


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
    old_export_id = run_row.export_id
    old_version_id = run_row.version_id
    linked_export: DatasetExport | None = None
    if "version_id" in updates:
        await _validate_dataset_child(db, DatasetVersion, updates["version_id"], run_row.dataset_id, "Dataset snapshot")
        run_row.version_id = updates["version_id"]
    if "version_dirty" in updates:
        run_row.version_dirty = updates["version_dirty"]
    if "export_id" in updates:
        linked_export = await _validate_dataset_child(
            db, DatasetExport, updates["export_id"], run_row.dataset_id, "Dataset export"
        )
        run_row.export_id = updates["export_id"]
    if (
        ("export_id" in updates or "version_id" in updates)
        and "version_dirty" not in updates
        and (run_row.export_id != old_export_id or run_row.version_id != old_version_id)
    ):
        if run_row.export_id is not None:
            if linked_export is None:
                linked_export = await db.get(DatasetExport, run_row.export_id)
            run_row.version_dirty = (
                linked_export.version_dirty
                if linked_export is not None and linked_export.version_id == run_row.version_id
                else None
            )
        else:
            run_row.version_dirty = None
    if "base_model" in updates:
        val = updates["base_model"]
        run_row.base_model = sanitize_model_name_or_path(val) if isinstance(val, str) and val.strip() else None
    if "base_model_arch" in updates:
        val = updates["base_model_arch"]
        run_row.base_model_arch = val.strip() if isinstance(val, str) and val.strip() else None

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
    return serialize_checkpoint(ckpt, [serialize_sample(s) for s in samples])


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
