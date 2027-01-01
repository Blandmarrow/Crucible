"""Dataset note attachments and shared library documents.

Two tables back attached reference documents for the analyst and Notes UI:

- `note_attachments`: holds both dataset-private documents (`dataset_id` set,
  cascading on dataset delete) and shared library documents (`dataset_id` NULL,
  surviving any dataset delete). `content` is `deferred` so metadata listings
  never haul multi-hundred-KB bodies out of SQLite; readers of `content` must
  pass `undefer(NoteAttachment.content)` on async sessions.
- `dataset_library_attachments`: many-to-many join linking shared library
  documents to datasets. Both foreign keys cascade on delete so deleting a
  dataset drops its links while leaving the library document intact, and
  deleting a library document removes all of its links.

Attachments are not dataset image content: they are never mirrored in version
snapshots, and `duplicate_dataset` does not copy attachments or links.
"""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, deferred, mapped_column

from backend.database import Base, utcnow


class NoteAttachment(Base):
    __tablename__ = "note_attachments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    content: Mapped[str] = deferred(mapped_column(Text, nullable=False))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )


class DatasetLibraryAttachment(Base):
    __tablename__ = "dataset_library_attachments"

    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    attachment_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("note_attachments.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    linked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
