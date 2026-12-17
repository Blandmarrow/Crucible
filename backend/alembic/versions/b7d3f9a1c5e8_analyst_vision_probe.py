"""analyst vision check (M12 follow-up batch F1)

- `openai_providers.vision_probe`: whether each model sees images, by the analyst's vision
  check, `{model: {"ok": bool, "checked_at": iso, "detail": str}}` (decision 21's batch F
  amendment, ruling 2). NULL, or no entry for a model, means never checked.

Read by `schemas.openai_provider.vision_verdict` and `analyst_images.image_gate`. A plain
ADD COLUMN.

Revision ID: b7d3f9a1c5e8
Revises: a4c8e2f6b9d1
Create Date: 2026-12-12

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7d3f9a1c5e8"
down_revision: str | Sequence[str] | None = "a4c8e2f6b9d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("openai_providers", sa.Column("vision_probe", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("openai_providers") as batch_op:
        batch_op.drop_column("vision_probe")
