"""Startup database backup + integrity check (`services/db_maintenance.py`).

The routine runs unattended on every boot and is the only copy of the database that
exists, so the two rules worth a test are the ones whose failure is silent:

- a database that fails `PRAGMA quick_check` is NOT backed up — rotating a corrupt
  copy in would age out the newest good one, turning the safety net into the thing
  that loses the data;
- rotation keeps exactly `BACKUP_KEEP` copies, oldest first;
- a run within `BACKUP_MIN_AGE_SECONDS` of the newest copy does nothing at all —
  uvicorn re-runs the lifespan on every `--reload` file save, and without the guard
  a handful of saves would rotate the whole pre-session history out.

The two tests that drive the routine repeatedly pin `BACKUP_MIN_AGE_SECONDS` to 0, or
the guard would suppress their second run and they would pass without exercising the
behaviour they name.

Nothing here goes near the live database: `settings.database_url` is pointed at a
throwaway file, which is also what proves `database_file_path()` parses the URL form
the app actually uses.
"""
import os
import sqlite3
import time

import backend.services.db_maintenance as dbm
from backend.config import settings


def _make_db(path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t (v) VALUES ('hello')")
    conn.commit()
    conn.close()


def _point_settings_at(monkeypatch, path) -> None:
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{path}")


def _backups(path):
    return sorted((path.parent / dbm.BACKUP_DIR_NAME).glob(f"{path.stem}-*.db"))


def test_database_file_path_parses_the_app_url_form(tmp_path, monkeypatch):
    db = tmp_path / "dataset_manager.db"
    _point_settings_at(monkeypatch, db)
    assert dbm.database_file_path() == db

    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///:memory:")
    assert dbm.database_file_path() is None
    monkeypatch.setattr(settings, "database_url", "postgresql://host/db")
    assert dbm.database_file_path() is None


def test_backup_is_written_and_readable(tmp_path, monkeypatch):
    db = tmp_path / "dataset_manager.db"
    _make_db(db)
    _point_settings_at(monkeypatch, db)

    dbm.run_startup_maintenance_sync()

    copies = _backups(db)
    assert len(copies) == 1
    conn = sqlite3.connect(str(copies[0]))
    try:
        assert conn.execute("SELECT v FROM t").fetchone()[0] == "hello"
    finally:
        conn.close()


def test_rotation_keeps_only_the_newest_copies(tmp_path, monkeypatch):
    db = tmp_path / "dataset_manager.db"
    _make_db(db)
    _point_settings_at(monkeypatch, db)
    monkeypatch.setattr(dbm, "BACKUP_MIN_AGE_SECONDS", 0)  # else runs 2..n are skipped

    for _ in range(dbm.BACKUP_KEEP + 3):
        dbm.run_startup_maintenance_sync()

    copies = _backups(db)
    assert len(copies) == dbm.BACKUP_KEEP
    # Filenames sort chronologically, so the survivors are the tail of the sequence.
    assert copies == sorted(copies)


def test_a_corrupt_database_is_not_backed_up(tmp_path, monkeypatch):
    db = tmp_path / "dataset_manager.db"
    _make_db(db)
    _point_settings_at(monkeypatch, db)
    # Off, so the second run is refused by quick_check — the rule under test — rather
    # than short-circuited by the age guard before it ever gets there.
    monkeypatch.setattr(dbm, "BACKUP_MIN_AGE_SECONDS", 0)

    dbm.run_startup_maintenance_sync()
    good = _backups(db)
    assert len(good) == 1

    db.write_bytes(b"this is not a database" * 100)
    dbm.run_startup_maintenance_sync()

    # The good copy survives and no second one joined it.
    assert _backups(db) == good


def test_a_recent_backup_suppresses_the_next_run(tmp_path, monkeypatch):
    """The hot-reload case: two boots inside the window leave one copy, not two."""
    db = tmp_path / "dataset_manager.db"
    _make_db(db)
    _point_settings_at(monkeypatch, db)

    dbm.run_startup_maintenance_sync()
    first = _backups(db)
    assert len(first) == 1

    dbm.run_startup_maintenance_sync()
    assert _backups(db) == first


def test_a_backup_older_than_the_window_is_refreshed(tmp_path, monkeypatch):
    """...but the guard is an age check, not a once-per-process latch."""
    db = tmp_path / "dataset_manager.db"
    _make_db(db)
    _point_settings_at(monkeypatch, db)

    dbm.run_startup_maintenance_sync()
    copies = _backups(db)
    assert len(copies) == 1

    # Backdate just past the window rather than sleeping through it.
    stale = time.time() - dbm.BACKUP_MIN_AGE_SECONDS - 60
    os.utime(copies[0], (stale, stale))

    dbm.run_startup_maintenance_sync()
    assert len(_backups(db)) == 2


def test_a_future_dated_backup_does_not_wedge_the_guard(tmp_path, monkeypatch):
    """Clock skew must fail towards an extra copy, never a permanently skipped one."""
    db = tmp_path / "dataset_manager.db"
    _make_db(db)
    _point_settings_at(monkeypatch, db)

    dbm.run_startup_maintenance_sync()
    copies = _backups(db)
    ahead = time.time() + 86_400
    os.utime(copies[0], (ahead, ahead))

    dbm.run_startup_maintenance_sync()
    assert len(_backups(db)) == 2


def test_missing_database_file_is_not_an_error(tmp_path, monkeypatch):
    db = tmp_path / "never-created.db"
    _point_settings_at(monkeypatch, db)
    dbm.run_startup_maintenance_sync()
    assert not (tmp_path / dbm.BACKUP_DIR_NAME).exists()


# -- backup_before_migration_sync --------------------------------------------

def _make_versioned_db(path, rev: str | None) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t (v) VALUES ('before')")
    if rev is not None:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute("INSERT INTO alembic_version (version_num) VALUES (?)", (rev,))
    conn.commit()
    conn.close()


def test_pre_migration_backup_runs_when_revisions_are_pending(tmp_path):
    db = tmp_path / "dataset_manager.db"
    _make_versioned_db(db, "rev_old")
    url = f"sqlite:///{db}"

    backup = dbm.backup_before_migration_sync(url, ["rev_new"], cmd_name="upgrade")
    assert backup == tmp_path / dbm.BACKUP_DIR_NAME / "dataset_manager.pre-migration-rev_old.db"
    assert backup.is_file()
    conn = sqlite3.connect(str(backup))
    try:
        assert conn.execute("SELECT v FROM t").fetchone()[0] == "before"
    finally:
        conn.close()


def test_pre_migration_backup_survives_failed_multi_step_and_single_step_retries(tmp_path):
    """Retrying a failed migration must never overwrite the original pre-migration copy."""
    db = tmp_path / "dataset_manager.db"
    _make_versioned_db(db, "rev_orig")
    url = f"sqlite:///{db}"

    # Attempt 1: backs up clean rev_orig state
    first = dbm.backup_before_migration_sync(url, ["rev_step2"], cmd_name="upgrade")
    assert first == tmp_path / dbm.BACKUP_DIR_NAME / "dataset_manager.pre-migration-rev_orig.db"

    # Simulate partial step 1 DDL committed and alembic_version advanced before step 2 failed
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE partial_step1 (id INTEGER PRIMARY KEY)")
    conn.execute("UPDATE alembic_version SET version_num = 'rev_step1'")
    conn.commit()
    conn.close()

    # Attempt 2 (multi-step retry): preserves rev_orig backup untouched
    second = dbm.backup_before_migration_sync(url, ["rev_step2"], cmd_name="upgrade")
    assert second == first
    assert list((tmp_path / dbm.BACKUP_DIR_NAME).glob("dataset_manager.pre-migration-*.db")) == [first]

    conn = sqlite3.connect(str(first))
    try:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "rev_orig"
        has_partial = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='partial_step1'"
        ).fetchone()
        assert has_partial is None
    finally:
        conn.close()

    # Single-step partial DDL (alembic_version unchanged, schema mutated): also preserved
    db2 = tmp_path / "single.db"
    _make_versioned_db(db2, "rev_a")
    url2 = f"sqlite:///{db2}"
    orig2 = dbm.backup_before_migration_sync(url2, ["rev_b"], cmd_name="upgrade")
    conn = sqlite3.connect(str(db2))
    conn.execute("CREATE TABLE half_ddl (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    retry2 = dbm.backup_before_migration_sync(url2, ["rev_b"], cmd_name="upgrade")
    assert retry2 == orig2
    conn = sqlite3.connect(str(orig2))
    try:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='half_ddl'"
        ).fetchone() is None
    finally:
        conn.close()


