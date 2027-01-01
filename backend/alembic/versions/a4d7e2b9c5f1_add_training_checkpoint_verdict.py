"""Add nullable verdict column to training_checkpoints (M14.1 T4-2).

Revision ID: a4d7e2b9c5f1
Revises: f9a3c1d7e2b4
Create Date: 2026-12-31

"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "a4d7e2b9c5f1"
down_revision: str | Sequence[str] | None = "f9a3c1d7e2b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    op.add_column(
        "training_checkpoints",
        sa.Column("verdict", sa.String(length=24), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("training_checkpoints") as batch_op:
        batch_op.drop_column("verdict")
