#!/usr/bin/env python3
#
# tests/audit/test_audit_log.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Audit_Log: complete entries in UTC, no secrets, atomic with the action, append-only, filtered reads."""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta

import pytest

from app.audit.service import (
    MAX_AUDIT_PAGE,
    MAX_FIELD_LENGTH,
    REDACTED,
    AuditFilter,
    AuditLog,
    AuditQueryError,
    AuditService,
    sanitize,
)
from app.auth.roles import Role
from app.auth.service import AuthOptions, AuthService
from app.db.sqlite.repositories import AuditEvent
from app.services.ports import Actor, AuditWriteError, PermissionDeniedError
from tests.auth.support import FAST_ITERATIONS, GOOD_LOGIN, IP, START, FakeClock, World, build_world
from tests.services.doubles import ADMIN, FastPasswordParameters, build_staging, fresh_database

# Values the log must never hold (Requirement 26.3); built from parts so no source file carries a real secret.
HASH = "$6$" + "saltsalt" + "$" + "h" * 40
PBKDF2 = "pbkdf2_sha256$" + "600000" + "$c2FsdHNhbHRzYWx0c2FsdA==$" + "a" * 43
API_KEY = "dmsk_" + "A1b2C3d4" * 5
PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkq\n-----END PRIVATE KEY-----"


def test_an_entry_carries_time_actor_address_action_target_change_set_and_result() -> None:
    database = fresh_database()
    clock = FakeClock()
    database.execute(
        "INSERT INTO change_sets (creator, created_at, updated_at, status) VALUES ('anna', ?, ?, 'staged')",
        (START.isoformat(), START.isoformat()),
    )
    AuditLog(database, clock).record(AuditEvent("anna", "changeset.stage", "success", "mailbox:x", IP, 1))
    [entry] = (dict(row) for row in database.query_all("SELECT * FROM audit_log"))
    assert entry["ts_utc"] == START.isoformat()
    assert entry["ts_utc"].endswith("+00:00")
    assert (entry["actor"], entry["source_ip"], entry["action"]) == ("anna", IP, "changeset.stage")
    assert (entry["target"], entry["change_set_id"], entry["result"]) == ("mailbox:x", 1, "success")


@pytest.mark.parametrize(
    "text", [HASH, PBKDF2, API_KEY, PRIVATE_KEY, f"password={GOOD_LOGIN}", f"api_key: {API_KEY}", f"x {HASH} y"]
)
def test_secrets_are_removed_from_every_text_field(text: str) -> None:
    database = fresh_database()
    AuditLog(database, FakeClock()).record(AuditEvent(f"a {text}", f"act {text}", f"res {text}", f"tgt {text}", IP))
    dump = repr([tuple(row) for row in database.query_all("SELECT * FROM audit_log")])
    for fragment in (HASH, PBKDF2, API_KEY, "MIIEvQIBADANBgkq", GOOD_LOGIN, "h" * 40):
        assert fragment not in dump
    assert REDACTED in dump


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('password="hunter2"', f"password={REDACTED}"),
        ("token='secret123'", f"token={REDACTED}"),
        ('{"password":"secret123"}', f'{{"password":{REDACTED}}}'),
        ('password="a b\\"c d" ok', f"password={REDACTED} ok"),
        ("password='unterminated secret", f"password={REDACTED}"),
        (
            "user=anna password=one api_key: 'two' token=\"three\"",
            f"user=anna password={REDACTED} api_key: {REDACTED} token={REDACTED}",
        ),
        (f"password={REDACTED}", f"password={REDACTED}"),
    ],
)
def test_quoted_and_json_like_secrets_are_masked_each_on_its_own(text: str, expected: str) -> None:
    assert sanitize(text) == expected


def test_plain_text_and_other_values_stay_readable() -> None:
    assert sanitize("abgewiesen: stale_base_revision") == "abgewiesen: stale_base_revision"
    assert sanitize("mailbox:anna@example.org") == "mailbox:anna@example.org"
    assert sanitize("password policy violated") == "password policy violated"
    assert sanitize(None) is None


