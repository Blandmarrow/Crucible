"""Content groups (M12 batch H, Decision 22): automatic and user-chosen custom groups,
serving both the Gallery filter and Health overview. The work lives in
services/content_groups_service.py; docs/dev/analyst/content-groups-ui.md is the record."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.schemas.content_groups import (
    ContentCandidatesOut,
    ContentCustomConfigIn,
    ContentCustomConfigOut,
    ContentCustomRunRequest,
    ContentGroupRefOut,
    ContentGroupsRequest,
    ContentSummaryOut,
)
from backend.services import content_groups_service

router = APIRouter(prefix="/content-groups", tags=["content-groups"])


@router.get("/", response_model=ContentSummaryOut)
async def content_summary(
    dataset_id: str,
    include_examples: bool = Query(True),
    db: AsyncSession = Depends(get_db),
):
    """The coverage, the dataset's grouping if it has one, what changed since, and its groups."""
    return await content_groups_service.summary(db, dataset_id, include_examples=include_examples)


@router.post("/", response_model=ContentSummaryOut)
async def group_content(body: ContentGroupsRequest, db: AsyncSession = Depends(get_db)):
    """Auto-group the dataset's images in the request, replacing its grouping (a few seconds)."""
    return await content_groups_service.regroup(db, body.dataset_id)


@router.delete("/", response_model=ContentSummaryOut)
async def clear_content_groups(
    dataset_id: str,
    clear_saved: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    """Delete the dataset's active content grouping (and optionally its saved custom config)."""
    return await content_groups_service.clear_grouping(db, dataset_id, clear_saved=clear_saved)


@router.get("/custom", response_model=ContentCustomConfigOut)
async def get_custom_config(dataset_id: str, db: AsyncSession = Depends(get_db)):
    """The dataset's saved custom content group definitions and example image availability."""
    return await content_groups_service.get_custom_config(db, dataset_id)


@router.put("/custom", response_model=ContentCustomConfigOut)
async def save_custom_config(body: ContentCustomConfigIn, db: AsyncSession = Depends(get_db)):
    """Save the dataset's custom content group definitions without running grouping."""
    return await content_groups_service.save_custom_config(db, body)


@router.post("/custom", response_model=ContentSummaryOut)
async def group_content_custom(body: ContentCustomRunRequest, db: AsyncSession = Depends(get_db)):
    """Group the dataset's images into user-chosen custom groups (+ optional Other)."""
    return await content_groups_service.regroup_custom(db, body)


@router.get("/candidates", response_model=ContentCandidatesOut)
async def content_candidates(
    dataset_id: str,
    search: str | None = None,
    subfolder: str | None = None,
    vectors_only: bool = True,
    offset: int = Query(0, ge=0),
    limit: int = Query(48, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """Paginated dataset images for the custom-groups example image picker."""
    return await content_groups_service.list_candidates(
        db,
        dataset_id,
        search=search,
        subfolder=subfolder,
        vectors_only=vectors_only,
        offset=offset,
        limit=limit,
    )


@router.get("/groups/{group_id}", response_model=ContentGroupRefOut)
async def content_group(group_id: str, db: AsyncSession = Depends(get_db)):
    """One group, or a 404 once a regroup has replaced it."""
    return await content_groups_service.get_group(db, group_id)
