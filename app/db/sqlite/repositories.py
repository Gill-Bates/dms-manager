#!/usr/bin/env python3
#
# app/db/sqlite/repositories.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Repositories for the core tables (design D.5). Rows come back as plain dictionaries.

Business rules (lifecycle, authorization, apply) live in the services; the repositories keep
only what the schema itself guarantees.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict, Unpack

from .connection import Database

type Record = dict[str, Any]
type Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _record(row: sqlite3.Row | None) -> Record | None:
    return None if row is None else dict(row)


class Repository:
    def __init__(self, database: Database, clock: Clock = utc_now) -> None:
        self._db = database
        self._clock = clock

    def _now(self) -> str:
        return _iso(self._clock())


class UserRepository(Repository):
    def create(self, name: str, pwd_hash: str, role: str, *, must_change_password: bool = False) -> int:
        now = self._now()
        cursor = self._db.execute(
            "INSERT INTO app_users (name, pwd_hash, role, must_change_password, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, pwd_hash, role, int(must_change_password), now, now),
        )
        return int(cursor.lastrowid or 0)

    def get(self, user_id: int) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM app_users WHERE id = ?", (user_id,)))

    def get_by_name(self, name: str) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM app_users WHERE name = ?", (name,)))

    def list_all(self) -> list[Record]:
        return [dict(row) for row in self._db.query_all("SELECT * FROM app_users ORDER BY name")]

    def count_active_with_role(self, role: str, *, excluding: int | None = None) -> int:
        row = self._db.query_one(
            "SELECT COUNT(*) AS n FROM app_users WHERE role = ? AND active = 1 AND (?2 IS NULL OR id != ?2)",
            (role, excluding),
        )
        return int(row["n"]) if row else 0

    def update(
        self,
        user_id: int,
        *,
        pwd_hash: str | None = None,
        role: str | None = None,
        active: bool | None = None,
        must_change_password: bool | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            if pwd_hash is not None:
                conn.execute("UPDATE app_users SET pwd_hash = ? WHERE id = ?", (pwd_hash, user_id))
            if role is not None:
                conn.execute("UPDATE app_users SET role = ? WHERE id = ?", (role, user_id))
            if active is not None:
                conn.execute("UPDATE app_users SET active = ? WHERE id = ?", (int(active), user_id))
            if must_change_password is not None:
                conn.execute(
                    "UPDATE app_users SET must_change_password = ? WHERE id = ?",
                    (int(must_change_password), user_id),
                )
            conn.execute("UPDATE app_users SET updated_at = ? WHERE id = ?", (self._now(), user_id))

    def change_required_password(self, user_id: int, expected_hash: str, pwd_hash: str) -> bool:
        cursor = self._db.execute(
            "UPDATE app_users SET pwd_hash = ?, must_change_password = 0, updated_at = ? "
            "WHERE id = ? AND pwd_hash = ? AND must_change_password = 1",
            (pwd_hash, self._now(), user_id, expected_hash),
        )
        return cursor.rowcount == 1

    def delete(self, user_id: int) -> None:
        self._db.execute("DELETE FROM app_users WHERE id = ?", (user_id,))


@dataclass(frozen=True)
class ApiKeyUpdate:
    """Fields to change; unset ones stay."""

    role: str | None = None
    label: str | None = None
    active: bool | None = None
    expires_at: datetime | None = None
    clear_expiry: bool = False


class ApiKeyRepository(Repository):
    def create(self, key_hash: str, role: str, *, label: str = "", expires_at: datetime | None = None) -> int:
        cursor = self._db.execute(
            "INSERT INTO api_keys (label, hash, role, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
            (label, key_hash, role, None if expires_at is None else _iso(expires_at), self._now()),
        )
        return int(cursor.lastrowid or 0)

    def get(self, key_id: int) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM api_keys WHERE id = ?", (key_id,)))

    def get_by_hash(self, key_hash: str) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM api_keys WHERE hash = ?", (key_hash,)))

    def update(self, key_id: int, change: ApiKeyUpdate) -> None:
        with self._db.transaction() as conn:
            if change.role is not None:
                conn.execute("UPDATE api_keys SET role = ? WHERE id = ?", (change.role, key_id))
            if change.label is not None:
                conn.execute("UPDATE api_keys SET label = ? WHERE id = ?", (change.label, key_id))
            if change.active is not None:
                conn.execute("UPDATE api_keys SET active = ? WHERE id = ?", (int(change.active), key_id))
            if change.expires_at is not None:
                conn.execute("UPDATE api_keys SET expires_at = ? WHERE id = ?", (_iso(change.expires_at), key_id))
            elif change.clear_expiry:
                conn.execute("UPDATE api_keys SET expires_at = NULL WHERE id = ?", (key_id,))

    def list_all(self) -> list[Record]:
        return [dict(row) for row in self._db.query_all("SELECT * FROM api_keys ORDER BY id")]

    def touch(self, key_id: int) -> None:
        self._db.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (self._now(), key_id))

    def delete(self, key_id: int) -> None:
        self._db.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))


