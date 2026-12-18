"""a dataset's caption token limit

- `datasets.caption_token_limit`: the most caption tokens the model the dataset trains
  reads. NULL means the default, 77 (CLIP's). Read by the caption editor's counter, the
  health report's long-captions finding, the Stats token histogram and the analyst's
  context.

A plain ADD COLUMN; the downgrade drops it through a batch rebuild.

Revision ID: b6d2e9f4a7c3
Revises: f3a8c1d6e2b9
Create Date: 2026-12-18

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b6d2e9f4a7c3"
down_revision: str | Sequence[str] | None = "f3a8c1d6e2b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("datasets", sa.Column("caption_token_limit", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("datasets") as batch_op:
        batch_op.drop_column("caption_token_limit")
