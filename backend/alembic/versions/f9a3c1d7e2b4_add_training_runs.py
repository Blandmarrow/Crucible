"""Add training_runs, training_checkpoints, and training_samples tables (M14 Phase 5a).

Revision ID: f9a3c1d7e2b4
Revises: e5a2c7b4d8f1
Create Date: 2026-12-30

"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "f9a3c1d7e2b4"
down_revision: str | Sequence[str] | None = "e5a2c7b4d8f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    op.create_table(
        "training_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("parent_run_id", sa.String(length=36), nullable=True),
        sa.Column("version_id", sa.String(length=36), nullable=True),
        sa.Column("version_dirty", sa.Boolean(), nullable=True),
        sa.Column("export_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("trainer", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="completed", nullable=False),
        sa.Column("base_model", sa.String(length=512), nullable=True),
        sa.Column("base_model_arch", sa.String(length=64), nullable=True),
        sa.Column("source_dir", sa.String(length=1024), nullable=True),
        sa.Column("import_config_json", sa.JSON(), nullable=True),
        sa.Column("parsed_hyperparams_json", sa.JSON(), nullable=False),
        sa.Column("dataset_summary_json", sa.JSON(), nullable=False),
        sa.Column("loss_curve_json", sa.JSON(), nullable=True),
        sa.Column("loss_summary_json", sa.JSON(), nullable=True),
        sa.Column("raw_config_text", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("memorization_checked_at", sa.DateTime(), nullable=True),
        sa.Column("memorization_corpus_source", sa.String(length=32), nullable=True),
        sa.Column("memorization_corpus_count", sa.Integer(), nullable=True),
        sa.Column("memorization_corpus_embedded", sa.Integer(), nullable=True),
        sa.Column("memorization_threshold", sa.Float(), nullable=True),
        sa.Column("memorization_flagged_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["export_id"], ["dataset_exports.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_run_id"], ["training_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["version_id"], ["dataset_versions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_training_runs_dataset_id", "training_runs", ["dataset_id"], unique=False)
    op.create_index(
        "ix_training_runs_parent_run_id", "training_runs", ["parent_run_id"], unique=False
    )
    op.create_index("ix_training_runs_version_id", "training_runs", ["version_id"], unique=False)
    op.create_index("ix_training_runs_export_id", "training_runs", ["export_id"], unique=False)
    op.create_index(
        "ix_training_runs_dataset_created",
        "training_runs",
        ["dataset_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "training_checkpoints",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Float(), nullable=True),
        sa.Column("filename", sa.String(length=512), nullable=True),
        sa.Column("loss_mean", sa.Float(), nullable=True),
        sa.Column("lr", sa.Float(), nullable=True),
        sa.Column("metrics_json", sa.JSON(), nullable=True),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["training_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "step", name="uq_training_checkpoint_run_step"),
    )
    op.create_index(
        "ix_training_checkpoints_run_id", "training_checkpoints", ["run_id"], unique=False
    )

    op.create_table(
        "training_samples",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=36), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("prompt_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("prompt_text", sa.Text(), server_default="", nullable=False),
        sa.Column("seed", sa.Integer(), nullable=True),
        sa.Column("rel_path", sa.String(length=512), nullable=False),
        sa.Column("source_filename", sa.String(length=512), nullable=False),
        sa.Column("source_mtime_ns", sa.BigInteger(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("clip_embedding", sa.LargeBinary(), nullable=True),
        sa.Column("nn_image_id", sa.String(length=36), nullable=True),
        sa.Column("nn_cosine", sa.Float(), nullable=True),
        sa.Column("nn_flagged", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["checkpoint_id"], ["training_checkpoints.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["run_id"], ["training_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_training_samples_run_id", "training_samples", ["run_id"], unique=False)
    op.create_index(
        "ix_training_samples_checkpoint_id", "training_samples", ["checkpoint_id"], unique=False
    )
    op.create_index(
        "ix_training_samples_run_step_idx",
        "training_samples",
        ["run_id", "step", "prompt_index"],
        unique=False,
    )
    op.create_index(
        "ix_training_samples_run_flagged",
        "training_samples",
        ["run_id", "nn_flagged"],
        unique=False,
    )


def downgrade() -> None:
    from alembic import op

    op.drop_index("ix_training_samples_run_flagged", table_name="training_samples")
    op.drop_index("ix_training_samples_run_step_idx", table_name="training_samples")
    op.drop_index("ix_training_samples_checkpoint_id", table_name="training_samples")
    op.drop_index("ix_training_samples_run_id", table_name="training_samples")
    op.drop_table("training_samples")

    op.drop_index("ix_training_checkpoints_run_id", table_name="training_checkpoints")
    op.drop_table("training_checkpoints")

    op.drop_index("ix_training_runs_dataset_created", table_name="training_runs")
    op.drop_index("ix_training_runs_export_id", table_name="training_runs")
    op.drop_index("ix_training_runs_version_id", table_name="training_runs")
    op.drop_index("ix_training_runs_parent_run_id", table_name="training_runs")
    op.drop_index("ix_training_runs_dataset_id", table_name="training_runs")
    op.drop_table("training_runs")