class SessionRepository(Repository):
    def create(self, session_id: str, user_id: int, expires_at: datetime) -> None:
        self._db.execute(
            "INSERT INTO sessions (id, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (session_id, user_id, self._now(), _iso(expires_at)),
        )

    def get(self, session_id: str) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM sessions WHERE id = ?", (session_id,)))

    def delete(self, session_id: str) -> None:
        self._db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    def delete_for_user(self, user_id: int, *, except_id: str | None = None) -> int:
        return self._db.execute(
            "DELETE FROM sessions WHERE user_id = ?1 AND (?2 IS NULL OR id != ?2)", (user_id, except_id)
        ).rowcount

    def delete_expired(self) -> int:
        return self._db.execute("DELETE FROM sessions WHERE expires_at <= ?", (self._now(),)).rowcount


class SettingsRepository(Repository):
    def get(self, key: str) -> Any | None:
        row = self._db.query_one("SELECT value FROM settings_values WHERE key = ?", (key,))
        return None if row is None else json.loads(row["value"])

    def set(self, key: str, value: Any) -> None:
        self._db.execute(
            "INSERT INTO settings_values (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value), self._now()),
        )

    def all(self) -> dict[str, Any]:
        return {
            row["key"]: json.loads(row["value"]) for row in self._db.query_all("SELECT key, value FROM settings_values")
        }


