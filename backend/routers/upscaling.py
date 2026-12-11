import logging

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.database import get_db
from backend.ml.upscaler import scan_upscale_models
from backend.schemas.upscale import UpscaleModelInfo, UpscaleRunRequest
from backend.services.image_scope import resolve_scope_ids
from backend.services import upscale_job

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/upscaling", tags=["upscaling"])


@router.get("/models", response_model=list[UpscaleModelInfo])
async def list_upscale_models():
    return scan_upscale_models(settings.upscale_models_dir)


@router.post("/run")
async def run_upscale(body: UpscaleRunRequest, db: AsyncSession = Depends(get_db)):
    image_ids = await resolve_scope_ids(
        db, dataset_id=body.dataset_id, image_ids=body.image_ids,
        subfolder=body.subfolder, quality_flags=body.quality_flags,
    )
    # The job itself is the service's, shared with the analyst's `upscale` action.
    # Through the module, so a test's patch of the service reaches the route whenever
    # the route was first imported.
    job = await upscale_job.start_upscale_job(
        db, dataset_id=body.dataset_id, image_ids=image_ids, model_path=body.model_path,
        replace=body.replace, config=body.model_dump(), target_width=body.target_width,
        target_height=body.target_height, target_short_side=body.target_short_side, label=body.label,
    )
    return {"job_id": job.id, "total": len(image_ids)}
