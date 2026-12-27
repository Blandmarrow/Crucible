"""Make `chat_image_sets.chat_id` nullable for standalone UI quota sets (M13 Phase 3 PR 3).

Chat-created image sets keep `chat_id` populated and cascade on chat delete; standalone
quota sets solved from the Attributes tab set `chat_id = NULL` and cascade on dataset
delete via `dataset_id`.

Revision ID: a7c9e2b4d6f8
Revises: f3b8c2d9a4e1
Create Date: 2026-12-27

"""
from collections.abc import Sequence

import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "a7c9e2b4d6f8"
down_revision: str | Sequence[str] | None = "f3b8c2d9a4e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    from alembic import op

    with op.batch_alter_table("chat_image_sets", schema=None) as batch_op:
        batch_op.alter_column(
            "chat_id",
            existing_type=sa.String(length=36),
            nullable=True,
        )


def downgrade() -> None:
    from alembic import op

    op.execute(
        "DELETE FROM chat_image_set_members "
        "WHERE set_id IN (SELECT id FROM chat_image_sets WHERE chat_id IS NULL)"
    )
    op.execute("DELETE FROM chat_image_sets WHERE chat_id IS NULL")
    with op.batch_alter_table("chat_image_sets", schema=None) as batch_op:
        batch_op.alter_column(
            "chat_id",
            existing_type=sa.String(length=36),
            nullable=False,
        )