class ChangeSetRepository(Repository):
    def create(self, creator: str, base_revision: int | None, *, status: str = "staged") -> int:
        now = self._now()
        cursor = self._db.execute(
            "INSERT INTO change_sets (creator, created_at, updated_at, base_revision, status) VALUES (?, ?, ?, ?, ?)",
            (creator, now, now, base_revision, status),
        )
        return int(cursor.lastrowid or 0)

    def get(self, change_set_id: int) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM change_sets WHERE id = ?", (change_set_id,)))

    def list_all(self, status: str | None = None) -> list[Record]:
        if status is None:
            rows = self._db.query_all("SELECT * FROM change_sets ORDER BY id")
        else:
            rows = self._db.query_all("SELECT * FROM change_sets WHERE status = ? ORDER BY id", (status,))
        return [dict(row) for row in rows]

    def list_filtered(self, statuses: Iterable[str] | None = None, *, newest: int | None = None) -> list[Record]:
        """Change sets in id order; ``statuses`` and ``newest`` (the last ones) are applied by the query."""
        wanted = None if statuses is None else json.dumps(sorted(set(statuses)))
        limit = -1 if newest is None else max(newest, 0)
        rows = self._db.query_all(
            "SELECT * FROM (SELECT * FROM change_sets "
            "WHERE ?1 IS NULL OR status IN (SELECT value FROM json_each(?1)) ORDER BY id DESC LIMIT ?2) ORDER BY id",
            (wanted, limit),
        )
        return [dict(row) for row in rows]

    def items_of(self, change_set_ids: Iterable[int]) -> dict[int, list[Record]]:
        """The items of several change sets in one query, each list in id order."""
        ids = sorted(set(change_set_ids))
        found: dict[int, list[Record]] = {change_set_id: [] for change_set_id in ids}
        rows = self._db.query_all(
            "SELECT * FROM change_items WHERE change_set_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps(ids),),
        )
        for row in rows:
            found[int(row["change_set_id"])].append(self._item(row))
        return found

    def set_status(
        self,
        change_set_id: int,
        status: str,
        *,
        validation_status: str | None = None,
        result: str | None = None,
        journal_id: str | None = None,
    ) -> None:
        self._db.execute(
            "UPDATE change_sets SET status = ?, updated_at = ?, "
            "validation_status = COALESCE(?, validation_status), result = COALESCE(?, result), "
            "journal_id = COALESCE(?, journal_id) WHERE id = ?",
            (status, self._now(), validation_status, result, journal_id, change_set_id),
        )

    def add_item(self, change_set_id: int, logical_key: str, old_value: Any, new_value: Any, apply_class: str) -> int:
        """Add a ``set`` item."""
        return self._insert_item(change_set_id, logical_key, "set", (old_value, new_value), apply_class)

    def add_reset_item(self, change_set_id: int, logical_key: str, old_value: Any, apply_class: str) -> int:
        """Add a ``reset`` item: it carries no new value and removes the setting's override."""
        return self._insert_item(change_set_id, logical_key, "reset", (old_value, None), apply_class)

    def _insert_item(
        self, change_set_id: int, logical_key: str, kind: str, values: tuple[Any, Any], apply_class: str
    ) -> int:
        old_value, new_value = values
        cursor = self._db.execute(
            "INSERT INTO change_items (change_set_id, logical_key, old_value, new_value, apply_class, kind) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (change_set_id, logical_key, json.dumps(old_value), json.dumps(new_value), apply_class, kind),
        )
        return int(cursor.lastrowid or 0)

    def items(self, change_set_id: int) -> list[Record]:
        rows = self._db.query_all("SELECT * FROM change_items WHERE change_set_id = ? ORDER BY id", (change_set_id,))
        return [self._item(row) for row in rows]

    def get_item(self, item_id: int) -> Record | None:
        row = self._db.query_one("SELECT * FROM change_items WHERE id = ?", (item_id,))
        return None if row is None else self._item(row)

    def update_item(self, item_id: int, new_value: Any) -> None:
        self._db.execute("UPDATE change_items SET new_value = ? WHERE id = ?", (json.dumps(new_value), item_id))

    def set_old_value(self, item_id: int, old_value: Any) -> None:
        self._db.execute("UPDATE change_items SET old_value = ? WHERE id = ?", (json.dumps(old_value), item_id))

    def delete_item(self, item_id: int) -> None:
        self._db.execute("DELETE FROM change_items WHERE id = ?", (item_id,))

    def set_validation_status(self, change_set_id: int, validation_status: str) -> None:
        self._db.execute(
            "UPDATE change_sets SET validation_status = ?, updated_at = ? WHERE id = ?",
            (validation_status, self._now(), change_set_id),
        )

    def set_base_revision(self, change_set_id: int, base_revision: int | None) -> None:
        self._db.execute(
            "UPDATE change_sets SET base_revision = ?, updated_at = ? WHERE id = ?",
            (base_revision, self._now(), change_set_id),
        )

    def touch(self, change_set_id: int) -> None:
        self._db.execute("UPDATE change_sets SET updated_at = ? WHERE id = ?", (self._now(), change_set_id))

    @staticmethod
    def _item(row: sqlite3.Row) -> Record:
        return {**dict(row), "old_value": json.loads(row["old_value"]), "new_value": json.loads(row["new_value"])}


@dataclass(frozen=True)
class GenerationTarget:
    """The validated, non-sensitive state a Start_Setting was written to; ``value`` is ``None`` when absent."""

    present: bool
    value: Any
    value_source: str


