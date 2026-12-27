"""Pydantic schemas for first-class dataset attributes (M13 Phase 3)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.schemas import UtcDatetime


class AttributeValueDef(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    label: str = Field(default="", max_length=128)
    desc: str = Field(default="", max_length=500)


class AttributeAxisCreate(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=128)
    kind: Literal["single", "multi"]
    allowed_values: list[AttributeValueDef] = Field(..., min_length=1, max_length=64)
    rubric: str = Field(default="", max_length=4000)
    sort_order: int | None = None


class AttributeAxisUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    allowed_values: list[AttributeValueDef] | None = Field(default=None, min_length=1, max_length=64)
    rubric: str | None = Field(default=None, max_length=4000)
    sort_order: int | None = None
    prune_removed: bool = False


class AttributeAxisOut(BaseModel):
    id: str
    dataset_id: str
    key: str
    display_name: str
    kind: Literal["single", "multi"]
    allowed_values: list[AttributeValueDef]
    rubric: str = ""
    rubric_hash: str
    sort_order: int
    created_at: UtcDatetime
    updated_at: UtcDatetime
    value_counts: dict[str, int] = {}
    tagged_count: int = 0
    untagged_count: int = 0
    stale_count: int = 0


class AttributeAxesListOut(BaseModel):
    dataset_id: str
    total_images: int
    axes: list[AttributeAxisOut]


class AttributeAxisUpdateOut(AttributeAxisOut):
    pruned_assignments: int = 0


class AttributeCrosstabOut(BaseModel):
    axis_a: str
    axis_b: str
    row_keys: list[str]
    col_keys: list[str]
    matrix: dict[str, dict[str, int]]
    total_images: int


class AttributeSummaryOut(BaseModel):
    dataset_id: str
    total_images: int
    axes: list[AttributeAxisOut]
    crosstab: AttributeCrosstabOut | None = None


class AttributeAssignRequest(BaseModel):
    image_ids: list[str] = Field(..., min_length=1)
    axis_id: str = Field(..., min_length=1, max_length=64)
    set_values: list[str] | None = None
    add: list[str] | None = None
    remove: list[str] | None = None
    clear: bool = False


class AttributeAssignOut(BaseModel):
    updated: int


# ── Batch attribute tagger & calibration schemas (M13 Phase 3 PR 2) ────────────


BatchModeLiteral = Literal["auto", "1x1", "multi_part", "sheet_2x2", "sheet_3x3"]
TagRunModeLiteral = Literal["calibration", "full"]


class TagOptionModelOut(BaseModel):
    model: str
    ok: bool
    checked_at: str
    detail: str
    image_tokens: int | None = None
    image_tokens_512: int | None = None
    max_image_px: int | None = None
    vision_regime: str | None = None
    recommended_batch_mode: str | None = None


class TagOptionProviderOut(BaseModel):
    id: str
    name: str
    host: str
    default_model: str
    is_remote: bool
    is_billed: bool
    max_image_px: int
    max_concurrent: int
    warning: str | None = None
    models: list[TagOptionModelOut] = []


class TagOptionsOut(BaseModel):
    providers: list[TagOptionProviderOut]
    images_off: int = 0


class AttributeTagEstimateRequest(BaseModel):
    provider_id: str = Field(..., min_length=1, max_length=64)
    model: str = Field(..., min_length=1, max_length=255)
    axis_ids: list[str] | None = None
    mode: TagRunModeLiteral = "calibration"
    batch_mode: BatchModeLiteral = "auto"
    calibration_size: int = Field(default=30, ge=1, le=200)
    overwrite_manual: bool = False
    overwrite_fresh: bool = False
    include_uncertain: bool = False
    max_tokens_budget: int | None = Field(default=None, ge=1, le=2**31 - 1)
    image_ids: list[str] | None = None
    scope_spec: dict[str, Any] | None = None


class AttributeTagEstimateOut(BaseModel):
    dataset_id: str
    provider_id: str
    model: str
    mode: TagRunModeLiteral
    requested_batch_mode: str
    resolved_batch_mode: str
    vision_regime: str | None = None
    recommended_batch_mode: str | None = None
    total_in_scope: int
    images_to_tag: int
    images_already_fresh: int
    per_axis_needed: dict[str, int]
    estimated_batches: int
    estimated_tokens_in: int
    estimated_tokens_out: int
    estimated_total_tokens: int
    billed: bool
    daily_used: int
    daily_budget: int
    daily_remaining: int | None = None
    exceeds_daily_budget: bool
    max_tokens_budget: int | None = None
    exceeds_run_budget: bool


class AttributeTagStartRequest(AttributeTagEstimateRequest):
    label: str | None = Field(default=None, max_length=200)


class AttributeTagStartOut(BaseModel):
    run_id: str | None = None
    job_id: str | None = None
    total: int = 0
    message: str | None = None


class AttributeTagResumeRequest(BaseModel):
    max_tokens_budget: int | None = Field(default=None, ge=1, le=2**31 - 1)
    batch_mode: BatchModeLiteral | None = None
    include_uncertain: bool | None = None
    label: str | None = Field(default=None, max_length=200)


class AttributeTagRunOut(BaseModel):
    id: str
    dataset_id: str
    status: str
    mode: str
    provider_id: str | None = None
    model: str
    batch_mode: str
    axes_snapshot: list[dict[str, Any]]
    overwrite_manual: bool
    overwrite_fresh: bool
    include_uncertain: bool = False
    calibration_size: int
    max_tokens_budget: int | None = None
    last_job_id: str | None = None
    running: bool = False
    total_images: int
    tagged_images: int
    failed_images: int
    skipped_images: int
    fallback_cells: int
    reviewed_count: int = 0
    tokens_in: int
    tokens_out: int
    tokens_cached: int
    error: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class CalibrationItemOut(BaseModel):
    image_id: str
    filename: str
    status: str
    predicted: dict[str, Any] | None = None
    human_corrected: dict[str, Any] | None = None
    uncertain: bool = False
    used_fallback: bool = False
    error: str | None = None
    updated_at: UtcDatetime


class AxisDisagreementOut(BaseModel):
    kind: Literal["single", "multi"]
    reviewed: int
    agreed: int
    agreement_rate: float | None = None
    allowed_keys: list[str]
    confusion: dict[str, dict[str, int]] = {}
    per_value: dict[str, dict[str, int]] = {}


class DisagreementMatrixOut(BaseModel):
    total_results: int
    reviewed_count: int
    overall_agreement_rate: float | None = None
    per_axis: dict[str, AxisDisagreementOut] = {}


class CalibrationReviewOut(BaseModel):
    run_id: str
    dataset_id: str
    status: str
    axes_snapshot: list[dict[str, Any]]
    items: list[CalibrationItemOut]
    disagreement: DisagreementMatrixOut


class CalibrationCorrectRequest(BaseModel):
    image_id: str = Field(..., min_length=1, max_length=64)
    corrections: dict[str, Any]
    apply_to_image: bool = True
