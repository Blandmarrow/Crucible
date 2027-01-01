"""REST API for dataset note attachments and the shared document library."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.models import Dataset
from backend.schemas.note_attachments import (
    NoteAttachmentCreate,
    NoteAttachmentDetailOut,
    NoteAttachmentListOut,
    NoteAttachmentOut,
    NoteAttachmentUpdate,
)
from backend.services import note_attachments_service as svc

router = APIRouter(tags=["note-attachments"])


async def _require_dataset(db: AsyncSession, dataset_id: str) -> None:
    if await db.get(Dataset, dataset_id) is None:
        raise HTTPException(404, "Dataset not found")


# --- Dataset-scoped attachment routes ----------------------------------------


@router.get("/datasets/{dataset_id}/attachments", response_model=NoteAttachmentListOut)
async def list_dataset_attachments(dataset_id: str, db: AsyncSession = Depends(get_db)):
    await _require_dataset(db, dataset_id)
    items = await svc.list_dataset_attachments(db, dataset_id)
    return NoteAttachmentListOut(items=[NoteAttachmentOut.model_validate(i) for i in items])


@router.post(
    "/datasets/{dataset_id}/attachments",
    response_model=NoteAttachmentDetailOut,
    status_code=201,
)
async def create_dataset_attachment(
    dataset_id: str,
    body: NoteAttachmentCreate,
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.create_pasted_attachment(
        db,
        dataset_id=dataset_id,
        title=body.title,
        content=body.content,
        format=body.format,
        summary=body.summary,
    )
    return NoteAttachmentDetailOut.model_validate(detail)


@router.post(
    "/datasets/{dataset_id}/attachments/upload",
    response_model=NoteAttachmentDetailOut,
    status_code=201,
)
async def upload_dataset_attachment(
    dataset_id: str,
    file: UploadFile = File(...),
    title: str | None = Form(default=None, max_length=200),
    summary: str = Form(default="", max_length=300),
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.create_uploaded_attachment(
        db,
        dataset_id=dataset_id,
        upload=file,
        title=title,
        summary=summary,
    )
    return NoteAttachmentDetailOut.model_validate(detail)


@router.post(
    "/datasets/{dataset_id}/attachments/library/{attachment_id}",
    response_model=NoteAttachmentOut,
)
async def link_library_attachment(
    dataset_id: str,
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
):
    item = await svc.link_library_attachment(db, dataset_id, attachment_id)
    return NoteAttachmentOut.model_validate(item)


@router.delete(
    "/datasets/{dataset_id}/attachments/library/{attachment_id}",
    status_code=204,
)
async def unlink_library_attachment(
    dataset_id: str,
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
):
    await svc.unlink_library_attachment(db, dataset_id, attachment_id)


@router.get(
    "/datasets/{dataset_id}/attachments/{attachment_id}",
    response_model=NoteAttachmentDetailOut,
)
async def get_dataset_attachment(
    dataset_id: str,
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.get_attachment_detail(db, attachment_id, dataset_id=dataset_id)
    return NoteAttachmentDetailOut.model_validate(detail)


@router.patch(
    "/datasets/{dataset_id}/attachments/{attachment_id}",
    response_model=NoteAttachmentDetailOut,
)
async def update_dataset_attachment(
    dataset_id: str,
    attachment_id: str,
    body: NoteAttachmentUpdate,
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.update_attachment(
        db,
        attachment_id,
        dataset_id=dataset_id,
        title=body.title,
        summary=body.summary,
        content=body.content,
    )
    return NoteAttachmentDetailOut.model_validate(detail)


@router.delete("/datasets/{dataset_id}/attachments/{attachment_id}", status_code=204)
async def delete_dataset_attachment(
    dataset_id: str,
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_attachment(db, attachment_id, dataset_id=dataset_id)


# --- Shared library routes ---------------------------------------------------


@router.get("/note-attachments/library", response_model=NoteAttachmentListOut)
async def list_library_attachments(
    dataset_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    items = await svc.list_library_attachments(db, dataset_id=dataset_id)
    return NoteAttachmentListOut(items=[NoteAttachmentOut.model_validate(i) for i in items])


@router.post(
    "/note-attachments/library",
    response_model=NoteAttachmentDetailOut,
    status_code=201,
)
async def create_library_attachment(
    body: NoteAttachmentCreate,
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.create_pasted_attachment(
        db,
        dataset_id=None,
        title=body.title,
        content=body.content,
        format=body.format,
        summary=body.summary,
    )
    return NoteAttachmentDetailOut.model_validate(detail)


@router.post(
    "/note-attachments/library/upload",
    response_model=NoteAttachmentDetailOut,
    status_code=201,
)
async def upload_library_attachment(
    file: UploadFile = File(...),
    title: str | None = Form(default=None, max_length=200),
    summary: str = Form(default="", max_length=300),
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.create_uploaded_attachment(
        db,
        dataset_id=None,
        upload=file,
        title=title,
        summary=summary,
    )
    return NoteAttachmentDetailOut.model_validate(detail)


@router.get(
    "/note-attachments/library/{attachment_id}",
    response_model=NoteAttachmentDetailOut,
)
async def get_library_attachment(
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.get_attachment_detail(db, attachment_id, dataset_id=None)
    return NoteAttachmentDetailOut.model_validate(detail)


@router.patch(
    "/note-attachments/library/{attachment_id}",
    response_model=NoteAttachmentDetailOut,
)
async def update_library_attachment(
    attachment_id: str,
    body: NoteAttachmentUpdate,
    db: AsyncSession = Depends(get_db),
):
    detail = await svc.update_attachment(
        db,
        attachment_id,
        dataset_id=None,
        title=body.title,
        summary=body.summary,
        content=body.content,
    )
    return NoteAttachmentDetailOut.model_validate(detail)


@router.delete("/note-attachments/library/{attachment_id}", status_code=204)
async def delete_library_attachment(
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_attachment(db, attachment_id, dataset_id=None)