class StartGenerationRepository(Repository):
    """Target state of each Start_Setting per applied Change_Set; the row id orders the generations of one key."""

    def add(self, change_set_id: int, logical_key: str, written_at: datetime, target: GenerationTarget) -> int:
        cursor = self._db.execute(
            "INSERT INTO start_setting_generations "
            "(change_set_id, logical_key, written_at, present, value, value_source) VALUES (?, ?, ?, ?, ?, ?)",
            (
                change_set_id,
                logical_key,
                _iso(written_at),
                int(target.present),
                None if target.value is None else json.dumps(target.value),
                target.value_source,
            ),
        )
        return int(cursor.lastrowid or 0)

    def for_change_set(self, change_set_id: int) -> list[Record]:
        rows = self._db.query_all(
            "SELECT * FROM start_setting_generations WHERE change_set_id = ? ORDER BY id", (change_set_id,)
        )
        return [self._generation(row) for row in rows]

    def latest_per_key(self) -> dict[str, Record]:
        rows = self._db.query_all(
            "SELECT * FROM start_setting_generations "
            "WHERE id IN (SELECT MAX(id) FROM start_setting_generations GROUP BY logical_key) ORDER BY logical_key"
        )
        return {row["logical_key"]: self._generation(row) for row in rows}

    @staticmethod
    def _generation(row: sqlite3.Row) -> Record:
        value = None if row["value"] is None else json.loads(row["value"])
        return {**dict(row), "present": bool(row["present"]), "value": value}


class DesiredStateRepository(Repository):
    """Append-only; the schema rejects UPDATE and DELETE and checks origin and Change_Set link."""

    def append(
        self,
        origin: str,
        actor: str,
        payload: Any,
        *,
        base_revision: int | None = None,
        change_set_id: int | None = None,
    ) -> int:
        cursor = self._db.execute(
            "INSERT INTO desired_state_snapshots (origin, actor, base_revision, change_set_id, created_at, payload) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (origin, actor, base_revision, change_set_id, self._now(), json.dumps(payload, sort_keys=True)),
        )
        return int(cursor.lastrowid or 0)

    def get(self, revision: int) -> Record | None:
        row = self._db.query_one("SELECT * FROM desired_state_snapshots WHERE revision = ?", (revision,))
        return None if row is None else {**dict(row), "payload": json.loads(row["payload"])}

    def latest(self) -> Record | None:
        row = self._db.query_one("SELECT * FROM desired_state_snapshots ORDER BY revision DESC LIMIT 1")
        return None if row is None else {**dict(row), "payload": json.loads(row["payload"])}


class ConfigSnapshotRepository(Repository):
    def add(self, change_set_id: int, file: str, content: bytes, sha256: str, *, encrypted: bool) -> int:
        cursor = self._db.execute(
            "INSERT INTO config_snapshots (change_set_id, file, content_before, encrypted, content_sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (change_set_id, file, content, int(encrypted), sha256, self._now()),
        )
        return int(cursor.lastrowid or 0)

    def delete(self, snapshot_id: int) -> None:
        self._db.execute("DELETE FROM config_snapshots WHERE id = ?", (snapshot_id,))

    def get(self, snapshot_id: int) -> Record | None:
        return _record(self._db.query_one("SELECT * FROM config_snapshots WHERE id = ?", (snapshot_id,)))

    def for_change_set(self, change_set_id: int) -> list[Record]:
        rows = self._db.query_all(
            "SELECT * FROM config_snapshots WHERE change_set_id = ? ORDER BY id", (change_set_id,)
        )
        return [dict(row) for row in rows]

    def latest_for_file(self, file: str) -> Record | None:
        row = self._db.query_one("SELECT * FROM config_snapshots WHERE file = ? ORDER BY id DESC LIMIT 1", (file,))
        return _record(row)


@dataclass(frozen=True)
class JournalEntry:
    """One step of an Execution_Journal; the error text is already free of secrets (Requirement 43.12)."""

    journal_id: str
    change_set_id: int
    step: str
    operation: str
    result: str
    sanitized_error: str | None = None