def test_control_characters_and_length_are_bounded() -> None:
    cleaned = sanitize("line\nbreak\x00" + "x" * 2000)
    assert cleaned is not None
    assert "\n" not in cleaned
    assert "\x00" not in cleaned
    assert len(cleaned) == MAX_FIELD_LENGTH


@pytest.mark.parametrize("event", [AuditEvent("", "a", "r"), AuditEvent("a", "", "r"), AuditEvent("a", "a", "")])
def test_an_incomplete_entry_is_not_written(event: AuditEvent) -> None:
    database = fresh_database()
    with pytest.raises(AuditWriteError):
        AuditLog(database, FakeClock()).record(event)
    assert database.query_one("SELECT COUNT(*) AS n FROM audit_log")["n"] == 0


def test_a_database_error_becomes_an_audit_write_error() -> None:
    database = fresh_database()
    with pytest.raises(AuditWriteError) as caught:
        AuditLog(database, FakeClock()).record(AuditEvent("a", "act", "res", change_set_id=99))
    assert isinstance(caught.value.__cause__, sqlite3.IntegrityError)


def test_the_entry_joins_the_transaction_of_the_action() -> None:
    database = fresh_database()
    log = AuditLog(database, FakeClock())
    with pytest.raises(RuntimeError, match="action failed"), database.transaction():
        log.record(AuditEvent("a", "act", "res"))
        message = "action failed"
        raise RuntimeError(message)
    assert database.query_one("SELECT COUNT(*) AS n FROM audit_log")["n"] == 0


def test_a_failing_audit_write_aborts_the_action_of_the_auth_module() -> None:
    world = build_world()
    world.database.execute("ALTER TABLE audit_log RENAME TO audit_log_gone")
    auth = AuthService(
        world.database,
        AuditLog(world.database, world.clock),
        AuthOptions(FastPasswordParameters(FAST_ITERATIONS)),
        world.clock,
    )
    with pytest.raises(AuditWriteError):
        auth.create_user(world.admin, "carol", GOOD_LOGIN, Role.OPERATOR, reauth_password=GOOD_LOGIN)
    assert world.database.query_one("SELECT COUNT(*) AS n FROM app_users WHERE name = 'carol'")["n"] == 0


def test_a_failing_audit_write_aborts_a_staging_action_on_the_real_log() -> None:
    database = fresh_database()
    service = build_staging(database)
    database.execute("ALTER TABLE audit_log RENAME TO audit_log_gone")
    with pytest.raises(AuditWriteError):
        service.create_change_set(ADMIN)
    assert database.query_one("SELECT COUNT(*) AS n FROM change_sets")["n"] == 0


def test_every_entry_is_also_logged_at_info_without_secrets(caplog: pytest.LogCaptureFixture) -> None:
    log = AuditLog(fresh_database(), FakeClock())
    with caplog.at_level(logging.INFO, logger="app.audit.service"):
        log.record(AuditEvent("anna", "login", "success", None, IP))
        log.record(AuditEvent("anna", "backup.create", "failed password=hunter2", "backup:x", IP))
    assert "audit actor=anna action=login result=success target=- ip=" in caplog.text
    assert "action=backup.create" in caplog.text
    assert "hunter2" not in caplog.text


def test_a_refused_entry_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    log = AuditLog(fresh_database(), FakeClock())
    with caplog.at_level(logging.INFO, logger="app.audit.service"), pytest.raises(AuditWriteError):
        log.record(AuditEvent("", "login", "success"))
    assert "audit actor=" not in caplog.text


