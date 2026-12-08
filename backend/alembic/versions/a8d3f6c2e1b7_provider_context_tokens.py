"""a provider's typed context size, for the analyst chat's context meter (M12)

- `openai_providers.context_tokens`: the user's word on how many tokens one request to
  this provider may hold. NULL means detect it from the server
  (`services/context_window.py`); a remote API reports none, so there it is typed.

A nullable column with no foreign key, so a plain ADD COLUMN; the downgrade drops it
through a batch rebuild.

Revision ID: a8d3f6c2e1b7
Revises: c7e5b2a9d4f1
Create Date: 2026-12-08

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8d3f6c2e1b7"
down_revision: str | Sequence[str] | None = "c7e5b2a9d4f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("openai_providers", sa.Column("context_tokens", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("openai_providers") as batch_op:
        batch_op.drop_column("context_tokens")
