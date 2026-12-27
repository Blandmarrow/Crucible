"""Add durable `dataset_exports` provenance table (M13 Phase 3b).

Persists completed export metadata (`image_ids`, `version_id`, `image_set_id`,
`export_kind`, `config_json`) beyond the 30-day `background_jobs` retention sweep so
M14 LoRA training-run importers can auto-link via `.crucible-export.json`.

Revision ID: c8e4f1a2b9d3
Revises: a7c9e2b4d6f8
Create Date: 2026-12-27

"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "c8e4f1a2b9d3"
down_revision: str | Sequence[str] | None = "a7c9e2b4d6f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    op.create_table(
        "dataset_exports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("version_id", sa.String(length=36), nullable=True),
        sa.Column("version_dirty", sa.Boolean(), nullable=True),
        sa.Column("image_set_id", sa.String(length=36), nullable=True),
        sa.Column("image_set_part", sa.String(length=16), nullable=True),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("export_kind", sa.String(length=32), nullable=False),
        sa.Column("output_dir", sa.String(length=1024), nullable=False),
        sa.Column("image_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("image_ids", sa.JSON(), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["image_set_id"], ["chat_image_sets.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["version_id"], ["dataset_versions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dataset_exports_dataset_created",
        "dataset_exports",
        ["dataset_id", "created_at"],
        unique=False,
    )
    op.create_index("ix_dataset_exports_image_set_id", "dataset_exports", ["image_set_id"], unique=False)
    op.create_index("ix_dataset_exports_job_id", "dataset_exports", ["job_id"], unique=False)
    op.create_index("ix_dataset_exports_version_id", "dataset_exports", ["version_id"], unique=False)


def downgrade() -> None:
    from alembic import op

    op.drop_index("ix_dataset_exports_version_id", table_name="dataset_exports")
    op.drop_index("ix_dataset_exports_job_id", table_name="dataset_exports")
    op.drop_index("ix_dataset_exports_image_set_id", table_name="dataset_exports")
    op.drop_index("ix_dataset_exports_dataset_created", table_name="dataset_exports")
    op.drop_table("dataset_exports")