class ExecutionJournalRepository(Repository):
    def append(self, entry: JournalEntry) -> int:
        cursor = self._db.execute(
            "INSERT INTO execution_journals (journal_id, change_set_id, step, ts, operation, result, sanitized_error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                entry.journal_id,
                entry.change_set_id,
                entry.step,
                self._now(),
                entry.operation,
                entry.result,
                entry.sanitized_error,
            ),
        )
        return int(cursor.lastrowid or 0)

    def entries(self, change_set_id: int) -> list[Record]:
        rows = self._db.query_all(
            "SELECT * FROM execution_journals WHERE change_set_id = ? ORDER BY id", (change_set_id,)
        )
        return [dict(row) for row in rows]


class ApplyRunBusyError(RuntimeError):
    """Another apply run holds the lock of the DMS instance (Requirement 43.8)."""


class ApplyRunRepository(Repository):
    """Apply runs; the one running row per instance is the Apply lock."""

    def start(self, instance: str, change_set_id: int, *, kind: str, plan_id: str, confirmer: str) -> int:
        try:
            cursor = self._db.execute(
                "INSERT INTO apply_runs (instance, change_set_id, kind, plan_id, confirmer, state, started_at) "
                "VALUES (?, ?, ?, ?, ?, 'running', ?)",
                (instance, change_set_id, kind, plan_id, confirmer, self._now()),
            )
        except sqlite3.IntegrityError as error:
            if not str(error).startswith("UNIQUE constraint failed"):
                raise
            message = f"an apply is already running for instance {instance}"
            raise ApplyRunBusyError(message) from error
        return int(cursor.lastrowid or 0)

    def set_plan(self, run_id: int, plan_id: str, plan: Any) -> None:
        self._db.execute(
            "UPDATE apply_runs SET plan_id = ?, plan = ? WHERE id = ?",
            (plan_id, json.dumps(plan, sort_keys=True), run_id),
        )

    def finish(self, run_id: int, state: str, note: str | None = None) -> None:
        self._db.execute(
            "UPDATE apply_runs SET state = ?, finished_at = ?, note = COALESCE(?, note) WHERE id = ?",
            (state, self._now(), note, run_id),
        )

    def get(self, run_id: int) -> Record | None:
        row = self._db.query_one("SELECT * FROM apply_runs WHERE id = ?", (run_id,))
        return None if row is None else self._run(row)

    def running(self) -> list[Record]:
        rows = self._db.query_all("SELECT * FROM apply_runs WHERE state = 'running' ORDER BY id")
        return [self._run(row) for row in rows]

    def latest_for(self, change_set_id: int, kind: str = "apply") -> Record | None:
        row = self._db.query_one(
            "SELECT * FROM apply_runs WHERE change_set_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
            (change_set_id, kind),
        )
        return None if row is None else self._run(row)

    @staticmethod
    def _run(row: sqlite3.Row) -> Record:
        return {**dict(row), "plan": json.loads(row["plan"])}


class DeploymentExportRepository(Repository):
    def save(
        self, change_set_id: int, *, reference: str, base_revision: int | None, wait_until: datetime, manifest: Any
    ) -> None:
        self._db.execute(
            "INSERT INTO deployment_exports (change_set_id, created_at, reference, base_revision, wait_until, manifest)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (change_set_id, self._now(), reference, base_revision, _iso(wait_until), json.dumps(manifest)),
        )

    def get(self, change_set_id: int) -> Record | None:
        row = self._db.query_one("SELECT * FROM deployment_exports WHERE change_set_id = ?", (change_set_id,))
        return None if row is None else {**dict(row), "manifest": json.loads(row["manifest"])}


