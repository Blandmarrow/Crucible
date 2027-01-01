"""Add note_attachments and dataset_library_attachments tables.

Revision ID: d7f3b9a1e6c2
Revises: c2e8a5d1f4b9
Create Date: 2027-01-01
"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "d7f3b9a1e6c2"
down_revision: str | Sequence[str] | None = "c2e8a5d1f4b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    op.create_table(
        "note_attachments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=True),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=True),
        sa.Column("format", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.String(length=300), server_default="", nullable=False),
        sa.Column("char_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_note_attachments_dataset_id",
        "note_attachments",
        ["dataset_id"],
        unique=False,
    )

    op.create_table(
        "dataset_library_attachments",
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("attachment_id", sa.String(length=36), nullable=False),
        sa.Column("linked_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["attachment_id"], ["note_attachments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("dataset_id", "attachment_id"),
    )
    op.create_index(
        "ix_dataset_library_attachments_dataset_id",
        "dataset_library_attachments",
        ["dataset_id"],
        unique=False,
    )
    op.create_index(
        "ix_dataset_library_attachments_attachment_id",
        "dataset_library_attachments",
        ["attachment_id"],
        unique=False,
    )


def downgrade() -> None:
    from alembic import op

    op.drop_index(
        "ix_dataset_library_attachments_attachment_id",
        table_name="dataset_library_attachments",
    )
    op.drop_index(
        "ix_dataset_library_attachments_dataset_id",
        table_name="dataset_library_attachments",
    )
    op.drop_table("dataset_library_attachments")

    op.drop_index("ix_note_attachments_dataset_id", table_name="note_attachments")
    op.drop_table("note_attachments")
