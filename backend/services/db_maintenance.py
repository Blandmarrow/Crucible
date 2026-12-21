"""Startup database maintenance: integrity check, then a rotating backup.

The whole app is one SQLite file. Nothing else in the stack notices when it starts
to rot, and there is no copy of it anywhere — a corrupted page or a mistaken bulk
operation loses every caption, score and version snapshot in the install.

This runs once per boot, in a thread, off the startup path (see
`backend.main._startup_db_maintenance`), and is never fatal: a failure here logs and
leaves the app running.

Order matters. `PRAGMA quick_check` runs first and a failure **skips the backup** —
rotating a corrupt copy in would push the newest good backup one slot closer to
deletion, which is the opposite of what a backup is for. The copy itself goes
through sqlite3's backup API rather than a file copy, because the live database has
a WAL sidecar: copying the `.db` alone captures a torn state.
"""

import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from backend.config import settings

logger = logging.getLogger(__name__)

# How many timestamped copies to keep. Small on purpose — each is a full copy of
# the database, sitting on the same volume as the original.
BACKUP_KEEP = 5
PRE_MIGRATION_BACKUP_KEEP = 5
BACKUP_DIR_NAME = "backups"
_MIGRATION_SENTINEL_SUFFIX = ".migration-in-progress.json"

# Skip the whole run when a backup this recent already exists. `manage.sh dev` runs
# uvicorn with --reload, and uvicorn re-runs the lifespan on every reload, so without
# this a backend file save would integrity-check and copy the entire database — and
# five saves would flush every pre-session backup out of a BACKUP_KEEP-slot rotation,
# discarding the history exactly when the work has gone wrong. The restart button
# (see docs/dev/http-edge.md § Server control endpoints) has the same shape, slower.
BACKUP_MIN_AGE_SECONDS = 15 * 60


def database_file_path(db_url: str | None = None) -> Path | None:
    """The filesystem path behind `db_url` (default `settings.database_url`), or None.

    Returns None for a non-SQLite URL and for `:memory:` — both mean "nothing to
    back up" rather than an error.
    """
    url = str(settings.database_url if db_url is None else db_url)
    if not url.startswith("sqlite"):
        return None
    _, sep, tail = url.partition(":///")
    if not sep or not tail or tail.startswith(":memory:"):
        return None
    return Path(tail)


def _newest_backup_age(path: Path) -> float | None:
    """Seconds since the newest existing backup was written, or None when there is none.

    Read from mtime, not the filename stamp: the question is whether a copy was taken
    recently, which is about when the file landed rather than what it is called.
    """
    backup_dir = path.parent / BACKUP_DIR_NAME
    try:
        mtimes = [p.stat().st_mtime for p in backup_dir.glob(f"{path.stem}-*.db")]
    except OSError:
        return None  # unreadable backup dir is not a reason to skip the backup
    if not mtimes:
        return None
    return time.time() - max(mtimes)


def _quick_check(path: Path) -> bool:
    """Run `PRAGMA quick_check`. True when the database reports 'ok'.

    A file too damaged to open at all raises instead of reporting problems; that is
    the same answer for our purposes — do not back it up.
    """
    try:
        conn = sqlite3.connect(str(path), timeout=5.0)
        try:
            rows = conn.execute("PRAGMA quick_check").fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        logger.warning("Database at %s could not be integrity-checked (%s); skipping backup", path, exc)
        return False
    problems = [r[0] for r in rows if r and r[0] != "ok"]
    if problems:
        logger.warning(
            "Database integrity check FAILED for %s (%d problem(s)); skipping backup. First: %s",
            path, len(problems), problems[0],
        )
        return False
    return True


def _write_backup(path: Path) -> Path:
    """Copy the live database into `<db dir>/backups/<stem>-<timestamp>.db`."""
    backup_dir = path.parent / BACKUP_DIR_NAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    # Rotation orders copies by filename, so the name has to sort chronologically
    # and never collide: milliseconds (two boots inside one second is a Restart
    # click away) plus an always-present counter. The counter is not conditional on
    # purpose — a bare `-{stamp}.db` would sort *after* its own `-{stamp}-001.db`,
    # since '-' precedes '.', and rotation would then delete the newest copy.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    n = 0
    dest = backup_dir / f"{path.stem}-{stamp}-{n:03d}.db"
    while dest.exists():
        n += 1
        dest = backup_dir / f"{path.stem}-{stamp}-{n:03d}.db"
    _copy_database(path, dest)
    return dest


