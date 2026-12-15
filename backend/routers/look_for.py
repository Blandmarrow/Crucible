"""Look-for runs (M12 batch G): the gallery dialog's routes. The work lives in
services/look_for_service.py; docs/dev/analyst/look-for.md is the record."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.schemas.look_for import (
    LookForLabelOut,
    LookForLabelRequest,
    LookForPreviewOut,
    LookForRequest,
    LookForRunOut,
    LookForScope,
    LookForStartOut,
)
from backend.services import look_for_service

router = APIRouter(prefix="/look-for", tags=["look-for"])


@router.post("/preview", response_model=LookForPreviewOut)
async def look_for_preview(body: LookForScope, db: AsyncSession = Depends(get_db)):
    """How many images a scope holds, and how many of them CLIP can order."""
    return await look_for_service.preview(db, body)


@router.post("/runs", response_model=LookForStartOut)
async def start_look_for(body: LookForRequest, db: AsyncSession = Depends(get_db)):
    """Make a run and queue its trial, or every image with `trial_size` 0."""
    return await look_for_service.start_run(db, body)


@router.get("/runs", response_model=list[LookForRunOut])
async def list_look_for_runs(dataset_id: str, db: AsyncSession = Depends(get_db)):
    """The dataset's newest runs, newest first."""
    return await look_for_service.list_runs(db, dataset_id)


@router.get("/runs/{run_id}", response_model=LookForRunOut)
async def get_look_for_run(run_id: str, db: AsyncSession = Depends(get_db)):
    return await look_for_service.run_out(db, await look_for_service.get_run(db, run_id))


@router.post("/runs/{run_id}/rest", response_model=LookForStartOut)
async def run_the_rest(run_id: str, db: AsyncSession = Depends(get_db)):
    """Ask every image of the run that has no answer yet, or a failed one."""
    run = await look_for_service.get_run(db, run_id)
    return await look_for_service.queue_answers(db, run, limit=None)


@router.delete("/runs/{run_id}", status_code=204)
async def delete_look_for_run(run_id: str, db: AsyncSession = Depends(get_db)):
    await look_for_service.delete_run(db, run_id)


@router.post("/runs/{run_id}/label", response_model=LookForLabelOut)
async def label_look_for_matches(run_id: str, body: LookForLabelRequest, db: AsyncSession = Depends(get_db)):
    """Put a label on the run's yeses, creating the label when none has the name."""
    return await look_for_service.label_matches(db, run_id, body.name)
