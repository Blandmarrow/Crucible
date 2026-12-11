"""the analyst's image and filter numbers, one row per number a chat gave out (M12 follow-up batch B)

- `chat_refs`: a chat's numbered images and filters, so a model names an image or a
  filter by a number the server resolves, never by a path, an id or a filter of its own.
  Numbered per chat and per kind; the same image or filter keeps its number (`key`). No
  foreign key to the image: a restore re-inserts a deleted image under its old id, and its
  number works again. It cascades with its chat.

The FK is a table-level `ForeignKeyConstraint` (see c2a8f6b3d417).

Revision ID: a3c9e5f1b7d2
Revises: d2f6b8a4c9e1
Create Date: 2026-12-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3c9e5f1b7d2"
down_revision: str | Sequence[str] | None = "d2f6b8a4c9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_refs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("filter_spec", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chat_id"], ["chats.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id", "kind", "n", name="uq_chat_refs_number"),
        sa.UniqueConstraint("chat_id", "kind", "key", name="uq_chat_refs_key"),
    )


def downgrade() -> None:
    op.drop_table("chat_refs")
