"""user-chosen custom content groups (Decision 22)

- `content_custom_configs`: saved per-dataset custom group definitions (name, CLIP match
  phrases, optional example image IDs) and strictness. Survives switching back to Auto
  grouping; cascades on dataset delete; no FK to `images`; not mirrored on
  `version_image_states`.
- `content_groupings`: adds `mode` ("auto" / "custom") and `strictness`.
- `content_groups`: adds `kind` ("auto" / "custom" / "other"), `phrases`, and
  `example_image_ids`.

The FK is a table-level `ForeignKeyConstraint` (see c2a8f6b3d417).

Revision ID: c8e4a9d2f1b7
Revises: b6d2e9f4a7c3
Create Date: 2026-12-19

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c8e4a9d2f1b7"
down_revision: str | Sequence[str] | None = "b6d2e9f4a7c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "content_custom_configs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("groups", sa.JSON(), nullable=False),
        sa.Column("strictness", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_content_custom_configs_dataset", "content_custom_configs", ["dataset_id"], unique=True)

    op.add_column(
        "content_groupings",
        sa.Column("mode", sa.String(length=16), server_default="auto", nullable=False),
    )
    op.add_column(
        "content_groupings",
        sa.Column("strictness", sa.String(length=16), nullable=True),
    )

    op.add_column(
        "content_groups",
        sa.Column("kind", sa.String(length=16), server_default="auto", nullable=False),
    )
    op.add_column(
        "content_groups",
        sa.Column("phrases", sa.JSON(), server_default="[]", nullable=False),
    )
    op.add_column(
        "content_groups",
        sa.Column("example_image_ids", sa.JSON(), server_default="[]", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("content_groups") as batch_op:
        batch_op.drop_column("example_image_ids")
        batch_op.drop_column("phrases")
        batch_op.drop_column("kind")

    with op.batch_alter_table("content_groupings") as batch_op:
        batch_op.drop_column("strictness")
        batch_op.drop_column("mode")

    op.drop_index("uq_content_custom_configs_dataset", table_name="content_custom_configs")
    op.drop_table("content_custom_configs")
