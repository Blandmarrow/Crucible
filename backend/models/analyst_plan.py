"""Analyst Plan-and-Run Auto Mode & resumable visual audit models (M13 Phase 4).

- `AnalystPlan` and `AnalystPlanStep` store structured multi-step curation plans
  drafted via `propose_plan` and approved once on a Plan Card in Analyst Chat
  (Decision 27). UUID primary keys avoid SQLite rowid reuse (PM-039).
- `VisualAuditRun` and `VisualAuditResult` store resumable vision-LLM quality audits
  (`keep` | `drop` | `flag_retag` + short reason) keyed by `(audit_run_id, image_id)`.
  `VisualAuditResult.image_id` intentionally carries no FK and is not mirrored on
  snapshots, matching `AttributeTagResult` and `LookForResult`.
"""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base

PLAN_STATUSES = (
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
)

PLAN_ACTIVE_STATUSES = ("running", "waking")

PLAN_STEP_KINDS = (
    "ensure_scores",
    "create_axes",
    "tag_attributes",
    "find_near_duplicates",
    "solve_quota",
    "visual_audit",
    "backfill_quota",
    "make_set",
    "apply_action",
)

PLAN_STEP_STATUSES = (
    "pending",
    "running",
    "awaiting_calibration",
    "done",
    "skipped",
    "failed",
    "cancelled",
)

VISUAL_AUDIT_STATUSES = (
    "running",
    "paused_budget",
    "paused_error",
    "completed",
    "cancelled",
    "failed",
)

VISUAL_AUDIT_RESULT_STATUSES = ("ok", "failed")
VISUAL_AUDIT_VERDICTS = ("keep", "drop", "flag_retag")


class AnalystPlan(Base):
    __tablename__ = "analyst_plans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    chat_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False, index=True
    )
    message_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="draft", server_default="draft", index=True
    )
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("openai_providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    privacy_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    axes_rubric_hashes: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    allow_tier1: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    pre_plan_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    max_tokens_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    current_step_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    pause_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_msg: Mapped[str | None] = mapped_column(String(500), nullable=True)
    summary_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    steps: Mapped[list["AnalystPlanStep"]] = relationship(
        "AnalystPlanStep",
        order_by="AnalystPlanStep.step_index",
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        Index("ix_analyst_plans_dataset_status", "dataset_id", "status"),
    )


class AnalystPlanStep(Base):
    __tablename__ = "analyst_plan_steps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("analyst_plans.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    tier: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default="pending"
    )
    params_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    result_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    chat_action_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chat_actions.id", ondelete="SET NULL"), nullable=True
    )
    error_msg: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("plan_id", "step_index", name="uq_analyst_plan_steps_plan_index"),
    )


class VisualAuditRun(Base):
    __tablename__ = "visual_audit_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    plan_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("analyst_plans.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_set_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_set_part: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Persisted when started with explicit `image_ids` (no `source_set_id`) so resume/retry
    # still knows which unvisited images remain.
    scope_image_ids: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("openai_providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    audit_goal: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    batch_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="auto", server_default="auto"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="running", server_default="running", index=True
    )
    max_tokens_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True
    )
    total_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    audited_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    keep_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    drop_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    flag_retag_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failed_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    skipped_images: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    fallback_cells: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    tokens_cached: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    pause_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_msg: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class VisualAuditResult(Base):
    __tablename__ = "visual_audit_results"

    audit_run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("visual_audit_runs.id", ondelete="CASCADE"), primary_key=True
    )
    # Intentionally no FK to images (matches AttributeTagResult & LookForResult).
    image_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ok", server_default="ok"
    )
    verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    human_override: Mapped[str | None] = mapped_column(String(16), nullable=True)
    used_fallback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        Index("ix_visual_audit_results_run_verdict", "audit_run_id", "verdict"),
    )
