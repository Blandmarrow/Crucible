"""Backfill quality_flags.has_negations on existing prose captions.

Revision ID: c2e8a5d1f4b9
Revises: a4d7e2b9c5f1
Create Date: 2027-01-01

Data-only migration (zero schema changes): scans existing captioned rows in
batches across both ``images`` and ``version_image_states``, runs
``has_negations(caption_text)`` (prose-only, skipping tag-style captions), and
sets ``quality_flags["has_negations"] = True`` on matching rows. Backfilling
``version_image_states`` keeps pre-upgrade snapshots in sync so exports are not
falsely marked dirty, snapshot diffs stay clean, and restoring an older snapshot
does not drop the flag. Non-matching rows are left untouched. ``downgrade()``
removes ``has_negations`` from ``quality_flags`` via SQLite ``json_remove`` on
both tables.

``alembic`` and ``sqlalchemy`` are imported inside the functions so CI's
alembic-free pytest install can import and exercise this migration directly.
"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "c2e8a5d1f4b9"
down_revision: str | Sequence[str] | None = "a4d7e2b9c5f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH_SIZE = 1000
_TABLES = ("images", "version_image_states")


def _table_exists(conn, sa, table_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": table_name},
        ).scalar()
    )


def _backfill_table(conn, sa, table_name: str, has_negations) -> None:
    import json

    last_rowid = 0
    while True:
        rows = conn.execute(
            sa.text(
                f"SELECT rowid, id, caption_text, quality_flags "
                f"FROM {table_name} "
                "WHERE rowid > :last_rowid AND caption_text != '' "
                "ORDER BY rowid LIMIT :limit"
            ),
            {"last_rowid": last_rowid, "limit": _BATCH_SIZE},
        ).all()
        if not rows:
            break
        last_rowid = rows[-1][0]
        updates: list[dict[str, str]] = []
        for _rowid, row_id, caption_text, raw_flags in rows:
            if not caption_text or not has_negations(caption_text):
                continue
            if isinstance(raw_flags, dict):
                flags = dict(raw_flags)
            elif isinstance(raw_flags, str) and raw_flags.strip():
                try:
                    parsed = json.loads(raw_flags)
                    flags = dict(parsed) if isinstance(parsed, dict) else {}
                except ValueError:
                    flags = {}
            else:
                flags = {}
            if flags.get("has_negations") is not True:
                flags["has_negations"] = True
                updates.append({"id": row_id, "flags": json.dumps(flags)})
        if updates:
            conn.execute(
                sa.text(f"UPDATE {table_name} SET quality_flags = :flags WHERE id = :id"),
                updates,
            )


def upgrade() -> None:
    import sqlalchemy as sa
    from alembic import op

    from backend.services.caption_hygiene import has_negations

    conn = op.get_bind()
    for table_name in _TABLES:
        if _table_exists(conn, sa, table_name):
            _backfill_table(conn, sa, table_name, has_negations)


def downgrade() -> None:
    import sqlalchemy as sa
    from alembic import op

    conn = op.get_bind()
    for table_name in _TABLES:
        if _table_exists(conn, sa, table_name):
            conn.execute(
                sa.text(
                    f"UPDATE {table_name} "
                    "SET quality_flags = json_remove(quality_flags, '$.has_negations') "
                    "WHERE json_extract(quality_flags, '$.has_negations') IS NOT NULL"
                )
            )
