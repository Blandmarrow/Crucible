"""the analyst's actions, one row per action a reply proposed (M12 phase 4a)

- `chat_actions`: an action from a reply's `crucible-actions` block and the finding it
  works on, pending until the user confirms or rejects it, then the job that ran it, the
  snapshot taken first and what it did. It cascades with its reply, as `chat_proposals`
  does; its job and snapshot are `SET NULL`, since both can be pruned while the record of
  the action should stand.

The FKs are table-level `ForeignKeyConstraint`s (see c2a8f6b3d417).

Revision ID: e3a7c5d1f9b2
Revises: 6c65a3a41ae0
Create Date: 2026-12-05

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3a7c5d1f9b2"
down_revision: str | Sequence[str] | None = "6c65a3a41ae0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_actions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("finding_id", sa.String(length=64), nullable=False),
        sa.Column("count_at_proposal", sa.Integer(), server_default="0", nullable=False),
        sa.Column("choice", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("version_id", sa.String(length=36), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["chat_messages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["version_id"], ["dataset_versions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_chat_actions_message_id"), "chat_actions", ["message_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_chat_actions_message_id"), table_name="chat_actions")
    op.drop_table("chat_actions")
