"""LoRA training run, checkpoint, and sample models (M14 Phase 5a).

- **`TrainingRun`** (`training_runs`): one imported or notes-only external training run
  scoped to a dataset, optionally linked to a parent run (`v1 -> v2` lineage), a
  `DatasetVersion`, and a `DatasetExport`. Deleting the dataset cascades all runs;
  deleting a parent run, snapshot, or export nulls the corresponding FK so history
  survives.
- **`TrainingCheckpoint`** (`training_checkpoints`): one step-keyed checkpoint (or
  sampled step, including step 0 baselines) belonging to a `TrainingRun`, unique on
  `(run_id, step)`.
- **`TrainingSample`** (`training_samples`): one copied preview image under
  `{dataset}/.training_runs/{run_id}/samples/`, storing a relative POSIX `rel_path`,
  deferred `clip_embedding` blob (768 float16 bytes, identical to `Image.clip_embedding`),
  and CLIP nearest-neighbor memorization check fields (`nn_image_id` intentionally has
  no FK, matching `chat_refs`, `look_for_results`, and `attribute_tag_results`).
"""
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, utcnow

TRAINING_TRAINERS = ("aitoolkit", "generic")
TRAINING_RUN_STATUSES = ("running", "completed", "stopped", "failed", "notes_only")
TRAINING_CHECKPOINT_VERDICTS = ("sweet_spot", "underfit", "overcooked", "artifacted")
MEMORIZATION_CORPUS_SOURCES = ("export", "version", "live")


class TrainingRun(Base):
    """One external LoRA training run attached to a dataset."""

    __tablename__ = "training_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_run_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("training_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version_dirty: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    export_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("dataset_exports.id", ondelete="SET NULL"), nullable=True, index=True
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    trainer: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="completed", server_default="completed"
    )
    base_model: Mapped[str | None] = mapped_column(String(512), nullable=True)
    base_model_arch: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Host path for Sync / Refresh & UI display only — never sent to an LLM.
    source_dir: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Saved importer options for Sync / Refresh — never sent to an LLM.
    import_config_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    # Normalized hyperparams & sample prompts (zero host paths).
    parsed_hyperparams_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    # Frozen dataset stats at import time, partitioned into `numbers`, `tags`, `identity`.
    dataset_summary_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    # Downsampled loss curve points and summary statistics.
    loss_curve_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    loss_summary_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    # Original config text (capped at 512 KB), deferred so list queries skip it; UI-only.
    raw_config_text: Mapped[str | None] = mapped_column(Text, nullable=True, deferred=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")

    # CLIP nearest-neighbor memorization check summary (M14-02).
    memorization_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    memorization_corpus_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    memorization_corpus_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    memorization_corpus_embedded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    memorization_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    memorization_flagged_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )

    __table_args__ = (
        Index("ix_training_runs_dataset_created", "dataset_id", "created_at"),
    )


class TrainingCheckpoint(Base):
    """One step-level checkpoint (or sampled step) within a `TrainingRun`."""

    __tablename__ = "training_checkpoints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("training_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    epoch: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Checkpoint basename only (e.g. `2000s_anime_000000200.safetensors`), never a host path.
    filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    loss_mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    lr: Mapped[float | None] = mapped_column(Float, nullable=True)
    metrics_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    verdict: Mapped[str | None] = mapped_column(String(24), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("run_id", "step", name="uq_training_checkpoint_run_step"),
    )


class TrainingSample(Base):
    """One copied preview sample image for a `TrainingCheckpoint`."""

    __tablename__ = "training_samples"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("training_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    checkpoint_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("training_checkpoints.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Relative POSIX path under `{dataset.folder_path}`, e.g.
    # `.training_runs/{run_id}/samples/step_000000200_000.jpg` — never an absolute path.
    rel_path: Mapped[str] = mapped_column(String(512), nullable=False)
    source_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    source_mtime_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Deferred 768-d float16 CLIP ViT-L/14 embedding blob (1536 bytes), identical to Image.
    clip_embedding: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True, deferred=True
    )
    # Intentionally no FK to `images.id` (matches `chat_refs`, `look_for_results`,
    # `attribute_tag_results`) so deleting/restoring images never breaks run history.
    nn_image_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    nn_cosine: Mapped[float | None] = mapped_column(Float, nullable=True)
    nn_flagged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        Index("ix_training_samples_run_step_idx", "run_id", "step", "prompt_index"),
        Index("ix_training_samples_run_flagged", "run_id", "nn_flagged"),
    )
