"""Request and response schemas for dataset note attachments & shared library."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas import UtcDatetime

AttachmentScope = Literal["dataset", "library"]
PasteAttachmentFormat = Literal["md", "txt", "yaml", "json", "csv", "toml"]


class NoteAttachmentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    format: PasteAttachmentFormat = "md"
    summary: str = Field("", max_length=300)


class NoteAttachmentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=300)
    content: str | None = Field(default=None, min_length=1)


class NoteAttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str | None
    scope: AttachmentScope
    slug: str
    effective_slug: str
    title: str
    filename: str | None
    format: str
    summary: str
    char_count: int
    linked_dataset_count: int = 0
    linked: bool = False
    created_at: UtcDatetime
    updated_at: UtcDatetime


class NoteAttachmentDetailOut(NoteAttachmentOut):
    content: str


class NoteAttachmentListOut(BaseModel):
    items: list[NoteAttachmentOut]
