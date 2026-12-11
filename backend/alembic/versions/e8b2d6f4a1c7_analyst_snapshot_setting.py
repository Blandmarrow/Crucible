"""the analyst's snapshot setting (M12 follow-up batch D1)

- `threshold_settings.analyst_snapshot_before_action`: whether an analyst action takes a
  snapshot before it runs; on, as every action did before the setting existed.
- `chat_actions.snapshot`: whether confirm planned one for that action. NULL until it is
  confirmed, and on every row confirmed before this revision, all of which took one.

Read by `analyst_actions._snapshot_plan`. Both plain ADD COLUMNs; the downgrade drops
them through a batch rebuild.

Revision ID: e8b2d6f4a1c7
Revises: a3c9e5f1b7d2
Create Date: 2026-12-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e8b2d6f4a1c7"
down_revision: str | Sequence[str] | None = "a3c9e5f1b7d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_snapshot_before_action", sa.Boolean(), server_default="1", nullable=False),
    )
    op.add_column("chat_actions", sa.Column("snapshot", sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_actions") as batch_op:
        batch_op.drop_column("snapshot")
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("analyst_snapshot_before_action")
