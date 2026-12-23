"""analyst image sets and their members (Decision 25 Step 6)

- `chat_image_sets`: fixed image sets built by analyst tools (`search_visual`,
  `find_near_duplicates`, `make_set`), storing structured recipes and the privacy
  categories that contributed to them. Cascades with its chat and dataset.
- `chat_image_set_members`: ordered member rows `(set_id, image_id)` with optional
  `group_id`, `part` (`keep` / `extra`), `score`, and `rank`. No foreign key to
  `images`, matching `chat_refs`, `look_for_results`, and `content_group_members`;
  not mirrored on `version_image_states`.

Revision ID: d8f2a6c4e1b9
Revises: c4e8a2f1b9d6
Create Date: 2026-12-23

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8f2a6c4e1b9"
down_revision: str | Sequence[str] | None = "c4e8a2f1b9d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_image_sets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("chat_id", sa.String(length=36), nullable=False),
        sa.Column("dataset_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("recipe", sa.JSON(), nullable=False),
        sa.Column("privacy_categories", sa.JSON(), nullable=False),
        sa.Column("member_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chat_id"], ["chats.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["dataset_id"], ["datasets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_chat_image_sets_chat_id", "chat_image_sets", ["chat_id"])
    op.create_index("ix_chat_image_sets_dataset_id", "chat_image_sets", ["dataset_id"])

    op.create_table(
        "chat_image_set_members",
        sa.Column("set_id", sa.String(length=36), nullable=False),
        sa.Column("image_id", sa.String(length=36), nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=True),
        sa.Column("part", sa.String(length=16), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["set_id"], ["chat_image_sets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("set_id", "image_id"),
    )
    op.create_index("ix_chat_image_set_members_image", "chat_image_set_members", ["image_id"])
    op.create_index("ix_chat_image_set_members_set_rank", "chat_image_set_members", ["set_id", "rank"])
    op.create_index(
        "ix_chat_image_set_members_set_part_rank",
        "chat_image_set_members",
        ["set_id", "part", "rank"],
    )


def downgrade() -> None:
    op.drop_index("ix_chat_image_set_members_set_part_rank", table_name="chat_image_set_members")
    op.drop_index("ix_chat_image_set_members_set_rank", table_name="chat_image_set_members")
    op.drop_index("ix_chat_image_set_members_image", table_name="chat_image_set_members")
    op.drop_table("chat_image_set_members")
    op.drop_index("ix_chat_image_sets_dataset_id", table_name="chat_image_sets")
    op.drop_index("ix_chat_image_sets_chat_id", table_name="chat_image_sets")
    op.drop_table("chat_image_sets")
