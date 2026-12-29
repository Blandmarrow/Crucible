"""Pydantic schemas for Analyst Plan-and-Run Auto Mode & Visual Audits (M13 Phase 4)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.schemas import UtcDatetime

PlanStatus = Literal[
    "draft",
    "rejected",
    "running",
    "awaiting_calibration",
    "waking",
    "paused",
    "paused_budget",
    "paused_error",
    "completed",
    "cancelled",
    "failed",
]

PlanStepKind = Literal[
    "ensure_scores",
    "create_axes",
    "tag_attributes",
    "find_near_duplicates",
    "solve_quota",
    "visual_audit",
    "backfill_quota",
    "make_set",
    "apply_action",
]

PlanStepStatus = Literal[
    "pending",
    "running",
    "awaiting_calibration",
    "done",
    "skipped",
    "failed",
    "cancelled",
]

VisualAuditVerdict = Literal["keep", "drop", "flag_retag"]


class AnalystPlanStepOut(BaseModel):
    id: str
    plan_id: str
    step_index: int
    kind: PlanStepKind
    tier: int
    title: str
    status: PlanStepStatus
    params_json: dict[str, Any] = Field(default_factory=dict)
    details: list[str] = Field(default_factory=list)
    result_json: dict[str, Any] | None = None
    job_id: str | None = None
    chat_action_id: int | None = None
    error_msg: str | None = None
    started_at: UtcDatetime | None = None
    finished_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    model_config = {"from_attributes": True}


class AnalystPlanOut(BaseModel):
    id: str
    chat_id: str
    message_id: int | None = None
    dataset_id: str
    title: str
    goal: str
    status: PlanStatus
    provider_id: str | None = None
    model: str = ""
    allow_tier1: bool = False
    pre_plan_version_id: str | None = None
    max_tokens_budget: int | None = None
    estimated_tokens: int = 0
    current_step_index: int = 0
    pause_reason: str | None = None
    error_msg: str | None = None
    summary_json: dict[str, Any] | None = None
    # Enriched runtime telemetry (filled by router/service when serialized for plan endpoints;
    # defaults stay safe when serialized straight from ORM inside `ChatMessageOut`).
    tokens_used: int = 0
    has_tier1_steps: bool = False
    tier1_setting_enabled: bool | None = None
    drift_warnings: list[str] = Field(default_factory=list)
    wakeup_pending: bool = False
    chat_title: str | None = None
    provider_name: str | None = None
    dataset_name: str | None = None
    created_at: UtcDatetime
    started_at: UtcDatetime | None = None
    finished_at: UtcDatetime | None = None
    updated_at: UtcDatetime
    steps: list[AnalystPlanStepOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class PlanApproveRequest(BaseModel):
    allow_tier1: bool = False
    max_tokens_budget: int | None = Field(default=None, ge=1, le=2_147_483_647)
    provider_id: str | None = None
    model: str | None = Field(default=None, max_length=255)
    visual_audit_lossless_images: bool | None = None


class PlanResumeRequest(BaseModel):
    max_tokens_budget: int | None = Field(default=None, ge=1, le=2_147_483_647)
    clear_tokens_budget: bool = False
    skip_failed_step: bool = False
    promote_calibration: bool = False
    visual_audit_lossless_images: bool | None = None


class VisualAuditResultOut(BaseModel):
    image_id: str
    status: str
    verdict: str | None = None
    human_override: str | None = None
    effective_verdict: str | None = None
    reason: str | None = None
    used_fallback: bool = False
    error: str | None = None


class VisualAuditRunOut(BaseModel):
    id: str
    dataset_id: str
    plan_id: str | None = None
    source_set_id: str | None = None
    source_set_part: str | None = None
    provider_id: str | None = None
    model: str = ""
    audit_goal: str = ""
    batch_mode: str = "auto"
    image_px: int | None = None
    sent_image_px: int | None = None
    lossless_images: bool | None = None
    jpeg_fallback_count: int = 0
    status: str
    max_tokens_budget: int | None = None
    last_job_id: str | None = None
    total_images: int = 0
    audited_images: int = 0
    keep_count: int = 0
    drop_count: int = 0
    flag_retag_count: int = 0
    failed_images: int = 0
    skipped_images: int = 0
    fallback_cells: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    pause_reason: str | None = None
    error_msg: str | None = None
    overrides_locked: bool = False
    overrides_locked_reason: str | None = None
    created_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    updated_at: UtcDatetime
    results: list[VisualAuditResultOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class VisualAuditOverrideRequest(BaseModel):
    image_id: str = Field(..., min_length=1, max_length=36)
    verdict: VisualAuditVerdict | None = None
