"""add analyst tool-loop limits to threshold_settings

Decision 25 Step 4: expose max tool rounds, max calls per round, and max images viewed per
reply for local/free providers (defaults 12, 10, 16) and billed providers (defaults 4, 5, 8).

Revision ID: c4e8a2f1b9d6
Revises: b7e3f1a9c4d2
Create Date: 2026-12-23

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e8a2f1b9d6"
down_revision: str | Sequence[str] | None = "b7e3f1a9c4d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_local_max_tool_rounds", sa.Integer(), server_default="12", nullable=False),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_local_max_calls_per_round", sa.Integer(), server_default="10", nullable=False),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_local_max_images_per_reply", sa.Integer(), server_default="16", nullable=False),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_billed_max_tool_rounds", sa.Integer(), server_default="4", nullable=False),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_billed_max_calls_per_round", sa.Integer(), server_default="5", nullable=False),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_billed_max_images_per_reply", sa.Integer(), server_default="8", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("analyst_billed_max_images_per_reply")
        batch_op.drop_column("analyst_billed_max_calls_per_round")
        batch_op.drop_column("analyst_billed_max_tool_rounds")
        batch_op.drop_column("analyst_local_max_images_per_reply")
        batch_op.drop_column("analyst_local_max_calls_per_round")
        batch_op.drop_column("analyst_local_max_tool_rounds")
