"""add analyst memory and feedback columns to chat_messages

Decision 25 Step 3: store privacy-safe reasons for dropped action suggestions
(`dropped_actions`), unissued ref citations (`invalid_refs`), and the per-reply
committed `chat_refs` ceiling (`refs_ceiling`) so chips resolve as of when the reply
finished.

Revision ID: b7e3f1a9c4d2
Revises: c9d4e2a7f3b5
Create Date: 2026-12-22

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e3f1a9c4d2"
down_revision: str | Sequence[str] | None = "c9d4e2a7f3b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("dropped_actions", sa.JSON(), nullable=True))
    op.add_column("chat_messages", sa.Column("invalid_refs", sa.JSON(), nullable=True))
    op.add_column("chat_messages", sa.Column("refs_ceiling", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_messages") as batch_op:
        batch_op.drop_column("refs_ceiling")
        batch_op.drop_column("invalid_refs")
        batch_op.drop_column("dropped_actions")
