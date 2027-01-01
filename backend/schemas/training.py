"""Pydantic v2 request and response schemas for M14 Phase 5a training runs.

Every datetime field uses `UtcDatetime` from `backend.schemas` so naive UTC
database timestamps always serialize with an explicit `+00:00` offset.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.schemas import UtcDatetime
from backend.services.training.types import DEFAULT_MEMORIZATION_THRESHOLD

TrainerLiteral = Literal["aitoolkit", "generic"]
RunStatusLiteral = Literal["running", "completed", "stopped", "failed", "notes_only"]
CheckpointVerdict = Literal["sweet_spot", "underfit", "overcooked", "artifacted"]


class TrainingImportPreviewRequest(BaseModel):
    """Request body for previewing an external training run folder."""

    trainer: TrainerLiteral
    source_dir: str = Field(min_length=1, max_length=1024)
    step_regex: str | None = Field(default=None, max_length=500)
    sample_subdir: str | None = Field(default=None, max_length=512)
    config_path: str | None = Field(default=None, max_length=1024)
    loss_csv_path: str | None = Field(default=None, max_length=1024)
    loss_csv_text: str | None = None
    manual_hyperparams: dict[str, Any] | None = None


class SidecarLinkOut(BaseModel):
    """Verified `.crucible-export.json` sidecar receipt (M14-01)."""

    export_id: str | None = None
    dataset_id: str | None = None
    dataset_name: str | None = None
    version_id: str | None = None
    version_name: str | None = None
    version_dirty: bool | None = None
    image_set_id: str | None = None
    image_set_part: str | None = None
    export_kind: str | None = None
    image_count: int | None = None
    stale: bool = False
    matched_export: bool = False
    matched_dataset: bool = False
    sidecar_path: str | None = None


class PreviewSampleOut(BaseModel):
    """Metadata for one sample image discovered during import preview."""

    step: int
    prompt_index: int
    prompt_text: str
    seed: int | None = None
    source_filename: str
    timestamp_ms: int | None = None


class PreviewCheckpointOut(BaseModel):
    """One checkpoint step discovered during import preview."""

    step: int
    epoch: float | None = None
    filename: str | None = None
    loss_mean: float | None = None
    lr: float | None = None
    metrics_json: dict[str, float] | None = None
    sample_count: int
    samples: list[PreviewSampleOut] = Field(default_factory=list)


class TrainingImportPreviewOut(BaseModel):
    """Read-only preview result for an external training run folder."""

    trainer: str
    name: str
    status: str
    base_model: str | None = None
    base_model_arch: str | None = None
    parsed_hyperparams: dict[str, Any] = Field(default_factory=dict)
    has_raw_config: bool = False
    checkpoints: list[PreviewCheckpointOut] = Field(default_factory=list)
    total_checkpoints: int = 0
    total_samples: int = 0
    loss_curve: list[dict[str, Any]] | None = None
    loss_summary: dict[str, Any] | None = None
    sidecar_link: SidecarLinkOut | None = None
    unmatched_sample_filenames: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class TrainingImportRequest(BaseModel):
    """Request body for importing an external training run (or creating a notes-only run)."""

    trainer: TrainerLiteral = "generic"
    source_dir: str | None = Field(default=None, max_length=1024)
    step_regex: str | None = Field(default=None, max_length=500)
    sample_subdir: str | None = Field(default=None, max_length=512)
    config_path: str | None = Field(default=None, max_length=1024)
    loss_csv_path: str | None = Field(default=None, max_length=1024)
    loss_csv_text: str | None = None
    manual_hyperparams: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=255)
    status: RunStatusLiteral | None = None
    base_model: str | None = Field(default=None, max_length=512)
    base_model_arch: str | None = Field(default=None, max_length=64)
    parent_run_id: str | None = Field(default=None, max_length=36)
    version_id: str | None = Field(default=None, max_length=36)
    version_dirty: bool | None = None
    export_id: str | None = Field(default=None, max_length=36)
    notes: str = ""
    selected_steps: list[int] | None = None
    excluded_steps: list[int] | None = None


class TrainingSyncRequest(BaseModel):
    """Request body for refreshing an imported run from its `source_dir`."""

    selected_steps: list[int] | None = None
    loss_csv_path: str | None = Field(default=None, max_length=1024)
    loss_csv_text: str | None = None


class TrainingRunUpdate(BaseModel):
    """Partial update payload for a stored training run."""

    name: str | None = Field(default=None, max_length=255)
    status: RunStatusLiteral | None = None
    notes: str | None = None
    parent_run_id: str | None = Field(default=None, max_length=36)
    version_id: str | None = Field(default=None, max_length=36)
    version_dirty: bool | None = None
    export_id: str | None = Field(default=None, max_length=36)
    base_model: str | None = Field(default=None, max_length=512)
    base_model_arch: str | None = Field(default=None, max_length=64)


class TrainingCheckpointUpdate(BaseModel):
    """Partial update payload for one training checkpoint's notes and/or verdict."""

    notes: str | None = None
    verdict: CheckpointVerdict | None = None

    @field_validator("notes", mode="before")
    @classmethod
    def _reject_null_notes(cls, v: Any) -> Any:
        if v is None:
            raise ValueError("notes must be a string, not null")
        return v