class DriftRepository(Repository):
    """Results of reconciliation checks and Keep_Drift decisions (Requirement 41.1, 44.9)."""

    def record_check(self, trigger: str, revision: int | None, *, complete: bool, drift_count: int) -> int:
        cursor = self._db.execute(
            "INSERT INTO drift_checks (checked_at, trigger, revision, complete, drift_count) VALUES (?, ?, ?, ?, ?)",
            (self._now(), trigger, revision, int(complete), drift_count),
        )
        return int(cursor.lastrowid or 0)

    def latest_check(self, *, complete_only: bool = False) -> Record | None:
        if complete_only:
            row = self._db.query_one("SELECT * FROM drift_checks WHERE complete = 1 ORDER BY id DESC LIMIT 1")
        else:
            row = self._db.query_one("SELECT * FROM drift_checks ORDER BY id DESC LIMIT 1")
        return _record(row)

    def add_decision(self, key: str, desired: Any, actual: Any, reason: str, actor: str) -> int:
        cursor = self._db.execute(
            "INSERT INTO drift_decisions (logical_key, desired, actual, reason, actor, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (key, json.dumps(desired), json.dumps(actual), reason, actor, self._now()),
        )
        return int(cursor.lastrowid or 0)

    def latest_decisions(self) -> dict[str, Record]:
        rows = self._db.query_all(
            "SELECT * FROM drift_decisions WHERE id IN (SELECT MAX(id) FROM drift_decisions GROUP BY logical_key)"
        )
        return {
            row["logical_key"]: {
                **dict(row),
                "desired": json.loads(row["desired"]),
                "actual": json.loads(row["actual"]),
            }
            for row in rows
        }


@dataclass(frozen=True)
class AuditEvent:
    actor: str
    action: str
    result: str
    target: str | None = None
    source_ip: str | None = None
    change_set_id: int | None = None


class AuditCriteria(TypedDict, total=False):
    since: datetime | None
    until: datetime | None
    actor: str | None
    action: str | None
    change_set_id: int | None
    after_id: int | None
    limit: int | None
    newest_first: bool


_AUDIT_FILTER = (
    "SELECT * FROM audit_log WHERE (?1 IS NULL OR ts_utc >= ?1) AND (?2 IS NULL OR ts_utc <= ?2) "
    "AND (?3 IS NULL OR actor = ?3) AND (?4 IS NULL OR action = ?4) "
    "AND (?5 IS NULL OR change_set_id = ?5) AND (?6 IS NULL OR id > ?6) "
)
_AUDIT_QUERY = _AUDIT_FILTER + "ORDER BY id LIMIT ?7"
_AUDIT_QUERY_NEWEST_FIRST = _AUDIT_FILTER + "ORDER BY id DESC LIMIT ?7"


class AuditLogRepository(Repository):
    def append(self, event: AuditEvent) -> int:
        cursor = self._db.execute(
            "INSERT INTO audit_log (ts_utc, actor, source_ip, action, target, change_set_id, result) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self._now(), event.actor, event.source_ip, event.action, event.target, event.change_set_id, event.result),
        )
        return int(cursor.lastrowid or 0)

    def query(self, **criteria: Unpack[AuditCriteria]) -> list[Record]:
        """Matching entries in id order (descending with `newest_first`); `after_id` and `limit` page by keyset."""
        since, until, limit = criteria.get("since"), criteria.get("until"), criteria.get("limit")
        bounds = (
            None if since is None else _iso(since),
            None if until is None else _iso(until),
            criteria.get("actor"),
            criteria.get("action"),
            criteria.get("change_set_id"),
            criteria.get("after_id"),
            -1 if limit is None else limit,
        )
        statement = _AUDIT_QUERY_NEWEST_FIRST if criteria.get("newest_first") else _AUDIT_QUERY
        rows = self._db.query_all(statement, bounds)
        return [dict(row) for row in rows]


class LoginAttemptRepository(Repository):
    def record(self, key: str, *, success: bool) -> None:
        self._db.execute(
            "INSERT INTO login_attempts (key, ts, success) VALUES (?, ?, ?)", (key, self._now(), int(success))
        )

    def failure_times(self, key: str, since: datetime) -> list[datetime]:
        rows = self._db.query_all(
            "SELECT ts FROM login_attempts WHERE key = ? AND success = 0 AND ts >= ? ORDER BY ts", (key, _iso(since))
        )
        return [datetime.fromisoformat(row["ts"]) for row in rows]

    def purge_before(self, moment: datetime) -> int:
        return self._db.execute("DELETE FROM login_attempts WHERE ts < ?", (_iso(moment),)).rowcount

    def count(self) -> int:
        return int(self._db.query_one("SELECT COUNT(*) AS n FROM login_attempts")["n"])

    def clear(self) -> int:
        return self._db.execute("DELETE FROM login_attempts").rowcount


