"""Read-only REST API for Crucible's built-in user documentation (`docs/*.md`)."""
from fastapi import APIRouter, HTTPException, Query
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


class DocSearchHitOut(BaseModel):
    slug: str
    title: str
    anchor: str | None
    heading: str
    excerpt: str
    score: float


class DocSearchOut(BaseModel):
    query: str
    hits: list[DocSearchHitOut]


@router.get("", response_model=DocListOut)
async def list_user_docs():
    return {"docs": user_docs_service.list_docs()}


# Keep `/search` registered before `/{slug:path}` (the slug `search` is reserved).
@router.get("/search", response_model=DocSearchOut)
async def search_user_docs(
    q: str = Query("", max_length=200),
    limit: int = Query(15, ge=1, le=25),
):
    hits = user_docs_service.search_docs(q, limit=limit) if q.strip() else []
    return {
        "query": q,
        "hits": [
            {
                "slug": h.doc_slug,
                "title": h.doc_title,
                "anchor": h.anchor,
                "heading": h.heading,
                "excerpt": h.excerpt,
                "score": h.score,
            }
            for h in hits
        ],
    }


@router.get("/{slug:path}", response_model=DocDetailOut)
async def get_user_doc(slug: str):
    doc = user_docs_service.get_doc(slug)
    if doc is None:
        raise HTTPException(status_code=404, detail="Documentation page not found")
    return doc
