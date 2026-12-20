"""add attached_filter to chat_messages

Stores the chat filter number (`chat_refs`, kind="filter") attached to a user
message when sent from the Gallery filter bar (Analyst expansion Part A).

Revision ID: e9a3c5f1b8d2
Revises: d4f7b2a8c9e1
Create Date: 2026-12-20

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e9a3c5f1b8d2"
down_revision: str | Sequence[str] | None = "d4f7b2a8c9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("attached_filter", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("chat_messages") as batch_op:
        batch_op.drop_column("attached_filter")
