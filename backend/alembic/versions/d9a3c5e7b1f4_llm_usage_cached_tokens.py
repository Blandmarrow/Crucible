"""cached input tokens on a chat's usage (M12 follow-up, the request's cost)

- `llm_usage.tokens_cached`: the part of the call's `tokens_in` the server read from its
  prompt cache; NULL when the server did not say, which is not 0.
- `chat_messages.tokens_cached`: the same, summed over a reply's calls that said.

Written by `chat_runner` from `chat_stream.cached_tokens`, and shown on the reply's token
line (docs/dev/analyst/request-cost.md). A budget still counts `tokens_in` in full. Two
plain ADD COLUMNs.

Revision ID: d9a3c5e7b1f4
Revises: b7c4e2d9a1f6
Create Date: 2026-12-17

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d9a3c5e7b1f4"
down_revision: str | Sequence[str] | None = "b7c4e2d9a1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_usage", sa.Column("tokens_cached", sa.Integer(), nullable=True))
    op.add_column("chat_messages", sa.Column("tokens_cached", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_messages") as batch_op:
        batch_op.drop_column("tokens_cached")
    with op.batch_alter_table("llm_usage") as batch_op:
        batch_op.drop_column("tokens_cached")