def _copy_database(path: Path, dest: Path) -> None:
    """Copy the live database to `dest` with SQLite's online backup API."""
    src = sqlite3.connect(str(path), timeout=30.0)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _prune_backups(path: Path, keep: int = BACKUP_KEEP) -> int:
    """Delete all but the newest `keep` backups. Returns the number removed.

    Sorted by filename, not mtime: the name carries a zero-padded timestamp, so it
    sorts chronologically and stays correct if a copy is moved around.
    """
    backup_dir = path.parent / BACKUP_DIR_NAME
    existing = sorted(backup_dir.glob(f"{path.stem}-*.db"))
    removed = 0
    for old in existing[:-keep] if keep > 0 else existing:
        try:
            old.unlink()
            removed += 1
        except OSError:
            logger.warning("Could not remove old database backup %s", old, exc_info=True)
    return removed


def write_named_backup_sync(tag: str, db_path: Path | None = None) -> Path:
    """Integrity-check the database, then copy it to `<db dir>/backups/<stem>.pre-<tag>.db`.

    For a startup or migration step about to rewrite rows or schema
    (`services/root_spelling.py`, `services/root_relocation.py`, `alembic/env.py`),
    which wants a copy from *before* its change whatever the newest rotating copy's
    age. Deliberately **outside the rotation**: the name does not match the
    `<stem>-*.db` glob that `_prune_backups` and `_newest_backup_age` read, so a
    step that fails and retries at every boot (or every `--reload`) overwrites its
    one copy instead of flushing the pre-session backups out of `BACKUP_KEEP`, and
    never postpones the next `quick_check`. Written to a temp name and swapped in,
    so an interrupted copy never replaces a good one.

    Raises when there is no database file, when `quick_check` fails (a corrupt
    database is not copied, and its owner should not proceed), or when the copy
    does — so the caller can decline to go ahead. Synchronous — call in an executor.
    """
    path = database_file_path() if db_path is None else db_path
    if path is None or not path.exists():
        ref = str(db_path) if db_path is not None else settings.database_url
        raise FileNotFoundError(f"No database file to back up ({ref})")
    if not _quick_check(path):
        raise sqlite3.DatabaseError(f"Integrity check failed for {path}; not backing it up")
    backup_dir = path.parent / BACKUP_DIR_NAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"{path.stem}.pre-{tag}.db"
    tmp = dest.with_name(dest.name + ".tmp")
    # A leftover temp from an earlier failed copy is not a database, and copying
    # into it would fail at every boot; clear it first and after any failure.
    tmp.unlink(missing_ok=True)
    try:
        _copy_database(path, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return dest


_MIGRATION_BACKUP_SKIP_CMDS = frozenset({
    "branches",
    "check",
    "current",
    "edit",
    "heads",
    "history",
    "init",
    "list_templates",
    "merge",
    "revision",
    "show",
    "stamp",
})


def _sanitize_rev_tag(revs: set[str]) -> str:
    raw = "_".join(sorted(revs))
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")
    return (cleaned or "unknown")[:48]


def _migration_sentinel_path(db_path: Path) -> Path:
    return db_path.parent / BACKUP_DIR_NAME / f"{db_path.stem}{_MIGRATION_SENTINEL_SUFFIX}"


def _read_migration_sentinel(db_path: Path) -> dict | None:
    sentinel = _migration_sentinel_path(db_path)
    if not sentinel.is_file():
        return None
    try:
        data = json.loads(sentinel.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_migration_sentinel(
    db_path: Path,
    backup_name: str,
    source_revs: set[str],
    target_heads: Sequence[str],
) -> None:
    sentinel = _migration_sentinel_path(db_path)
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "backup_name": backup_name,
            "source_revs": sorted(source_revs),
            "target_heads": sorted(target_heads),
        },
        indent=2,
    )
    tmp = sentinel.with_name(sentinel.name + ".tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, sentinel)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def clear_migration_sentinel_sync(db_url: str | None = None) -> None:
    """Clear the unfinished-migration marker after migrations complete or the app boots cleanly."""
    path = database_file_path(db_url)
    if path is None:
        return
    try:
        _migration_sentinel_path(path).unlink(missing_ok=True)
    except OSError:
        logger.debug("Could not clear migration sentinel for %s", path, exc_info=True)


def _prune_pre_migration_backups(
    path: Path,
    keep: int = PRE_MIGRATION_BACKUP_KEEP,
    protected: Path | None = None,
) -> int:
    """Keep at most `keep` `<stem>.pre-migration-*.db` files, never pruning `protected`."""
    backup_dir = path.parent / BACKUP_DIR_NAME
    existing = list(backup_dir.glob(f"{path.stem}.pre-migration-*.db"))
    if keep <= 0 or len(existing) <= keep:
        return 0
    existing.sort(key=lambda p: (p.stat().st_mtime, p.name))
    to_remove = len(existing) - keep
    removed = 0
    for cand in existing:
        if removed >= to_remove:
            break
        if protected is not None and cand == protected:
            continue
        try:
            cand.unlink()
            removed += 1
        except OSError:
            logger.warning("Could not remove old pre-migration backup %s", cand, exc_info=True)
    return removed


def backup_before_migration_sync(
    db_url: str,
    target_heads: Sequence[str],
    *,
    cmd_name: str | None = None,
) -> Path | None:
    """Take `backups/<stem>.pre-migration-<rev>.db` before Alembic mutates an existing DB.

    Returns the backup path when a backup was taken (or preserved from an
    unfinished retry of the same target heads), or None when there is nothing to
    protect (non-SQLite/`:memory:`, missing/empty DB file, brand-new DB without
    an `alembic_version` row, read-only Alembic command, or an upgrade whose DB
    is already at `target_heads`).

    Because SQLite uses non-transactional DDL, a failed multi-step (or partial
    single-step) migration leaves earlier changes committed. While the
    unfinished-migration sentinel matches `target_heads` and its backup file
    still exists, retries keep that original pre-migration copy intact instead of
    overwriting it with a half-migrated state.

    Raises if the database fails `PRAGMA quick_check` or the backup cannot be
    written — refusing to run schema changes against a corrupt or unprotected DB.
    """
    if cmd_name in _MIGRATION_BACKUP_SKIP_CMDS:
        return None
    path = database_file_path(db_url)
    if path is None or not path.is_file():
        return None
    try:
        if path.stat().st_size == 0:
            return None
    except OSError:
        return None

    conn = sqlite3.connect(str(path), timeout=5.0)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
        ).fetchone()
        if not has_table:
            return None
        current_revs = {
            row[0]
            for row in conn.execute("SELECT version_num FROM alembic_version").fetchall()
            if row and row[0]
        }
    finally:
        conn.close()

    if not current_revs:
        return None
    is_upgrade = cmd_name is None or cmd_name == "upgrade"
    if is_upgrade and target_heads and current_revs == set(target_heads):
        return None

    if is_upgrade and target_heads:
        sentinel = _read_migration_sentinel(path)
        if sentinel is not None:
            prev_heads = sentinel.get("target_heads")
            prev_name = sentinel.get("backup_name")
            if (
                isinstance(prev_heads, list)
                and prev_heads == sorted(target_heads)
                and isinstance(prev_name, str)
                and prev_name
            ):
                preserved = path.parent / BACKUP_DIR_NAME / prev_name
                if preserved.is_file():
                    if not _quick_check(path):
                        raise sqlite3.DatabaseError(f"Integrity check failed for {path}; refusing migration")
                    logger.warning(
                        "Keeping existing pre-migration backup from unfinished migration: %s",
                        preserved,
                    )
                    return preserved

    rev_tag = _sanitize_rev_tag(current_revs)
    dest = write_named_backup_sync(f"migration-{rev_tag}", db_path=path)
    if is_upgrade and target_heads:
        _write_migration_sentinel(path, dest.name, current_revs, target_heads)
    _prune_pre_migration_backups(path, keep=PRE_MIGRATION_BACKUP_KEEP, protected=dest)
    return dest


