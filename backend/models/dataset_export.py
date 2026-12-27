"""Durable dataset export provenance records (M13 Phase 3b).

`BackgroundJob` rows are pruned after 30 days by `workers/job_queue.py::sweep_old_jobs`,
which previously lost the exported `image_ids` list and `DatasetVersion` lineage.
`DatasetExport` persists every completed export (`exported > 0`) alongside a minimal
`.crucible-export.json` sidecar (IDs + counts only, zero host paths) so M14 LoRA
training-run importers can auto-link the exact Dataset, Export, and Snapshot.
"""
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

EXPORT_KINDS = ("kohya", "aitoolkit", "plain")


class DatasetExport(Base):
    """One completed dataset export record surviving 30-day job pruning."""

    __tablename__ = "dataset_exports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False
    )
    version_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # None = no head snapshot; False = live dataset matches version_id;
    # True = dataset changed since version_id was taken.
    version_dirty: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    image_set_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("chat_image_sets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    image_set_part: Mapped[str | None] = mapped_column(String(16), nullable=True)
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    export_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # Folder containing `.crucible-export.json` (concept folder for Kohya/AI-Toolkit;
    # export root for Plain), matching `result["output_dir"]`.
    # Stored in DB only — never written to `.crucible-export.json`.
    output_dir: Mapped[str] = mapped_column(String(1024), nullable=False)
    image_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Ordered list of exported Image.id strings (no FK so deletes/restores keep lineage intact).
    image_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # Normalized export options & filter snapshot (no host paths, no duplicated image_ids).
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("ix_dataset_exports_dataset_created", "dataset_id", "created_at"),
    )