def test_there_is_no_way_to_change_or_delete_an_entry() -> None:
    public = {name for name in dir(AuditLog) + dir(AuditService) if not name.startswith("_")}
    assert public == {"query", "record"}
    database = fresh_database()
    AuditLog(database, FakeClock()).record(AuditEvent("a", "act", "res"))
    for statement in ("UPDATE audit_log SET result = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            database.execute(statement)


@pytest.fixture
def populated() -> tuple[AuditService, FakeClock, World]:
    world = build_world()
    world.add_user("carol", "operator")
    world.database.execute(
        "INSERT INTO change_sets (creator, created_at, updated_at, status) VALUES ('carol', ?, ?, 'staged')",
        (START.isoformat(), START.isoformat()),
    )
    world.clock.advance(hours=1)
    world.audit.record(AuditEvent("carol", "changeset.stage", "success", "mailbox:a", IP, 1))
    world.clock.advance(hours=1)
    world.audit.record(AuditEvent("carol", "changeset.discard", "success", None, IP, 1))
    world.clock.advance(hours=1)
    world.audit.record(AuditEvent("apikey:1", "operation.run", "success", "diagnose", IP))
    return AuditService(world.database, world.auth, world.clock), world.clock, world


def test_the_log_is_filtered_by_period_actor_action_and_change_set(
    populated: tuple[AuditService, FakeClock, World],
) -> None:
    service, _, world = populated
    admin = world.admin.actor
    everything = service.query(admin)
    assert [row["id"] for row in everything] == sorted(row["id"] for row in everything)
    assert {row["actor"] for row in service.query(admin, AuditFilter(acting="carol"))} == {"carol"}
    staged = service.query(admin, AuditFilter(action="changeset.stage"))
    assert [row["target"] for row in staged] == ["mailbox:a"]
    assert {row["action"] for row in service.query(admin, AuditFilter(change_set_id=1))} == {
        "changeset.stage",
        "changeset.discard",
    }
    since = START + timedelta(hours=2)
    late = service.query(admin, AuditFilter(since=since, until=since + timedelta(hours=1)))
    assert [row["action"] for row in late] == ["changeset.discard", "operation.run"]


def test_reading_needs_the_permission_and_a_sane_filter(populated: tuple[AuditService, FakeClock, World]) -> None:
    service, clock, world = populated
    with pytest.raises(PermissionDeniedError):
        service.query(Actor("carol"))
    with pytest.raises(PermissionDeniedError):
        service.query(Actor("nobody"))
    with pytest.raises(AuditQueryError):
        service.query(world.admin.actor, AuditFilter(since=clock().replace(tzinfo=None)))
    with pytest.raises(AuditQueryError):
        service.query(world.admin.actor, AuditFilter(since=clock(), until=clock() - timedelta(days=1)))
    for selection in (AuditFilter(limit=0), AuditFilter(limit=MAX_AUDIT_PAGE + 1), AuditFilter(after_id=-1)):
        with pytest.raises(AuditQueryError):
            service.query(world.admin.actor, selection)


PAGE = 2


def test_paging_by_keyset_returns_every_entry_once_in_order(populated: tuple[AuditService, FakeClock, World]) -> None:
    service, _, world = populated
    admin = world.admin.actor
    everything = service.query(admin)
    paged: list[int] = []
    after = None
    while page := service.query(admin, AuditFilter(after_id=after, limit=PAGE)):
        assert len(page) <= PAGE
        paged.extend(row["id"] for row in page)
        after = page[-1]["id"]
    assert paged == [row["id"] for row in everything]


def test_the_newest_entries_come_bounded_and_newest_first(populated: tuple[AuditService, FakeClock, World]) -> None:
    service, _, world = populated
    admin = world.admin.actor
    everything = [row["id"] for row in service.query(admin)]
    assert len(everything) > PAGE
    newest = service.query(admin, AuditFilter(newest_first=True, limit=PAGE))
    assert [row["id"] for row in newest] == everything[::-1][:PAGE]
    with pytest.raises(AuditQueryError):
        service.query(admin, AuditFilter(newest_first=True, after_id=everything[0]))
