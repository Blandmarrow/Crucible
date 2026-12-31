"""Pydantic schemas for first-class dataset attributes (M13 Phase 3)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.schemas import UtcDatetime
from backend.schemas.health import FilterSpec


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
    stale_image_count: int = 0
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
    stale_image_count: int = 0
    axes: list[AttributeAxisOut]
    crosstab: AttributeCrosstabOut | None = None


class AttributeVerifyRequest(BaseModel):
    image_ids: list[str] = Field(..., min_length=1)
    axis_id: str | None = Field(default=None, max_length=64)


class AttributeVerifyOut(BaseModel):
    verified_images: int
    verified_rows: int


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
    vision_status: Literal["passed", "unchecked", "failed", "capped"] = "unchecked"
    checked_at: str
    detail: str
    image_tokens: int | None = None
    image_tokens_512: int | None = None
    max_image_px: int | None = None
    vision_regime: str | None = None
    recommended_batch_mode: str | None = None
    capped_by_probe: bool = False
    failed_px: int | None = None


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
    image_px: int | None = Field(default=None, ge=128, le=2**31 - 1)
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
    image_px: int | None = None
    effective_image_px: int = 512
    single_px: int = 1024
    cell_px: int = 512
    sheet_px: int = 1024
    vision_regime: str | None = None
    recommended_batch_mode: str | None = None
    needs_vision_probe: bool = False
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
    clear_tokens_budget: bool = False
    batch_mode: BatchModeLiteral | None = None
    include_uncertain: bool | None = None
    image_px: int | None = Field(default=None, ge=128, le=2**31 - 1)
    label: str | None = Field(default=None, max_length=200)


class AttributeTagResumeEstimateRequest(BaseModel):
    max_tokens_budget: int | None = Field(default=None, ge=1, le=2**31 - 1)
    clear_tokens_budget: bool = False
    batch_mode: BatchModeLiteral | None = None
    image_px: int | None = Field(default=None, ge=128, le=2**31 - 1)


class AttributeTagResumeEstimateOut(AttributeTagEstimateOut):
    run_id: str
    tokens_used: int
    current_max_tokens_budget: int | None = None
    effective_max_tokens_budget: int | None = None
    cap_already_reached: bool
    provider_name: str
    provider_warning: str | None = None
    is_remote: bool
    promoting_to_full: bool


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
    image_px: int | None = None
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


# ── Multi-axis quota solver schemas (M13 Phase 3 PR 3) ─────────────────────────


class QuotaConstraintIn(BaseModel):
    axis: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., min_length=1, max_length=64)
    min_count: int | None = Field(default=None, ge=0, le=100_000)
    max_count: int | None = Field(default=None, ge=0, le=100_000)
    min_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    max_percent: float | None = Field(default=None, ge=0.0, le=100.0)


class QuotaRankTermIn(BaseModel):
    field: str = Field(..., min_length=1, max_length=64)
    direction: Literal["desc", "asc"] = "desc"


class QuotaSolveRequest(BaseModel):
    target_total: int = Field(..., ge=1, le=100_000)
    constraints: list[QuotaConstraintIn] = Field(default_factory=list, max_length=64)
    balance_axes: list[str] = Field(default_factory=list, max_length=20)
    scope_spec: FilterSpec | None = None
    exclude_rejects: bool = True
    dedupe_similarity: float | None = Field(default=0.96, ge=0.5, le=1.0)
    dedupe_across_videos: bool = False
    rank_by: list[QuotaRankTermIn] | None = Field(default=None, max_length=3)
    diversity_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    save_set: bool = True


class QuotaBackfillRequest(BaseModel):
    parent_set_id: str = Field(..., min_length=1, max_length=64)
    drop_image_ids: list[str] = Field(..., min_length=1, max_length=20_000)


class QuotaConstraintReportOut(BaseModel):
    axis: str
    value: str
    min_count: int
    max_count: int | None = None
    supply_groups: int
    selected_count: int
    met: bool
    shortfall: int


class QuotaSolveOut(BaseModel):
    dataset_id: str
    set_id: str | None = None
    parent_set_id: str | None = None
    target_total: int
    selected_count: int
    runner_up_count: int
    candidate_count: int
    unique_group_count: int
    dedupe_groups_collapsed: int
    missing_vector_count: int
    missing_score_count: int
    stale_candidate_count: int = 0
    stale_selected_count: int = 0
    mixed_aesthetic_models: list[str] = []
    constraints: list[QuotaConstraintReportOut] = []
    balance_summary: dict[str, dict[str, int]] = {}
    dropped_count: int = 0
    elapsed_ms: float = 0.0
