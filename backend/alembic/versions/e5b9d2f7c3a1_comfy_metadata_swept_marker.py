"""mark which ComfyUI metadata parser version the startup sweep finished at

- `threshold_settings.comfy_metadata_swept`: the `COMFY_PARSER_VERSION` that
  `generation_metadata_sweep.reparse_stale_comfy_metadata` last completed at. The sweep
  reads every ComfyUI row's generation metadata (~55 KB each), so without a marker it
  would re-read the whole table on every launch. `0` means never swept, which is right
  for every existing database: the parser it replaces wrote no version at all.

One plain ADD COLUMN with a server default, so existing rows need no backfill.

Revision ID: e5b9d2f7c3a1
Revises: d9a3c5e7b1f4
Create Date: 2026-12-17

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5b9d2f7c3a1"
down_revision: str | Sequence[str] | None = "d9a3c5e7b1f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("comfy_metadata_swept", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("comfy_metadata_swept")
