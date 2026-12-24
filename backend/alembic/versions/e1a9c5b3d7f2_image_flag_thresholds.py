"""image and snapshot flag_thresholds columns (Decision 25 Step 15)

- `images.flag_thresholds`: nullable JSON dict recording which threshold setting
  produced each score-derived flag in `quality_flags` (blur, noise, uniformity,
  watermark, NSFW) plus optional `watermark_source` ("detection").
- `version_image_states.flag_thresholds`: snapshot mirror of the same column so
  a restore brings back both the old flags and the thresholds that produced them.
  No backfill: historical thresholds are unknowable, and NULL is handled cleanly
  by Health's out-of-date check.

Revision ID: e1a9c5b3d7f2
Revises: d8f2a6c4e1b9
Create Date: 2026-12-24

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1a9c5b3d7f2"
down_revision: str | Sequence[str] | None = "d8f2a6c4e1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("images", sa.Column("flag_thresholds", sa.JSON(), nullable=True))
    op.add_column("version_image_states", sa.Column("flag_thresholds", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("version_image_states", "flag_thresholds")
    op.drop_column("images", "flag_thresholds")