def test_pre_migration_backup_clears_sentinel_on_success_and_prunes_old_copies(tmp_path):
    db = tmp_path / "dataset_manager.db"
    _make_versioned_db(db, "rev_0")
    url = f"sqlite:///{db}"

    # Simulate PRE_MIGRATION_BACKUP_KEEP + 2 successful upgrades across releases
    written = []
    for idx in range(dbm.PRE_MIGRATION_BACKUP_KEEP + 2):
        cur_rev = f"rev_{idx}"
        next_rev = f"rev_{idx + 1}"
        conn = sqlite3.connect(str(db))
        conn.execute("UPDATE alembic_version SET version_num = ?", (cur_rev,))
        conn.commit()
        conn.close()

        bak = dbm.backup_before_migration_sync(url, [next_rev], cmd_name="upgrade")
        assert bak is not None
        # Ensure deterministic distinct mtimes for pruning order
        stamp = time.time() - 100 + idx
        os.utime(bak, (stamp, stamp))
        written.append(bak)
        dbm.clear_migration_sentinel_sync(url)

    remaining = sorted((tmp_path / dbm.BACKUP_DIR_NAME).glob("dataset_manager.pre-migration-*.db"))
    assert len(remaining) == dbm.PRE_MIGRATION_BACKUP_KEEP
    assert written[-1] in remaining
    assert written[0] not in remaining


