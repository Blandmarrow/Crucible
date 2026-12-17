"""selection bar

The gallery selection bar's chosen actions and their order (review pass ruling 6),
kept on the settings row like the run form. NULL means never saved.

Revision ID: f4b8d2a6c1e9
Revises: e3c9a7d5b2f8
Create Date: 2026-12-09 18:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4b8d2a6c1e9"
down_revision: str | None = "e3c9a7d5b2f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("threshold_settings", sa.Column("selection_bar", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("selection_bar")
