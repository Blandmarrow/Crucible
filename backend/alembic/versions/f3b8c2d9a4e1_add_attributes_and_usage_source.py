"""First-class dataset attributes, pixel_tag, snapshot mirror, and unified LlmUsage source (M13 Phase 3)

- `attribute_axes`: dataset-scoped typed enum axes (`single` | `multi`) with `rubric_hash`.
- `image_attributes`: normalized per-(image, axis, value_key) rows with `pixel_tag` and
  `rubric_hash` staleness tracking (no `dataset_id`, matching `image_labels`).
- `attribute_tag_runs` / `attribute_tag_results`: resumable multi-axis vision tagger runs
  keyed by `(tag_run_id, image_id)`.
- `images.pixel_tag` + `version_image_states.pixel_tag`: rotated in `utils.record_in_place`
  for zero-SQL attribute staleness.
- `version_image_states.attributes`: nullable JSON mirror (no server default — NULL means
  pre-Phase-3 snapshot).
- `llm_usage.{source, job_id, plan_id}`: schema groundwork for PR 2's batch tagger,
  which will separate interactive chat budgets from background batch/plan jobs while
  keeping unified daily billing.

Revision ID: f3b8c2d9a4e1
Revises: e1a9c5b3d7f2
Create Date: 2026-12-27

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3b8c2d9a4e1"
down_revision: str | Sequence[str] | None = "e1a9c5b3d7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "attribute_axes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("allowed_values", sa.JSON(), nullable=False),
        sa.Column("rubric", sa.Text(), server_default="", nullable=False),
        sa.Column("rubric_hash", sa.String(length=16), server_default="", nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dataset_id", "key", name="uq_attribute_axes_dataset_key"),
    )
    op.create_index("ix_attribute_axes_dataset_id", "attribute_axes", ["dataset_id"], unique=False)
    op.create_index("ix_attribute_axes_dataset_sort", "attribute_axes", ["dataset_id", "sort_order"], unique=False)

    op.create_table(
        "image_attributes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=False),
        sa.Column("axis_id", sa.String(length=36), nullable=False),
        sa.Column("value_key", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=16), server_default="manual", nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("model", sa.String(length=255), nullable=True),
        sa.Column("rubric_hash", sa.String(length=16), nullable=True),
        sa.Column("pixel_tag", sa.String(length=16), nullable=True),
        sa.Column("tag_run_id", sa.String(length=36), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["axis_id"], ["attribute_axes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["image_id"], ["images.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("image_id", "axis_id", "value_key", name="uq_image_attr_value"),
    )
    op.create_index("ix_image_attributes_axis_id", "image_attributes", ["axis_id"], unique=False)
    op.create_index(
        "ix_image_attributes_axis_val_img",
        "image_attributes",
        ["axis_id", "value_key", "image_id"],
        unique=False,
    )
    op.create_index("ix_image_attributes_image_axis", "image_attributes", ["image_id", "axis_id"], unique=False)
    op.create_index("ix_image_attributes_image_id", "image_attributes", ["image_id"], unique=False)

    op.create_table(
        "attribute_tag_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="running", nullable=False),
        sa.Column("mode", sa.String(length=24), server_default="full", nullable=False),
        sa.Column("provider_id", sa.String(length=36), nullable=True),
        sa.Column("model", sa.String(length=255), server_default="", nullable=False),
        sa.Column("batch_mode", sa.String(length=24), server_default="auto", nullable=False),
        sa.Column("axes_snapshot", sa.JSON(), nullable=False),
        sa.Column("scope_spec", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("overwrite_manual", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("overwrite_fresh", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("calibration_size", sa.Integer(), server_default="30", nullable=False),
        sa.Column("max_tokens_budget", sa.Integer(), nullable=True),
        sa.Column("last_job_id", sa.String(length=36), nullable=True),
        sa.Column("total_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tagged_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped_images", sa.Integer(), server_default="0", nullable=False),
        sa.Column("fallback_cells", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tokens_in", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tokens_out", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tokens_cached", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["last_job_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["provider_id"], ["openai_providers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_attribute_tag_runs_dataset_id", "attribute_tag_runs", ["dataset_id"], unique=False)

    op.create_table(
        "attribute_tag_results",
        sa.Column("tag_run_id", sa.String(length=36), nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="ok", nullable=False),
        sa.Column("predicted", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("uncertain", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("human_corrected", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("used_fallback", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("error", sa.String(length=300), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tag_run_id"], ["attribute_tag_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tag_run_id", "image_id"),
    )
    op.create_index("ix_attribute_tag_results_image", "attribute_tag_results", ["image_id"], unique=False)
    op.create_index(
        "ix_attribute_tag_results_run_status",
        "attribute_tag_results",
        ["tag_run_id", "status"],
        unique=False,
    )

    op.add_column("images", sa.Column("pixel_tag", sa.String(length=16), nullable=True))
    op.add_column("version_image_states", sa.Column("pixel_tag", sa.String(length=16), nullable=True))
    op.add_column("version_image_states", sa.Column("attributes", sa.JSON(), nullable=True))

    with op.batch_alter_table("llm_usage") as batch_op:
        batch_op.add_column(sa.Column("source", sa.String(length=24), server_default="chat", nullable=False))
        batch_op.add_column(sa.Column("job_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("plan_id", sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            "fk_llm_usage_job_id", "background_jobs", ["job_id"], ["id"], ondelete="SET NULL"
        )
        batch_op.create_index("ix_llm_usage_source", ["source"], unique=False)
        batch_op.create_index("ix_llm_usage_job_id", ["job_id"], unique=False)
        batch_op.create_index("ix_llm_usage_plan_id", ["plan_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("llm_usage") as batch_op:
        batch_op.drop_index("ix_llm_usage_plan_id")
        batch_op.drop_index("ix_llm_usage_job_id")
        batch_op.drop_index("ix_llm_usage_source")
        batch_op.drop_constraint("fk_llm_usage_job_id", type_="foreignkey")
        batch_op.drop_column("plan_id")
        batch_op.drop_column("job_id")
        batch_op.drop_column("source")

    op.drop_column("version_image_states", "attributes")
    op.drop_column("version_image_states", "pixel_tag")
    op.drop_column("images", "pixel_tag")

    op.drop_index("ix_attribute_tag_results_run_status", table_name="attribute_tag_results")
    op.drop_index("ix_attribute_tag_results_image", table_name="attribute_tag_results")
    op.drop_table("attribute_tag_results")

    op.drop_index("ix_attribute_tag_runs_dataset_id", table_name="attribute_tag_runs")
    op.drop_table("attribute_tag_runs")

    op.drop_index("ix_image_attributes_image_id", table_name="image_attributes")
    op.drop_index("ix_image_attributes_image_axis", table_name="image_attributes")
    op.drop_index("ix_image_attributes_axis_val_img", table_name="image_attributes")
    op.drop_index("ix_image_attributes_axis_id", table_name="image_attributes")
    op.drop_table("image_attributes")

    op.drop_index("ix_attribute_axes_dataset_sort", table_name="attribute_axes")
    op.drop_index("ix_attribute_axes_dataset_id", table_name="attribute_axes")
    op.drop_table("attribute_axes")