class CapabilityRepository(Repository):
    def record(self, version: str, compat_status: str, capabilities: Any) -> int:
        cursor = self._db.execute(
            "INSERT INTO dms_capabilities (detected_at, version, compat_status, capabilities) VALUES (?, ?, ?, ?)",
            (self._now(), version, compat_status, json.dumps(capabilities, sort_keys=True)),
        )
        return int(cursor.lastrowid or 0)

    def latest(self) -> Record | None:
        row = self._db.query_one("SELECT * FROM dms_capabilities ORDER BY id DESC LIMIT 1")
        return None if row is None else {**dict(row), "capabilities": json.loads(row["capabilities"])}


class DashboardLayoutRepository(Repository):
    def get(self, user_id: int) -> Record | None:
        row = self._db.query_one("SELECT * FROM dashboard_layouts WHERE user_id = ?", (user_id,))
        return None if row is None else {**dict(row), "layout": json.loads(row["layout_json"])}

    def save(self, user_id: int, version: int, layout: Any) -> None:
        self._db.execute(
            "INSERT INTO dashboard_layouts (user_id, version, layout_json, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET version = excluded.version, "
            "layout_json = excluded.layout_json, updated_at = excluded.updated_at",
            (user_id, version, json.dumps(layout), self._now()),
        )

    def delete(self, user_id: int) -> None:
        self._db.execute("DELETE FROM dashboard_layouts WHERE user_id = ?", (user_id,))


class ThemePreferenceRepository(Repository):
    def get(self, user_id: int) -> str:
        row = self._db.query_one("SELECT theme FROM user_theme_preferences WHERE user_id = ?", (user_id,))
        return "system" if row is None else str(row["theme"])

    def save(self, user_id: int, theme: str) -> None:
        self._db.execute(
            "INSERT INTO user_theme_preferences (user_id, theme, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET theme = excluded.theme, updated_at = excluded.updated_at",
            (user_id, theme, self._now()),
        )


@dataclass(frozen=True)
class MetricSample:
    metric: str
    bucket_ts: datetime
    source: str
    raw_counter: int | None = None
    value: int | None = None
    gap: bool = False
    gap_reason: str | None = None


class MetricSampleRepository(Repository):
    """Counts only: the table has no address or content column (Requirement 51.7)."""

    def upsert(self, sample: MetricSample) -> None:
        self._db.execute(
            "INSERT INTO metric_samples (metric, bucket_ts, raw_counter, value, gap, gap_reason, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (metric, bucket_ts) DO UPDATE SET "
            "raw_counter = excluded.raw_counter, value = excluded.value, gap = excluded.gap, "
            "gap_reason = excluded.gap_reason, source = excluded.source",
            (
                sample.metric,
                _iso(sample.bucket_ts),
                sample.raw_counter,
                sample.value,
                int(sample.gap),
                sample.gap_reason,
                sample.source,
            ),
        )

    def range(self, metric: str, since: datetime, until: datetime) -> list[Record]:
        rows = self._db.query_all(
            "SELECT * FROM metric_samples WHERE metric = ? AND bucket_ts >= ? AND bucket_ts <= ? ORDER BY bucket_ts",
            (metric, _iso(since), _iso(until)),
        )
        return [dict(row) for row in rows]

    def latest_in(self, metric: str, since: datetime, until: datetime) -> Record | None:
        return _record(
            self._db.query_one(
                "SELECT * FROM metric_samples WHERE metric = ? AND bucket_ts >= ? AND bucket_ts <= ? "
                "ORDER BY bucket_ts DESC LIMIT 1",
                (metric, _iso(since), _iso(until)),
            )
        )

    def purge_before(self, moment: datetime) -> int:
        return self._db.execute("DELETE FROM metric_samples WHERE bucket_ts < ?", (_iso(moment),)).rowcount

    def clear(self) -> int:
        return self._db.execute("DELETE FROM metric_samples").rowcount
