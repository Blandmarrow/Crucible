"""add independent mode to content_custom_configs and content_groupings

Optional independent CLIP search mode for user-chosen custom content groups (Decision 22
amendment): lets each custom group score and match independently so images can belong to
multiple groups, while keeping linked (exclusive) grouping as the default.

Revision ID: e6a2c4f8b1d3
Revises: f4b8d2a9c1e6
Create Date: 2026-12-22

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e6a2c4f8b1d3"
down_revision: str | Sequence[str] | None = "f4b8d2a9c1e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "content_custom_configs",
        sa.Column("independent", sa.Boolean(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "content_groupings",
        sa.Column("independent", sa.Boolean(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("content_groupings") as batch_op:
        batch_op.drop_column("independent")
    with op.batch_alter_table("content_custom_configs") as batch_op:
        batch_op.drop_column("independent")
