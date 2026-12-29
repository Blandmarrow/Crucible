"""Read-only REST API for Crucible's built-in user documentation (`docs/*.md`)."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.services import user_docs_service

router = APIRouter(prefix="/docs", tags=["docs"])


class DocSectionOut(BaseModel):
    anchor: str
    heading: str
    level: int


class DocSummaryOut(BaseModel):
    slug: str
    title: str
    sections: list[DocSectionOut]


class DocListOut(BaseModel):
    docs: list[DocSummaryOut]


class DocDetailOut(BaseModel):
    slug: str
    title: str
    markdown: str
    sections: list[DocSectionOut]


@router.get("", response_model=DocListOut)
async def list_user_docs():
    return {"docs": user_docs_service.list_docs()}


@router.get("/{slug:path}", response_model=DocDetailOut)
async def get_user_doc(slug: str):
    doc = user_docs_service.get_doc(slug)
    if doc is None:
        raise HTTPException(status_code=404, detail="Documentation page not found")
    return doc
