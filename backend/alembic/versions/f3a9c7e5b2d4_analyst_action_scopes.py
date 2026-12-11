"""analyst action scopes and change records (M12 follow-up batch D2)

- `chat_actions.scope_kind` (`finding`, `filter` or `images`; NOT NULL, `finding` for every
  earlier row), `scope_refs` (the filter or image numbers) and `arg` (a label action's
  label name); `finding_id` becomes nullable, since a filter or image scope has none.
- `chat_action_changes`: what an action with its own undo changed, one row per change,
  read by its Undo. No foreign key to the image or the label, as the labels mirror has
  none; the action cascades.

Read by `analyst_actions`. The nullable `finding_id` needs a batch rebuild on SQLite; the
rest are plain ADD COLUMNs and a new table.

Revision ID: f3a9c7e5b2d4
Revises: e8b2d6f4a1c7
Create Date: 2026-12-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3a9c7e5b2d4"
down_revision: str | Sequence[str] | None = "e8b2d6f4a1c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("chat_actions") as batch_op:
        batch_op.add_column(sa.Column("scope_kind", sa.String(length=16), server_default="finding", nullable=False))
        batch_op.add_column(sa.Column("scope_refs", sa.JSON(none_as_null=True), nullable=True))
        batch_op.add_column(sa.Column("arg", sa.String(length=64), nullable=True))
        batch_op.alter_column("finding_id", existing_type=sa.String(length=64), nullable=True)
    op.create_table(
        "chat_action_changes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("action_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=True),
        sa.Column("label_id", sa.String(length=36), nullable=True),
        sa.Column("before", sa.Text(), nullable=True),
        sa.Column("after_hash", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["action_id"], ["chat_actions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_chat_action_changes_action_id"), "chat_action_changes", ["action_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_chat_action_changes_action_id"), table_name="chat_action_changes")
    op.drop_table("chat_action_changes")
    # A filter or image action has no finding to fall back on, and the label actions (any
    # scope, and the `undone` status) are unknown to the code before this revision, whose
    # status list would refuse the row and fail the whole chat's read: they all go.
    op.execute("DELETE FROM chat_actions WHERE finding_id IS NULL OR action IN ('add_label', 'remove_label') "
               "OR status = 'undone'")
    with op.batch_alter_table("chat_actions") as batch_op:
        batch_op.alter_column("finding_id", existing_type=sa.String(length=64), nullable=False)
        batch_op.drop_column("arg")
        batch_op.drop_column("scope_refs")
        batch_op.drop_column("scope_kind")