def test_pre_migration_backup_takes_fresh_copy_when_target_heads_change(tmp_path):
    db = tmp_path / "dataset_manager.db"
    _make_versioned_db(db, "rev_0")
    url = f"sqlite:///{db}"

    first = dbm.backup_before_migration_sync(url, ["rev_1"], cmd_name="upgrade")
    assert first is not None
    # User switches to a newer release targeting rev_2 while DB is at rev_1
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE alembic_version SET version_num = 'rev_1'")
    conn.commit()
    conn.close()
    second = dbm.backup_before_migration_sync(url, ["rev_2"], cmd_name="upgrade")
    assert second == tmp_path / dbm.BACKUP_DIR_NAME / "dataset_manager.pre-migration-rev_1.db"
    assert first.is_file() and second.is_file()


def test_pre_migration_backup_skips_when_already_at_head_or_unversioned_or_readonly(tmp_path):
    db = tmp_path / "dataset_manager.db"
    _make_versioned_db(db, "rev_head")
    url = f"sqlite:///{db}"

    # Already at head
    assert dbm.backup_before_migration_sync(url, ["rev_head"], cmd_name="upgrade") is None
    # Read-only / revision commands skip even when behind head
    for cmd in ("current", "heads", "history", "revision"):
        assert dbm.backup_before_migration_sync(url, ["rev_next"], cmd_name=cmd) is None

    # Brand-new DB without alembic_version table skips
    fresh = tmp_path / "fresh.db"
    _make_versioned_db(fresh, None)
    assert dbm.backup_before_migration_sync(f"sqlite:///{fresh}", ["rev_head"], cmd_name="upgrade") is None

    # Missing or in-memory DB skips
    assert dbm.backup_before_migration_sync(f"sqlite:///{tmp_path / 'none.db'}", ["rev_head"]) is None
    assert dbm.backup_before_migration_sync("sqlite:///:memory:", ["rev_head"]) is None
    assert not (tmp_path / dbm.BACKUP_DIR_NAME).exists()


def test_pre_migration_backup_raises_on_corrupt_database(tmp_path, monkeypatch):
    import pytest

    db = tmp_path / "dataset_manager.db"
    _make_versioned_db(db, "rev_old")
    monkeypatch.setattr(dbm, "_quick_check", lambda _p: False)

    with pytest.raises(sqlite3.DatabaseError):
        dbm.backup_before_migration_sync(f"sqlite:///{db}", ["rev_new"], cmd_name="upgrade")
    assert not list((tmp_path / dbm.BACKUP_DIR_NAME).glob("dataset_manager.pre-migration-*.db")) if (tmp_path / dbm.BACKUP_DIR_NAME).exists() else True
