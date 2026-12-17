"""proposals that set a dataset field or dismiss a finding (M12 follow-up batch C)

- `chat_proposals.finding_id`: the finding a `dismiss` proposal dismisses.
- `chat_proposals.count_at_proposal`: for a proposal setting the default licence, the
  images using the default when the reply was stored.
- `chat_proposals.replaced_item_id`: the live dismissal an accepted `dismiss` replaced,
  which undo restores.

All nullable, so plain ADD COLUMNs; the downgrade drops them through a batch rebuild.

Revision ID: c7e2a9f4d1b3
Revises: f4b8d2a6c1e9
Create Date: 2026-12-10

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7e2a9f4d1b3"
down_revision: str | Sequence[str] | None = "f4b8d2a6c1e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chat_proposals", sa.Column("finding_id", sa.String(length=64), nullable=True))
    op.add_column("chat_proposals", sa.Column("count_at_proposal", sa.Integer(), nullable=True))
    op.add_column("chat_proposals", sa.Column("replaced_item_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_proposals") as batch_op:
        batch_op.drop_column("replaced_item_id")
        batch_op.drop_column("count_at_proposal")
        batch_op.drop_column("finding_id")
