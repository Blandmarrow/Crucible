"""chat message attachments (M12 follow-up batch F2)

- `chat_messages.attachments`: on a user message, the chat's numbers for the images
  attached to it (`chat_refs`), in the order attached; NULL for none. Numbers, not ids, and
  no foreign key, as `chat_refs` itself (decision 21's batch F amendment, ruling 4).

Read by `analyst_context.build_context`, which decides whether their pixels go
(docs/dev/analyst/images-chat.md § Attachments). A plain ADD COLUMN.

Revision ID: c2e8a4f6d1b3
Revises: b7d3f9a1c5e8
Create Date: 2026-12-12

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c2e8a4f6d1b3"
down_revision: str | Sequence[str] | None = "b7d3f9a1c5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_messages", sa.Column("attachments", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_messages") as batch_op:
        batch_op.drop_column("attachments")
