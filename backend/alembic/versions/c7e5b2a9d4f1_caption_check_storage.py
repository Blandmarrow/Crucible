"""the caption check's storage and the providers that may receive images (M12 5b-1)

- `images.caption_hash`: `utils.caption_hash` of `caption_text`, kept by the same ORM
  listener as `caption_token_count`. Backfilled here in Python, with no skip-on-failure
  (unlike d9f4a1c7b2e8's token count): a hash cannot fail, and a NULL hash under a
  verdict would read as stale.
- `images.caption_match_logodds` / `_verdict` / `_model` / `_hash` / `_at`: the caption
  check's verdict, NULL until a check runs. Stale is `caption_match_hash IS NOT
  caption_hash`, never a flag.
- `version_image_states.caption_match`: their snapshot mirror, one JSON dict. Nullable
  with no default and no backfill, as a6d2e8f4c1b3's `detections`: NULL is "not
  recorded", and a restore leaves the verdict alone.
- `openai_providers.send_images`: NULL follows the URL (on for a local server).
- `openai_providers.logprobs_probe`: JSON, `{model: {ok, checked_at, detail, thinking}}`,
  as bcbc83198eb1's `tools_probe`.

Nullable columns with no foreign key, so plain ADD COLUMNs; the downgrade drops them
through batch rebuilds.

Revision ID: c7e5b2a9d4f1
Revises: e3a7c5d1f9b2
Create Date: 2026-12-07

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from backend.utils import caption_hash

# revision identifiers, used by Alembic.
revision: str = "c7e5b2a9d4f1"
down_revision: str | Sequence[str] | None = "e3a7c5d1f9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IMAGE_COLUMNS = (
    ("caption_hash", sa.String(16)),
    ("caption_match_logodds", sa.Float()),
    ("caption_match_verdict", sa.String(8)),
    ("caption_match_model", sa.String(255)),
    ("caption_match_hash", sa.String(16)),
    ("caption_match_at", sa.DateTime()),
)


def upgrade() -> None:
    for name, type_ in _IMAGE_COLUMNS:
        op.add_column("images", sa.Column(name, type_, nullable=True))
    op.add_column("version_image_states", sa.Column("caption_match", sa.JSON(), nullable=True))
    op.add_column("openai_providers", sa.Column("send_images", sa.Boolean(), nullable=True))
    op.add_column("openai_providers", sa.Column("logprobs_probe", sa.JSON(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, caption_text FROM images")).fetchall()
    updates = [{"row_id": r[0], "h": caption_hash(r[1])} for r in rows]
    stmt = sa.text("UPDATE images SET caption_hash = :h WHERE id = :row_id")
    for start in range(0, len(updates), 1000):
        conn.execute(stmt, updates[start:start + 1000])


def downgrade() -> None:
    with op.batch_alter_table("openai_providers") as batch_op:
        batch_op.drop_column("logprobs_probe")
        batch_op.drop_column("send_images")
    with op.batch_alter_table("version_image_states") as batch_op:
        batch_op.drop_column("caption_match")
    with op.batch_alter_table("images") as batch_op:
        for name, _ in reversed(_IMAGE_COLUMNS):
            batch_op.drop_column(name)
