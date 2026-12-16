"""content groups (M12 batch H, H2a)

- `content_groupings`: the dataset's one grouping (a unique index on `dataset_id`), with
  its k, the image and vector counts and how long it took. Cascades with its dataset.
- `content_groups`: one row per group, with its stored size, its name from the captions
  (NULL for "Group N"), the category and the name's terms. Cascades with its grouping.
- `content_group_members`: one row per grouped image, with its cosine to the group's centre
  and its rank from the centre out. No foreign key to the image, as `look_for_results`;
  cascades with its group. Not mirrored on `version_image_states` (batch G's ruling 19).

The FKs are table-level `ForeignKeyConstraint`s (see c2a8f6b3d417).

Revision ID: b7c4e2d9a1f6
Revises: a312f26fc363
Create Date: 2026-12-16

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c4e2d9a1f6"
down_revision: str | Sequence[str] | None = "a312f26fc363"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "content_groupings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("k", sa.Integer(), nullable=False),
        sa.Column("image_total", sa.Integer(), nullable=False),
        sa.Column("vector_count", sa.Integer(), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_content_groupings_dataset", "content_groupings", ["dataset_id"], unique=True)
    op.create_table(
        "content_groups",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("grouping_id", sa.String(length=36), nullable=False),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("terms", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["grouping_id"], ["content_groupings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_content_groups_grouping_id", "content_groups", ["grouping_id"])
    op.create_table(
        "content_group_members",
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=False),
        sa.Column("cosine", sa.Float(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["content_groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("group_id", "image_id"),
    )
    op.create_index("ix_content_group_members_image", "content_group_members", ["image_id"])
    op.create_index("ix_content_group_members_group_rank", "content_group_members", ["group_id", "rank"])


def downgrade() -> None:
    op.drop_index("ix_content_group_members_group_rank", table_name="content_group_members")
    op.drop_index("ix_content_group_members_image", table_name="content_group_members")
    op.drop_table("content_group_members")
    op.drop_index("ix_content_groups_grouping_id", table_name="content_groups")
    op.drop_table("content_groups")
    op.drop_index("uq_content_groupings_dataset", table_name="content_groupings")
    op.drop_table("content_groupings")
