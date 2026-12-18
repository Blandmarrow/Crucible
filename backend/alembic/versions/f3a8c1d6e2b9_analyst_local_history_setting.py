"""the local provider's history size as a setting

- `threshold_settings.analyst_local_history_chars`: the most chat history, and tool
  results in one turn, sent to a free provider whose context window is known, in
  characters; 96000, the old fixed `LOCAL_CEILING_CHARS`. The window can still hold it
  lower.

Read by `analyst_context.size_budgets`. NOT NULL with a server default, so a plain ADD
COLUMN; the downgrade drops it through a batch rebuild.

Revision ID: f3a8c1d6e2b9
Revises: e5b9d2f7c3a1
Create Date: 2026-12-18

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3a8c1d6e2b9"
down_revision: str | Sequence[str] | None = "e5b9d2f7c3a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_local_history_chars", sa.Integer(), server_default="96000", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("analyst_local_history_chars")
