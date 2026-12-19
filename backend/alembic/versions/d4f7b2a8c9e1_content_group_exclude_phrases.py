"""add exclude_phrases to content_groups

Optional CLIP exclude phrases for user-chosen custom content groups (Decision 22
follow-up): stored on `content_groups` so the active grouping records the exclude
phrases used when grouped (alongside `phrases` and `example_image_ids`).

Revision ID: d4f7b2a8c9e1
Revises: c8e4a9d2f1b7
Create Date: 2026-12-19

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4f7b2a8c9e1"
down_revision: str | Sequence[str] | None = "c8e4a9d2f1b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "content_groups",
        sa.Column("exclude_phrases", sa.JSON(), server_default="[]", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("content_groups") as batch_op:
        batch_op.drop_column("exclude_phrases")
