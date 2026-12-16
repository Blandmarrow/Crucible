"""Content groups (M12 batch H): the Health page's Content section and the gallery chip's
check. The work lives in services/content_groups_service.py; docs/dev/analyst/content-groups.md
is the record."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.schemas.content_groups import ContentGroupRefOut, ContentGroupsRequest, ContentSummaryOut
from backend.services import content_groups_service

router = APIRouter(prefix="/content-groups", tags=["content-groups"])


@router.get("/", response_model=ContentSummaryOut)
async def content_summary(dataset_id: str, db: AsyncSession = Depends(get_db)):
    """The coverage, the dataset's grouping if it has one, what changed since, and its groups."""
    return await content_groups_service.summary(db, dataset_id)


@router.post("/", response_model=ContentSummaryOut)
async def group_content(body: ContentGroupsRequest, db: AsyncSession = Depends(get_db)):
    """Group the dataset's images in the request, replacing its grouping (a few seconds)."""
    return await content_groups_service.regroup(db, body.dataset_id)


@router.get("/groups/{group_id}", response_model=ContentGroupRefOut)
async def content_group(group_id: str, db: AsyncSession = Depends(get_db)):
    """One group, or a 404 once a regroup has replaced it."""
    return await content_groups_service.get_group(db, group_id)