class MemorizationCheckRequest(BaseModel):
    """Request body for starting a CLIP nearest-neighbor memorization check."""

    threshold: float = Field(default=DEFAULT_MEMORIZATION_THRESHOLD, gt=0.0, le=1.0)
    force_reembed: bool = False
    score_aesthetic_v2_5: bool = False
    label: str | None = Field(default=None, max_length=200)


class MemorizationCheckStartOut(BaseModel):
    """Job handle returned when a memorization check is queued."""

    job_id: str


class TrainingSampleOut(BaseModel):
    """Serialized view of one copied `TrainingSample`."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    checkpoint_id: str
    step: int
    prompt_index: int
    prompt_text: str
    seed: int | None = None
    rel_path: str
    source_filename: str
    source_mtime_ns: int | None = None
    width: int | None = None
    height: int | None = None
    nn_image_id: str | None = None
    nn_cosine: float | None = None
    nn_flagged: bool = False
    created_at: UtcDatetime


class TrainingCheckpointOut(BaseModel):
    """Serialized view of one `TrainingCheckpoint` and its samples."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    step: int
    epoch: float | None = None
    filename: str | None = None
    loss_mean: float | None = None
    lr: float | None = None
    metrics_json: dict[str, Any] | None = None
    notes: str = ""
    verdict: CheckpointVerdict | None = None
    created_at: UtcDatetime
    samples: list[TrainingSampleOut] = Field(default_factory=list)


class TrainingRunSummaryOut(BaseModel):
    """Lightweight summary view of a `TrainingRun` (never loads `raw_config_text`)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    parent_run_id: str | None = None
    parent_run_name: str | None = None
    version_id: str | None = None
    version_name: str | None = None
    version_dirty: bool | None = None
    export_id: str | None = None
    name: str
    trainer: str
    status: str
    base_model: str | None = None
    base_model_arch: str | None = None
    source_dir: str | None = None
    parsed_hyperparams_json: dict[str, Any] = Field(default_factory=dict)
    dataset_summary_json: dict[str, Any] = Field(default_factory=dict)
    loss_curve_json: list[dict[str, Any]] | None = None
    loss_summary_json: dict[str, Any] | None = None
    notes: str = ""
    memorization_checked_at: UtcDatetime | None = None
    memorization_corpus_source: str | None = None
    memorization_corpus_count: int | None = None
    memorization_corpus_embedded: int | None = None
    memorization_threshold: float | None = None
    memorization_flagged_count: int = 0
    last_synced_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime
    checkpoint_count: int = 0
    sample_count: int = 0
    unchecked_sample_count: int = 0
    current_step: int | None = None
    best_checkpoint_step: int | None = None
    sweet_spot_steps: list[int] = Field(default_factory=list)


class TrainingRunDetailOut(TrainingRunSummaryOut):
    """Full `TrainingRun` detail including ordered checkpoints, samples, and optional raw config."""

    raw_config_text: str | None = None
    checkpoints: list[TrainingCheckpointOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class TrainingSyncDiffOut(BaseModel):
    """Delta counts produced by `POST /training-runs/{run_id}/sync`."""

    checkpoints_added: int
    checkpoints_updated: int
    samples_added: int
    samples_updated: int
    loss_steps_total: int | None = None
    loss_updated: bool = False
    new_samples_need_clip_check: bool
    warnings: list[str] = Field(default_factory=list)


class TrainingSyncOut(BaseModel):
    """Response payload for `POST /training-runs/{run_id}/sync`."""

    run: TrainingRunDetailOut
    diff: TrainingSyncDiffOut
