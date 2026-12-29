"""Add nullable ollama_image_max_px and ollama_timeout_s columns to threshold_settings
(Pass 2A Slice A / N3).

Revision ID: e5a2c7b4d8f1
Revises: d4e9a1b7c3f2
Create Date: 2026-12-29

"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "e5a2c7b4d8f1"
down_revision: str | Sequence[str] | None = "d4e9a1b7c3f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    op.add_column(
        "threshold_settings",
        sa.Column("ollama_image_max_px", sa.Integer(), nullable=True),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("ollama_timeout_s", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    op.drop_column("threshold_settings", "ollama_timeout_s")
    op.drop_column("threshold_settings", "ollama_image_max_px")
