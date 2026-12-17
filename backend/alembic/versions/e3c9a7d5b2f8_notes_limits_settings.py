"""the notes limits as settings (M12 review pass, step 2)

- `threshold_settings.analyst_dataset_notes_chars`: how many characters of live notes one
  dataset may hold; 4000, the old fixed cap.
- `threshold_settings.analyst_app_notes_chars`: the same for the app-wide "About me"
  notes; 2000, the old fixed cap.

Read by `notes_service.cap_for`. NOT NULL with a server default, so a plain ADD COLUMN; the
downgrade drops both through a batch rebuild.

Revision ID: e3c9a7d5b2f8
Revises: a8d3f6c2e1b7
Create Date: 2026-12-09

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3c9a7d5b2f8"
down_revision: str | Sequence[str] | None = "a8d3f6c2e1b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_dataset_notes_chars", sa.Integer(), server_default="4000", nullable=False),
    )
    op.add_column(
        "threshold_settings",
        sa.Column("analyst_app_notes_chars", sa.Integer(), server_default="2000", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("threshold_settings") as batch_op:
        batch_op.drop_column("analyst_app_notes_chars")
        batch_op.drop_column("analyst_dataset_notes_chars")
