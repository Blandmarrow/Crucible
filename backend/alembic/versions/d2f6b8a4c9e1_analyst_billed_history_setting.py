"""the billed provider's history size as a setting (M12 follow-up batch A)

- `threshold_settings.analyst_billed_history_chars`: the most chat history, and tool
  results in one turn, sent to a billed provider, in characters; 24000, the old fixed
  history size. A free provider is sized by its context window instead.

Read by `analyst_context.size_budgets`. NOT NULL with a server default, so a plain ADD
COLUMN; the downgrade drops it through a batch rebuild.

Revision ID: d2f6b8a4c9e1
Revises: c7e2a9f4d1b3
Create Date: 2026-12-10

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d2f6b8a4c9e1"
down_revision: str | Sequence[str] | None = "c7e2a9f4d1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_billed_history_chars", sa.Integer(), server_default="24000", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("analyst_billed_history_chars")
