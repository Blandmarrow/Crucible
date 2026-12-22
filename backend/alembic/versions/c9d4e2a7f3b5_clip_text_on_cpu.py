"""add clip_text_on_cpu to threshold_settings

Opt-in CPU CLIP text encoding (Decision 24): lets users on tight single-GPU rigs run
CLIP text queries (analyst visual search, custom content groups, Look For) on CPU with
zero VRAM usage.

Revision ID: c9d4e2a7f3b5
Revises: e6a2c4f8b1d3
Create Date: 2026-12-22

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9d4e2a7f3b5"
down_revision: str | Sequence[str] | None = "e6a2c4f8b1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("clip_text_on_cpu", sa.Boolean(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("clip_text_on_cpu")
