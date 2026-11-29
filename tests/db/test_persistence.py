#!/usr/bin/env python3
#
# tests/db/test_persistence.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Connection settings, transactions, schema constraints and the repositories."""

from __future__ import annotations

import sqlite3
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.sqlite.connection import Database, InsecureDatabaseFileError
from app.db.sqlite.repositories import (
    ApiKeyRepository,
    AuditEvent,
    AuditLogRepository,
    CapabilityRepository,
    ChangeSetRepository,
    ConfigSnapshotRepository,
    DashboardLayoutRepository,
    DesiredStateRepository,
    ExecutionJournalRepository,
    JournalEntry,
    LoginAttemptRepository,
    MetricSample,
    MetricSampleRepository,
    SessionRepository,
    SettingsRepository,
    ThemePreferenceRepository,
    UserRepository,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PRIVATE_MODE = 0o600
OPEN_MODE = 0o644
EXPECTED_AUDIT_ROWS = 2


def _pragma(database: Database, statement: str) -> object:
    row = database.query_one(statement)
    assert row is not None
    return row[0]


def _found[T](value: T | None) -> T:
    assert value is not None
    return value


def test_connection_settings(database: Database, tmp_path: Path) -> None:
    assert _pragma(database, "PRAGMA journal_mode") == "wal"
    assert _pragma(database, "PRAGMA foreign_keys") == 1
    assert _pragma(database, "PRAGMA busy_timeout") > 0
    assert stat.S_IMODE((tmp_path / "state.db").stat().st_mode) == PRIVATE_MODE


def test_an_existing_database_file_open_to_group_or_others_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "open.db"
    path.touch()
    path.chmod(OPEN_MODE)

    with pytest.raises(InsecureDatabaseFileError, match="644"):
        Database(path)

    assert stat.S_IMODE(path.stat().st_mode) == OPEN_MODE


def test_transaction_commits_together_and_rolls_back_together(database: Database) -> None:
    settings = SettingsRepository(database)
    with pytest.raises(RuntimeError, match="boom"), database.transaction():
        settings.set("a", 1)
        settings.set("b", 2)
        raise RuntimeError("boom")
    assert settings.all() == {}

    with database.transaction():
        settings.set("a", 1)
        with pytest.raises(RuntimeError, match="inner"), database.transaction():
            settings.set("b", 2)
            raise RuntimeError("inner")
    assert settings.all() == {"a": 1}


def test_writes_from_several_threads_are_serialized(database: Database) -> None:
    settings = SettingsRepository(database)

    def work(worker: int) -> None:
        for index in range(25):
            with database.transaction():
                settings.set(f"w{worker}.{index}", index)

    threads = [threading.Thread(target=work, args=(worker,)) for worker in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(settings.all()) == 6 * 25


def test_foreign_keys_are_enforced(database: Database) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        SessionRepository(database).create("s1", user_id=999, expires_at=NOW)


def test_snapshot_origin_and_change_set_link_are_constrained(database: Database) -> None:
    snapshots = DesiredStateRepository(database)
    change_sets = ChangeSetRepository(database)

    first = snapshots.append("bootstrap", "admin", {"k": 1})
    with pytest.raises(sqlite3.IntegrityError):  # a second bootstrap
        snapshots.append("bootstrap", "admin", {})
    with pytest.raises(sqlite3.IntegrityError):  # apply without Change_Set
        snapshots.append("apply", "admin", {}, base_revision=first)
    with pytest.raises(sqlite3.IntegrityError):  # adopt with a Change_Set
        snapshots.append("adopt", "admin", {}, base_revision=first, change_set_id=change_sets.create("op", first))
    with pytest.raises(sqlite3.IntegrityError):  # unknown origin
        snapshots.append("restore", "admin", {}, base_revision=first)
    with pytest.raises(sqlite3.IntegrityError):  # non-bootstrap without base revision
        snapshots.append("adopt", "admin", {})

    change_set = change_sets.create("op", first)
    applied = snapshots.append("apply", "admin", {"k": 2}, base_revision=first, change_set_id=change_set)
    with pytest.raises(sqlite3.IntegrityError):  # exactly one snapshot per successful apply
        snapshots.append("apply", "admin", {"k": 3}, base_revision=first, change_set_id=change_set)
    adopted = snapshots.append("adopt", "admin", {"k": 4}, base_revision=applied)

    assert (first, applied, adopted) == (1, 2, 3)
    latest = snapshots.latest()
    assert latest is not None
    assert (latest["revision"], latest["origin"], latest["payload"]) == (3, "adopt", {"k": 4})
    assert _found(snapshots.get(applied))["change_set_id"] == change_set


def test_change_set_status_is_constrained_and_items_keep_values(database: Database) -> None:
    change_sets = ChangeSetRepository(database)
    with pytest.raises(sqlite3.IntegrityError):
        change_sets.create("op", None, status="invented")
    identifier = change_sets.create("op", None)
    change_sets.add_item(identifier, "mailbox.a@example.org.quota", "1G", "2G", "live_reload")
    change_sets.set_status(identifier, "in_pruefung", validation_status="ok")

    stored = change_sets.get(identifier)
    assert stored is not None
    assert (stored["status"], stored["validation_status"]) == ("in_pruefung", "ok")
    assert change_sets.items(identifier)[0]["new_value"] == "2G"
    assert [row["id"] for row in change_sets.list_all("in_pruefung")] == [identifier]


def test_users_keys_sessions_and_settings(database: Database) -> None:
    users = UserRepository(database, clock=lambda: NOW)
    identifier = users.create("Admin", "hash", "administrator")
    with pytest.raises(sqlite3.IntegrityError):  # user names are unique regardless of case
        users.create("admin", "hash", "operator")
    users.update(identifier, role="operator", active=False)
    stored = users.get_by_name("ADMIN")
    assert stored is not None
    assert (stored["role"], stored["active"]) == ("operator", 0)

    keys = ApiKeyRepository(database, clock=lambda: NOW)
    key_id = keys.create("digest", "operator", label="ci", expires_at=NOW + timedelta(days=1))
    keys.touch(key_id)
    stored_key = keys.get_by_hash("digest")
    assert stored_key is not None
    assert stored_key["last_used_at"] == NOW.isoformat()

    sessions = SessionRepository(database, clock=lambda: NOW)
    sessions.create("s1", identifier, NOW - timedelta(seconds=1))
    sessions.create("s2", identifier, NOW + timedelta(hours=1))
    assert sessions.delete_expired() == 1
    assert sessions.get("s1") is None
    users.delete(identifier)  # the remaining session follows its user
    assert sessions.get("s2") is None

    settings = SettingsRepository(database)
    settings.set("ui.theme", "dark")
    settings.set("ui.theme", "light")
    assert settings.get("ui.theme") == "light"


def test_audit_journal_snapshots_and_queries(database: Database) -> None:
    change_set = ChangeSetRepository(database).create("op", None)
    audit = AuditLogRepository(database, clock=lambda: NOW)
    audit.append(AuditEvent("admin", "apply", "ok", target="x", source_ip="192.0.2.1", change_set_id=change_set))
    audit.append(AuditEvent("op", "login", "denied"))
    assert [row["actor"] for row in audit.query(actor="admin")] == ["admin"]
    assert [row["action"] for row in audit.query(change_set_id=change_set)] == ["apply"]
    assert len(audit.query(since=NOW, until=NOW)) == EXPECTED_AUDIT_ROWS
    assert audit.query(since=NOW + timedelta(seconds=1)) == []

    journal = ExecutionJournalRepository(database)
    journal.append(JournalEntry("j1", change_set, "Execute", "write", "ok"))
    assert journal.entries(change_set)[0]["operation"] == "write"

    snapshots = ConfigSnapshotRepository(database)
    identifier = snapshots.add(change_set, "postfix-accounts.cf", b"blob", "sha", encrypted=True)
    assert _found(snapshots.get(identifier))["content_before"] == b"blob"
    assert len(snapshots.for_change_set(change_set)) == 1


def test_login_capabilities_layouts_and_metrics(database: Database) -> None:
    logins = LoginAttemptRepository(database, clock=lambda: NOW)
    logins.record("ip:192.0.2.1", success=False)
    logins.record("ip:192.0.2.1", success=True)
    assert len(logins.failure_times("ip:192.0.2.1", NOW - timedelta(minutes=1))) == 1
    assert logins.purge_before(NOW + timedelta(seconds=1)) == EXPECTED_AUDIT_ROWS

    capabilities = CapabilityRepository(database)
    capabilities.record("unbekannt", "nicht verifiziert", {"write": "gesperrt"})
    assert _found(capabilities.latest())["capabilities"] == {"write": "gesperrt"}

    user = UserRepository(database).create("u", "h", "readonly")
    layouts = DashboardLayoutRepository(database)
    layouts.save(user, 1, {"tiles": ["a"]})
    layouts.save(user, 1, {"tiles": ["b"]})
    assert _found(layouts.get(user))["layout"] == {"tiles": ["b"]}

    themes = ThemePreferenceRepository(database)
    assert themes.get(user) == "system"
    themes.save(user, "dark")
    themes.save(user, "light")
    assert themes.get(user) == "light"
    with pytest.raises(sqlite3.IntegrityError):
        themes.save(user, "blue")

    metrics = MetricSampleRepository(database)
    metrics.upsert(MetricSample("mail.received", NOW, "log", raw_counter=10, value=3))
    metrics.upsert(MetricSample("mail.received", NOW, "log", raw_counter=12, value=2))
    metrics.upsert(MetricSample("mail.received", NOW + timedelta(minutes=1), "log", gap=True, gap_reason="reset"))
    samples = metrics.range("mail.received", NOW, NOW + timedelta(minutes=5))
    assert [(s["value"], s["gap"]) for s in samples] == [(2, 0), (None, 1)]
    assert metrics.purge_before(NOW + timedelta(seconds=1)) == 1
