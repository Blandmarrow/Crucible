"""Add analyst_plans, analyst_plan_steps, visual_audit_runs, visual_audit_results and
Plan-and-Run threshold settings (M13 Phase 4, Decision 27).

Revision ID: d4e9a1b7c3f2
Revises: c8e4f1a2b9d3
Create Date: 2026-12-28

"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "d4e9a1b7c3f2"
down_revision: str | Sequence[str] | None = "c8e4f1a2b9d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    op.create_table(
        "analyst_plans",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("chat_id", sa.String(length=36), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=200), server_default="", nullable=False),
        sa.Column("goal", sa.Text(), server_default="", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="draft", nullable=False),
        sa.Column("provider_id", sa.String(length=36), nullable=True),
        sa.Column("model", sa.String(length=255), server_default="", nullable=False),
        sa.Column("privacy_snapshot", sa.JSON(), nullable=False),
        sa.Column("axes_rubric_hashes", sa.JSON(), nullable=False),
        sa.Column("allow_tier1", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("pre_plan_version_id", sa.String(length=36), nullable=True),
        sa.Column("max_tokens_budget", sa.Integer(), nullable=True),
        sa.Column("estimated_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("current_step_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("pause_reason", sa.String(length=500), nullable=True),
        sa.Column("error_msg", sa.String(length=500), nullable=True),
        sa.Column("summary_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chat_id"], ["chats.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["chat_messages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["provider_id"], ["openai_providers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_analyst_plans_chat_id", "analyst_plans", ["chat_id"], unique=False)
    op.create_index("ix_analyst_plans_dataset_id", "analyst_plans", ["dataset_id"], unique=False)
    op.create_index(
        "ix_analyst_plans_dataset_status", "analyst_plans", ["dataset_id", "status"], unique=False
    )
    op.create_index("ix_analyst_plans_message_id", "analyst_plans", ["message_id"], unique=False)
    op.create_index("ix_analyst_plans_status", "analyst_plans", ["status"], unique=False)

    op.create_table(
        "analyst_plan_steps",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("plan_id", sa.String(length=36), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("tier", sa.Integer(), server_default="0", nullable=False),
        sa.Column("title", sa.String(length=200), server_default="", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("params_json", sa.JSON(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("chat_action_id", sa.Integer(), nullable=True),
        sa.Column("error_msg", sa.String(length=500), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chat_action_id"], ["chat_actions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plan_id"], ["analyst_plans.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_id", "step_index", name="uq_analyst_plan_steps_plan_index"),
    )
    op.create_index("ix_analyst_plan_steps_job_id", "analyst_plan_steps", ["job_id"], unique=False)
    op.create_index("ix_analyst_plan_steps_plan_id", "analyst_plan_steps", ["plan_id"], unique=False)

    op.create_table(
        "visual_audit_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("plan_id", sa.String(length=36), nullable=True),
        sa.Column("source_set_id", sa.String(length=36), nullable=True),
        sa.Column("source_set_part", sa.String(length=16), nullable=True),
        sa.Column("scope_image_ids", sa.JSON(), nullable=True),
        sa.Column("provider_id", sa.String(length=36), nullable=True),
        sa.Column("model", sa.String(length=255), server_default="", nullable=False),
        sa.Column("audit_goal", sa.Text(), server_default="", nullable=False),
        sa.Column("batch_mode", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="running", nullable=False),
        sa.Column("max_tokens_budget", sa.Integer(), nullable=True),
        sa.Column("last_job_id", sa.String(length=36), nullable=True),
        sa.Column("total_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("audited_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("keep_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("drop_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("flag_retag_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("fallback_cells", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tokens_in", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tokens_out", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tokens_cached", sa.Integer(), server_default="0", nullable=False),
        sa.Column("pause_reason", sa.String(length=500), nullable=True),
        sa.Column("error_msg", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["last_job_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plan_id"], ["analyst_plans.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["provider_id"], ["openai_providers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_visual_audit_runs_dataset_id", "visual_audit_runs", ["dataset_id"], unique=False
    )
    op.create_index("ix_visual_audit_runs_plan_id", "visual_audit_runs", ["plan_id"], unique=False)
    op.create_index("ix_visual_audit_runs_status", "visual_audit_runs", ["status"], unique=False)

    op.create_table(
        "visual_audit_results",
        sa.Column("audit_run_id", sa.String(length=36), nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="ok", nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=True),
        sa.Column("human_override", sa.String(length=16), nullable=True),
        sa.Column("used_fallback", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("error", sa.String(length=300), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["audit_run_id"], ["visual_audit_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("audit_run_id", "image_id"),
    )
    op.create_index(
        "ix_visual_audit_results_run_verdict",
        "visual_audit_results",
        ["audit_run_id", "verdict"],
        unique=False,
    )

    op.add_column(
        "threshold_settings",
        sa.Column(
            "analyst_plan_allow_tier1", sa.Boolean(), server_default="0", nullable=False
        ),
    )
    op.add_column(
        "threshold_settings",
        sa.Column(
            "analyst_plan_budget_tokens", sa.Integer(), server_default="500000", nullable=False
        ),
    )


def downgrade() -> None:
    from alembic import op

    op.drop_column("threshold_settings", "analyst_plan_budget_tokens")
    op.drop_column("threshold_settings", "analyst_plan_allow_tier1")

    op.drop_index("ix_visual_audit_results_run_verdict", table_name="visual_audit_results")
    op.drop_table("visual_audit_results")

    op.drop_index("ix_visual_audit_runs_status", table_name="visual_audit_runs")
    op.drop_index("ix_visual_audit_runs_plan_id", table_name="visual_audit_runs")
    op.drop_index("ix_visual_audit_runs_dataset_id", table_name="visual_audit_runs")
    op.drop_table("visual_audit_runs")

    op.drop_index("ix_analyst_plan_steps_plan_id", table_name="analyst_plan_steps")
    op.drop_index("ix_analyst_plan_steps_job_id", table_name="analyst_plan_steps")
    op.drop_table("analyst_plan_steps")

    op.drop_index("ix_analyst_plans_status", table_name="analyst_plans")
    op.drop_index("ix_analyst_plans_message_id", table_name="analyst_plans")
    op.drop_index("ix_analyst_plans_dataset_status", table_name="analyst_plans")
    op.drop_index("ix_analyst_plans_dataset_id", table_name="analyst_plans")
    op.drop_index("ix_analyst_plans_chat_id", table_name="analyst_plans")
    op.drop_table("analyst_plans")