def run_startup_maintenance_sync() -> None:
    """Integrity-check and back up the database. Synchronous — call in an executor."""
    path = database_file_path()
    if path is None:
        return
    if not path.exists():
        logger.debug("No database file at %s yet; skipping startup maintenance", path)
        return
    # Reaching server startup means migrations are no longer mid-flight (or the user
    # rolled back to an older version); drop any stale unfinished-migration sentinel.
    clear_migration_sentinel_sync()

    # Before the integrity check, not after: quick_check is a full page scan and is most
    # of the per-reload cost this guard exists to avoid. A negative age means a copy is
    # stamped in the future (clock skew), so fall through and back up — the safe way to
    # be wrong is an extra copy, not a permanently skipped one.
    age = _newest_backup_age(path)
    if age is not None and 0 <= age < BACKUP_MIN_AGE_SECONDS:
        logger.debug(
            "Database backup skipped: newest copy is %.1f min old (minimum age %.0f min)",
            age / 60, BACKUP_MIN_AGE_SECONDS / 60,
        )
        return

    started = time.monotonic()
    try:
        if not _quick_check(path):
            return
        dest = _write_backup(path)
        size_mb = dest.stat().st_size / 2 ** 20  # before pruning — with keep=0 dest itself goes
        removed = _prune_backups(path)
    except (sqlite3.Error, OSError):
        logger.warning("Startup database backup failed for %s", path, exc_info=True)
        return

    logger.info(
        "Database backup written: %s (%.1f MB) in %.1fs%s",
        dest, size_mb, time.monotonic() - started,
        f", pruned {removed} old backup(s)" if removed else "",
    )
