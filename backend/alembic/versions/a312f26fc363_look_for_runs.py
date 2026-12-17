"""look-for runs and their answers (M12 batch G, G2a)

- `look_for_runs`: one run of "does this image show <phrase>?" over a scope, with its
  optional "not this", the provider and model, and whether CLIP ordered it. Cascades with
  its dataset; the provider is SET NULL.
- `look_for_results`: one row per image in the run, pinned when the run is made, with its
  place in the order and, once asked, the answer. No foreign key to the image, as
  `chat_refs`; cascades with its run. Not mirrored on `version_image_states` (ruling 19).

The FKs are table-level `ForeignKeyConstraint`s (see c2a8f6b3d417).

Revision ID: a312f26fc363
Revises: d4f1a7c3e9b2
Create Date: 2026-12-15

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a312f26fc363"
down_revision: str | Sequence[str] | None = "d4f1a7c3e9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "look_for_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("phrase", sa.String(length=64), nullable=False),
        sa.Column("exclude", sa.String(length=64), nullable=True),
        sa.Column("provider_id", sa.String(length=36), nullable=True),
        sa.Column("model", sa.String(length=255), nullable=False),
        sa.Column("config", sa.String(length=255), nullable=True),
        sa.Column("scope", sa.JSON(), nullable=False),
        sa.Column("trial_size", sa.Integer(), nullable=False),
        sa.Column("ordered", sa.Boolean(), nullable=False),
        sa.Column("chat_action_id", sa.Integer(), nullable=True),
        sa.Column("last_job_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["provider_id"], ["openai_providers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_look_for_runs_dataset_id", "look_for_runs", ["dataset_id"])
    op.create_table(
        "look_for_results",
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("clip_score", sa.Float(), nullable=True),
        sa.Column("answer", sa.String(length=8), nullable=True),
        sa.Column("logodds", sa.Float(), nullable=True),
        sa.Column("answered_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["look_for_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id", "image_id"),
    )
    op.create_index("ix_look_for_results_image", "look_for_results", ["image_id"])
    op.create_index("ix_look_for_results_run_rank", "look_for_results", ["run_id", "rank"])


def downgrade() -> None:
    op.drop_index("ix_look_for_results_run_rank", table_name="look_for_results")
    op.drop_index("ix_look_for_results_image", table_name="look_for_results")
    op.drop_table("look_for_results")
    op.drop_index("ix_look_for_runs_dataset_id", table_name="look_for_runs")
    op.drop_table("look_for_runs")
