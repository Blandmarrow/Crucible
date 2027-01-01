"""Thin HTTP router for M14 Phase 5a LoRA training runs.

All domain logic lives in `backend/services/training/`. Client-supplied
filesystem paths are validated at the HTTP boundary via `utils.sanitize_abs_path`.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.schemas.training import (
    MemorizationCheckRequest,
    MemorizationCheckStartOut,
    TrainingCheckpointOut,
    TrainingCheckpointUpdate,
    TrainingImportPreviewOut,
    TrainingImportPreviewRequest,
    TrainingImportRequest,
    TrainingRunDetailOut,
    TrainingRunSummaryOut,
    TrainingRunUpdate,
    TrainingSyncDiffOut,
    TrainingSyncOut,
    TrainingSyncRequest,
)
from backend.services.training import (
    TrainingNotFoundError,
    TrainingValidationError,
    delete_run,
    enqueue_memorization_check,
    get_run_detail,
    get_sample_file_path,
    import_run,
    list_runs,
    preview_import,
    sync_run,
    update_checkpoint,
    update_run,
)
from backend.utils import InsufficientDiskSpaceError, sanitize_abs_path

router = APIRouter(tags=["training"])


def _optional_abs_path(raw: str | None) -> Path | None:
    if raw is None or not raw.strip():
        return None
    return sanitize_abs_path(raw.strip())


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, TrainingNotFoundError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, TrainingValidationError):
        raise HTTPException(400, str(exc)) from exc
    if isinstance(exc, TimeoutError):
        raise HTTPException(408, str(exc)) from exc
    if isinstance(exc, InsufficientDiskSpaceError):
        raise HTTPException(507, str(exc)) from exc
    raise exc


@router.post(
    "/datasets/{dataset_id}/training-runs/preview",
    response_model=TrainingImportPreviewOut,
)
async def preview_training_import(
    dataset_id: str,
    body: TrainingImportPreviewRequest,
    db: AsyncSession = Depends(get_db),
):
    source_dir = sanitize_abs_path(body.source_dir.strip())
    config_path = _optional_abs_path(body.config_path)
    loss_csv_path = _optional_abs_path(body.loss_csv_path)
    try:
        result = await preview_import(
            db,
            dataset_id,
            trainer=body.trainer,
            source_dir=source_dir,
            step_regex=body.step_regex,
            sample_subdir=body.sample_subdir,
            config_path=config_path,
            loss_csv_path=loss_csv_path,
            loss_csv_text=body.loss_csv_text,
            manual_hyperparams=body.manual_hyperparams,
        )
    except Exception as exc:
        _raise_http(exc)
    return TrainingImportPreviewOut.model_validate(result)


@router.post(
    "/datasets/{dataset_id}/training-runs",
    response_model=TrainingRunDetailOut,
    status_code=201,
)
async def create_training_run(
    dataset_id: str,
    body: TrainingImportRequest,
    db: AsyncSession = Depends(get_db),
):
    source_dir = _optional_abs_path(body.source_dir)
    config_path = _optional_abs_path(body.config_path)
    loss_csv_path = _optional_abs_path(body.loss_csv_path)
    try:
        detail = await import_run(
            db,
            dataset_id,
            trainer=body.trainer,
            source_dir=source_dir,
            name=body.name,
            status=body.status,
            base_model=body.base_model,
            base_model_arch=body.base_model_arch,
            parent_run_id=body.parent_run_id,
            version_id=body.version_id,
            version_dirty=body.version_dirty,
            export_id=body.export_id,
            export_id_explicit="export_id" in body.model_fields_set,
            version_id_explicit="version_id" in body.model_fields_set,
            version_dirty_explicit="version_dirty" in body.model_fields_set,
            notes=body.notes,
            selected_steps=body.selected_steps,
            excluded_steps=body.excluded_steps,
            step_regex=body.step_regex,
            sample_subdir=body.sample_subdir,
            config_path=config_path,
            loss_csv_path=loss_csv_path,
            loss_csv_text=body.loss_csv_text,
            manual_hyperparams=body.manual_hyperparams,
        )
    except Exception as exc:
        _raise_http(exc)
    return TrainingRunDetailOut.model_validate(detail)


@router.get(
    "/datasets/{dataset_id}/training-runs",
    response_model=list[TrainingRunSummaryOut],
)
async def list_training_runs(
    dataset_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        items = await list_runs(db, dataset_id)
    except Exception as exc:
        _raise_http(exc)
    return [TrainingRunSummaryOut.model_validate(it) for it in items]


@router.get("/training-runs/samples/{sample_id}/file")
async def serve_training_sample_file(
    sample_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        resolved = await get_sample_file_path(db, sample_id)
    except HTTPException:
        raise
    except Exception as exc:
        _raise_http(exc)
    return FileResponse(str(resolved), headers={"Cache-Control": "no-cache"})


@router.get(
    "/training-runs/{run_id}",
    response_model=TrainingRunDetailOut,
)
async def get_training_run(
    run_id: str,
    include_raw_config: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
):
    try:
        detail = await get_run_detail(db, run_id, include_raw_config=include_raw_config)
    except Exception as exc:
        _raise_http(exc)
    return TrainingRunDetailOut.model_validate(detail)


@router.patch(
    "/training-runs/{run_id}",
    response_model=TrainingRunDetailOut,
)
async def patch_training_run(
    run_id: str,
    body: TrainingRunUpdate,
    db: AsyncSession = Depends(get_db),
):
    updates = body.model_dump(exclude_unset=True)
    try:
        detail = await update_run(db, run_id, updates)
    except Exception as exc:
        _raise_http(exc)
    return TrainingRunDetailOut.model_validate(detail)


@router.patch(
    "/training-runs/{run_id}/checkpoints/{checkpoint_id}",
    response_model=TrainingCheckpointOut,
)
async def patch_training_checkpoint(
    run_id: str,
    checkpoint_id: str,
    body: TrainingCheckpointUpdate,
    db: AsyncSession = Depends(get_db),
):
    updates = body.model_dump(exclude_unset=True)
    try:
        ckpt = await update_checkpoint(db, run_id, checkpoint_id, updates)
    except Exception as exc:
        _raise_http(exc)
    return TrainingCheckpointOut.model_validate(ckpt)


@router.post(
    "/training-runs/{run_id}/sync",
    response_model=TrainingSyncOut,
)
async def sync_training_run(
    run_id: str,
    body: TrainingSyncRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    req = body or TrainingSyncRequest()
    loss_csv_path = _optional_abs_path(req.loss_csv_path)
    try:
        detail, diff = await sync_run(
            db,
            run_id,
            selected_steps=req.selected_steps,
            loss_csv_path=loss_csv_path,
            loss_csv_text=req.loss_csv_text,
        )
    except Exception as exc:
        _raise_http(exc)
    return TrainingSyncOut(
        run=TrainingRunDetailOut.model_validate(detail),
        diff=TrainingSyncDiffOut.model_validate(dataclasses.asdict(diff)),
    )


@router.post(
    "/training-runs/{run_id}/memorization-check",
    response_model=MemorizationCheckStartOut,
)
async def start_memorization_check(
    run_id: str,
    body: MemorizationCheckRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    req = body or MemorizationCheckRequest()
    try:
        job = await enqueue_memorization_check(
            db,
            run_id,
            threshold=req.threshold,
            force_reembed=req.force_reembed,
            score_aesthetic_v2_5=req.score_aesthetic_v2_5,
            label=req.label,
        )
    except Exception as exc:
        _raise_http(exc)
    return MemorizationCheckStartOut(job_id=job.id)


@router.delete("/training-runs/{run_id}", status_code=204)
async def delete_training_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        await delete_run(db, run_id)
    except Exception as exc:
        _raise_http(exc)
