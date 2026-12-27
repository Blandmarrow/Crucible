"""First-class dataset attributes and resumable multi-axis vision tag runs (M13 Phase 3).

- **`AttributeAxis`** defines a dataset-scoped typed enum axis (`single` or `multi` in v1)
  with normalized slug `key`, `allowed_values`, `rubric`, and a `rubric_hash` over
  `(kind, allowed_values, rubric)` so editing `display_name` or `sort_order` alone never
  invalidates model-written tags.
- **`ImageAttribute`** stores one row per `(image_id, axis_id, value_key)` with **no
  `dataset_id` column** and **no ORM relationship on `Image`** (matching `ImageLabel`'s
  `MissingGreenlet`-safe pattern). Staleness is pure SQL: either `pixel_tag` diverged from
  `Image.pixel_tag` (rotated inside `utils.record_in_place`) or `source == 'model'` and
  `rubric_hash != axis.rubric_hash`.
- **`AttributeTagRun` / `AttributeTagResult`** back the resumable batch vision tagger
  (Stage 3 / PR 2), keyed by `(tag_run_id, image_id)` with no FK on `image_id` so deleted
  images restored from a snapshot recover cleanly.
"""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

ATTRIBUTE_KINDS = ("single", "multi")
ATTRIBUTE_SOURCES = ("manual", "model")
TAG_RUN_STATUSES = (
    "calibrating",
    "calibration_ready",
    "running",
    "completed",
    "paused_budget",
    "paused_error",
    "cancelled",
    "failed",
)
TAG_RUN_MODES = ("calibration", "full")
TAG_RESULT_STATUSES = ("ok", "failed", "skipped")


class AttributeAxis(Base):
    """Dataset-scoped attribute axis definition (`single` or `multi` enum in v1)."""

    __tablename__ = "attribute_axes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Ordered list of `{"key": str, "label": str, "desc": str}` objects.
    allowed_values: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    rubric: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # SHA-256[:16] of canonical `(kind, allowed_values, rubric)` — drives model staleness.
    rubric_hash: Mapped[str] = mapped_column(String(16), nullable=False, default="", server_default="")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("dataset_id", "key", name="uq_attribute_axes_dataset_key"),
        Index("ix_attribute_axes_dataset_sort", "dataset_id", "sort_order"),
    )


class ImageAttribute(Base):
    """One assigned attribute value on an image.

    No `dataset_id` column and no ORM relationship on `Image` (`ImageLabel` pattern).
    Unlike global `labels`, `axis_id` points at a dataset-scoped `AttributeAxis`, so
    cross-dataset moves and copies merge axes by `key` and remap `axis_id` via
    `attribute_service` (PM-029).
    """

    __tablename__ = "image_attributes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    image_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("images.id", ondelete="CASCADE"), nullable=False, index=True
    )
    axis_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("attribute_axes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    value_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual", server_default="manual")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rubric_hash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    pixel_tag: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Optional back-link to the batch tag run that wrote this row; no FK so deleting a
    # run never deletes curated attributes.
    tag_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("image_id", "axis_id", "value_key", name="uq_image_attr_value"),
        Index("ix_image_attributes_axis_val_img", "axis_id", "value_key", "image_id"),
        Index("ix_image_attributes_image_axis", "image_id", "axis_id"),
    )


class AttributeTagRun(Base):
    """One resumable multi-axis vision tagging run (calibration and/or full dataset)."""

    __tablename__ = "attribute_tag_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="running", server_default="running")
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="full", server_default="full")
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("openai_providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    batch_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="auto", server_default="auto")
    # Frozen axis definitions captured when the run was created.
    axes_snapshot: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    scope_spec: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    overwrite_manual: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    overwrite_fresh: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    calibration_size: Mapped[int] = mapped_column(Integer, nullable=False, default=30, server_default="30")
    max_tokens_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True
    )
    total_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tagged_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failed_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    skipped_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    fallback_cells: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_cached: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class AttributeTagResult(Base):
    """Per-image outcome for an `AttributeTagRun`, keyed by `(tag_run_id, image_id)`.

    No FK on `image_id` (matching `look_for_results` and `chat_image_set_members`) so
    snapshot restores do not break run history. Not mirrored on `VersionImageState`.
    """

    __tablename__ = "attribute_tag_results"

    tag_run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("attribute_tag_runs.id", ondelete="CASCADE"), primary_key=True
    )
    image_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok", server_default="ok")
    predicted: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    uncertain: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    human_corrected: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    used_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        Index("ix_attribute_tag_results_image", "image_id"),
        Index("ix_attribute_tag_results_run_status", "tag_run_id", "status"),
    )
