"""chat tool call images (M12 follow-up batch F3)

- `chat_tool_calls.images`: on a `view_images` call, the chat's numbers for the images
  whose pixels went with it (`chat_refs`), in order; NULL for a call that sent none.
  Numbers, not ids, and no foreign key, as `chat_refs` itself (decision 21's batch F
  amendment, ruling 4).

Read by the chat page, which shows them as thumbnails in the call's details
(docs/dev/analyst/images-chat.md § view_images). A plain ADD COLUMN.

Revision ID: d4f1a7c3e9b2
Revises: c2e8a4f6d1b3
Create Date: 2026-12-12

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4f1a7c3e9b2"
down_revision: str | Sequence[str] | None = "c2e8a4f6d1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_tool_calls", sa.Column("images", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_tool_calls") as batch_op:
        batch_op.drop_column("images")
