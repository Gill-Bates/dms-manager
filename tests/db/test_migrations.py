#!/usr/bin/env python3
#
# tests/db/test_migrations.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Migrations (backup before, abort with the migration name) and the append-only tables."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from app.db.sqlite.connection import Database
from app.db.sqlite.migrations import (
    MIGRATIONS,
    PRE_BASELINE_LEDGER_NAMES,
    SCHEMA_VERSION,
    Migration,
    MigrationError,
    current_version,
    migrate,
)
from app.db.sqlite.schema import APPEND_ONLY_TABLES
from app.security.crypto import EncryptionKey, KeyRing, generate_key_text
from app.services import backup as backup_module
from app.services.backup import ARTIFACT_SUFFIX, BackupConfig, BackupError, BackupService, read_header

FIRST = Migration(1, "create_notes", "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);")
SECOND = Migration(2, "add_title", "ALTER TABLE notes ADD COLUMN title TEXT;")
BROKEN = Migration(2, "broken_step", "CREATE TABLE half_done (x INTEGER);\nINSERT INTO missing_table VALUES (1);")
MARKER = "marker-value-that-must-not-appear-in-a-backup-file"


def _tables(database: Database) -> set[str]:
    return {row["name"] for row in database.query_all("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_fresh_database_gets_the_current_schema(raw_database: Database, backup_service: BackupService) -> None:
    report = migrate(raw_database, backup_service)
    assert report.applied == tuple(m.label for m in MIGRATIONS)
    assert report.backup is None  # nothing to back up before the first schema
    assert SCHEMA_VERSION == 1
    assert [(row["version"], row["name"]) for row in raw_database.query_all("SELECT * FROM schema_migrations")] == [
        (1, "baseline")
    ]
    assert current_version(raw_database) == SCHEMA_VERSION
    assert {
        "app_users",
        "audit_log",
        "desired_state_snapshots",
        "metric_samples",
        "user_theme_preferences",
    } <= _tables(raw_database)
    user_columns = {row["name"] for row in raw_database.query_all("PRAGMA table_info(app_users)")}
    assert "must_change_password" in user_columns
    assert migrate(raw_database, backup_service).applied == ()


def test_upgrade_keeps_existing_data_and_database_integrity(
    raw_database: Database, backup_service: BackupService
) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    raw_database.execute("INSERT INTO notes (body) VALUES (?)", (MARKER,))

    report = migrate(raw_database, backup_service, (FIRST, SECOND))

    assert report.applied == (SECOND.label,)
    assert raw_database.query_one("SELECT body FROM notes")["body"] == MARKER
    assert raw_database.query_all("PRAGMA foreign_key_check") == []
    assert raw_database.query_one("PRAGMA integrity_check")[0] == "ok"


def test_encrypted_backup_is_written_before_a_pending_migration(
    raw_database: Database, backup_service: BackupService
) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    raw_database.execute("INSERT INTO notes (body) VALUES (?)", (MARKER,))

    report = migrate(raw_database, backup_service, (FIRST, SECOND))

    assert report.applied == (SECOND.label,)
    assert report.backup is not None
    assert report.backup.name.endswith(ARTIFACT_SUFFIX)
    assert read_header(report.backup)["schema_version"] == 1
    assert backup_service.verify_checksum(report.backup)
    assert MARKER.encode() not in report.backup.read_bytes()
    assert raw_database.query_one("SELECT title FROM notes") is not None


def test_the_pre_migration_backup_restores_the_data_and_the_version_before_the_migration(
    raw_database: Database,
    backup_service: BackupService,
    keyring: KeyRing,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    raw_database.execute("INSERT INTO notes (body) VALUES (?)", (MARKER,))
    report = migrate(raw_database, backup_service, (FIRST, SECOND))
    # A restore accepts only the shipped baseline, so the synthetic history stands in for it.
    monkeypatch.setattr(backup_module, "MIGRATIONS", (FIRST,))
    monkeypatch.setattr(backup_module, "SCHEMA_VERSION", FIRST.version)
    assert report.backup is not None
    assert current_version(raw_database) == SECOND.version

    isolated = Database(tmp_path / "isolated.db")
    try:
        migrate(isolated, backup_service, (FIRST,))
        (tmp_path / "isolated-backups").mkdir()
        isolated_service = BackupService(
            isolated, BackupConfig(tmp_path / "isolated-backups", keyring, app_version="0.1.0")
        )
        isolated_service.restore_management_backup(report.backup)
        assert current_version(isolated) == FIRST.version
        assert [row["body"] for row in isolated.query_all("SELECT body FROM notes")] == [MARKER]
        assert "title" not in {row["name"] for row in isolated.query_all("PRAGMA table_info(notes)")}
    finally:
        isolated.close()


def test_failing_migration_aborts_with_its_name_and_changes_nothing(
    raw_database: Database, backup_service: BackupService
) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    raw_database.execute("INSERT INTO notes (body) VALUES (?)", (MARKER,))

    with pytest.raises(MigrationError, match=BROKEN.label) as caught:
        migrate(raw_database, backup_service, (FIRST, BROKEN))

    assert caught.value.migration == BROKEN.label
    assert current_version(raw_database) == 1
    assert "half_done" not in _tables(raw_database)
    row = raw_database.query_one("SELECT body FROM notes")
    assert row is not None
    assert row["body"] == MARKER


def test_missing_key_aborts_before_any_migration(raw_database: Database, backup_dir: Path) -> None:
    without_key = BackupService(raw_database, BackupConfig(backup_dir, None, app_version="0.1.0"))

    with pytest.raises(MigrationError, match="no backup"):
        migrate(raw_database, without_key)

    assert current_version(raw_database) == 0
    assert "schema_migrations" not in _tables(raw_database)
    assert not list(backup_dir.glob(f"*{ARTIFACT_SUFFIX}")) if backup_dir.exists() else True


def test_unusable_backup_aborts_a_migration_of_existing_data(
    raw_database: Database, backup_service: BackupService, backup_dir: Path
) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    without_key = BackupService(raw_database, BackupConfig(backup_dir, None, app_version="0.1.0"))

    with pytest.raises(MigrationError, match=SECOND.label):
        migrate(raw_database, without_key, (FIRST, SECOND))

    assert current_version(raw_database) == 1


def test_database_newer_than_the_application_is_refused(raw_database: Database, backup_service: BackupService) -> None:
    migrate(raw_database, backup_service, (FIRST, SECOND))

    with pytest.raises(MigrationError, match="newer"):
        migrate(raw_database, backup_service, (FIRST,))


def test_changed_applied_migration_is_detected(raw_database: Database, backup_service: BackupService) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    altered = Migration(1, "create_notes", "CREATE TABLE notes (id INTEGER PRIMARY KEY);")

    with pytest.raises(MigrationError, match="differs"):
        migrate(raw_database, backup_service, (altered, SECOND))


def test_foreign_database_without_ledger_is_refused(raw_database: Database, backup_service: BackupService) -> None:
    raw_database.execute("CREATE TABLE stranger (x INTEGER)")

    with pytest.raises(MigrationError, match="ledger"):
        migrate(raw_database, backup_service)


def test_other_key_cannot_open_the_pre_migration_backup(
    raw_database: Database, backup_service: BackupService, backup_dir: Path
) -> None:
    migrate(raw_database, backup_service, (FIRST,))
    report = migrate(raw_database, backup_service, (FIRST, SECOND))
    assert report.backup is not None
    stranger = BackupService(
        raw_database,
        BackupConfig(backup_dir, KeyRing(EncryptionKey.from_text(generate_key_text())), app_version="0.1.0"),
    )

    with pytest.raises(BackupError) as caught:
        stranger.restore_management_backup(report.backup)

    assert caught.value.code == "unknown_key"


# One text column per table that the UPDATE attempt targets; fixed statements keep SQL out of f-strings.
_UPDATES = {
    "audit_log": "UPDATE audit_log SET actor = 'changed'",
    "execution_journals": "UPDATE execution_journals SET step = 'changed'",
    "desired_state_snapshots": "UPDATE desired_state_snapshots SET actor = 'changed'",
}
_DELETES = {
    "audit_log": "DELETE FROM audit_log",
    "execution_journals": "DELETE FROM execution_journals",
    "desired_state_snapshots": "DELETE FROM desired_state_snapshots",
}
_COUNTS = {
    "audit_log": "SELECT COUNT(*) AS n FROM audit_log",
    "execution_journals": "SELECT COUNT(*) AS n FROM execution_journals",
    "desired_state_snapshots": "SELECT COUNT(*) AS n FROM desired_state_snapshots",
}


def test_every_append_only_table_is_covered() -> None:
    assert set(APPEND_ONLY_TABLES) == set(_UPDATES) == set(_DELETES) == set(_COUNTS)


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
def test_append_only_tables_reject_update_and_delete(database: Database, table: str) -> None:
    _insert_sample_row(database, table)

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        database.execute(_UPDATES[table])
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        database.execute(_DELETES[table])
    row = database.query_one(_COUNTS[table])
    assert row is not None
    assert row["n"] == 1


def test_metric_samples_has_no_address_or_content_column(database: Database) -> None:
    columns = {row["name"] for row in database.query_all("PRAGMA table_info(metric_samples)")}
    assert columns == {"metric", "bucket_ts", "raw_counter", "value", "gap", "gap_reason", "source"}


def _insert_sample_row(database: Database, table: str) -> None:
    now = "2026-01-01T00:00:00+00:00"
    statements = {
        "audit_log": (
            "INSERT INTO audit_log (ts_utc, actor, action, result) VALUES (?, 'admin', 'login', 'ok')",
            (now,),
        ),
        "execution_journals": (
            (
                "INSERT INTO execution_journals (journal_id, change_set_id, step, ts, operation, result) "
                "VALUES ('j1', 1, 'Execute', ?, 'op', 'ok')"
            ),
            (now,),
        ),
        "desired_state_snapshots": (
            (
                "INSERT INTO desired_state_snapshots (origin, actor, created_at, payload) "
                "VALUES ('bootstrap', 'admin', ?, '{}')"
            ),
            (now,),
        ),
    }
    if table == "execution_journals":
        database.execute(
            "INSERT INTO change_sets (creator, created_at, updated_at, status) VALUES ('admin', ?, ?, 'staged')",
            (now, now),
        )
    sql, params = statements[table]
    database.execute(sql, params)


def test_a_gap_in_the_ledger_is_detected(raw_database: Database, backup_service: BackupService) -> None:
    migrate(raw_database, backup_service, (FIRST, SECOND))
    raw_database.execute("DELETE FROM schema_migrations WHERE version = 1")

    with pytest.raises(MigrationError, match="differs"):
        migrate(raw_database, backup_service, (FIRST, SECOND))


@pytest.mark.parametrize("name", sorted(PRE_BASELINE_LEDGER_NAMES))
def test_a_pre_baseline_development_database_is_refused_and_left_unchanged(
    raw_database: Database, backup_service: BackupService, backup_dir: Path, name: str
) -> None:
    raw_database.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
        "checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    raw_database.execute("INSERT INTO schema_migrations VALUES (1, ?, 'old', 'then')", (name,))
    raw_database.execute("INSERT INTO schema_migrations VALUES (8, 'english_status_values', 'old', 'then')")

    with pytest.raises(MigrationError, match="pre-baseline development database"):
        migrate(raw_database, backup_service)

    assert [row["version"] for row in raw_database.query_all("SELECT version FROM schema_migrations")] == [1, 8]
    assert _tables(raw_database) == {"schema_migrations"}
    assert not list(backup_dir.glob(f"*{ARTIFACT_SUFFIX}")) if backup_dir.exists() else True


def test_the_baseline_cannot_be_edited_silently_once_applied(
    raw_database: Database, backup_service: BackupService
) -> None:
    migrate(raw_database, backup_service)
    raw_database.execute("UPDATE schema_migrations SET checksum = 'edited'")

    with pytest.raises(MigrationError, match="differs"):
        migrate(raw_database, backup_service)


def test_migrations_of_two_databases_on_one_file_run_one_after_the_other(
    tmp_path: Path, backup_service: BackupService
) -> None:
    first = Database(tmp_path / "shared.db")
    second = Database(tmp_path / "shared.db")
    try:
        with first.maintenance_lock():
            released = threading.Event()
            result: list[tuple[str, ...]] = []

            def run() -> None:
                result.append(migrate(second, backup_service, (FIRST,)).applied)
                released.set()

            worker = threading.Thread(target=run)
            worker.start()
            assert not released.wait(0.3)
            migrate_inside = migrate(first, backup_service, (FIRST,))
        worker.join(timeout=10)
        assert migrate_inside.applied == (FIRST.label,)
        assert result == [()]
    finally:
        first.close()
        second.close()
