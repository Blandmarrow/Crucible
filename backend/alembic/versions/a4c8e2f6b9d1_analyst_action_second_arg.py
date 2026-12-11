"""analyst action second argument (M12 follow-up batch E1)

- `chat_actions.arg2`: an action's second quoted argument, cleaned (`replace_text`'s
  replacement, `merge_tags`' tag to keep); NULL for an action that takes one or none, and
  `""` for a replacement that deletes (decision 21's batch E amendment, ruling 2).

Read by `analyst_actions`. A plain ADD COLUMN.

Revision ID: a4c8e2f6b9d1
Revises: f3a9c7e5b2d4
Create Date: 2026-12-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4c8e2f6b9d1"
down_revision: str | Sequence[str] | None = "f3a9c7e5b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("chat_actions") as batch_op:
        batch_op.add_column(sa.Column("arg2", sa.String(length=64), nullable=True))


def downgrade() -> None:
    # The caption-edit actions are unknown to the code before this revision, which would
    # refuse the rows and fail the whole chat's read: they go, with their change records.
    # Those are deleted first and by hand: Alembic's engine does not turn SQLite's foreign
    # keys on, so the cascade would not run.
    edits = "('replace_text', 'add_trigger_word', 'remove_trigger_word', 'merge_tags')"
    op.execute(f"DELETE FROM chat_action_changes WHERE action_id IN "
               f"(SELECT id FROM chat_actions WHERE action IN {edits})")
    op.execute(f"DELETE FROM chat_actions WHERE action IN {edits}")
    with op.batch_alter_table("chat_actions") as batch_op:
        batch_op.drop_column("arg2")
