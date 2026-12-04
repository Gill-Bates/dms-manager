#!/usr/bin/env python3
#
# app/db/sqlite/schema.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Schema of the Management_Application_State (design D.5).

Before release 1.0 this is one development baseline that is edited in place; from 1.0 on it is frozen and every
change is a new consecutive migration.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Sequence
from functools import lru_cache

from .connection import Database

SCHEMA_VERSION = 1


class DatabaseSchemaError(RuntimeError):
    """The database is not the current development schema; no upgrade or reset was attempted."""


# Statuses of a Change_Set (design D.3); the lifecycle itself belongs to the staging service.
CHANGE_SET_STATUSES = (
    "staged",
    "in_review",
    "applying",
    "awaiting_external_apply",
    "succeeded",
    "partial",
    "failed",
    "conflicted",
    "discarded",
)
SNAPSHOT_ORIGINS = ("bootstrap", "apply", "adopt")
# A reset removes the Start_Setting's value file; it carries no value of its own.
CHANGE_ITEM_KINDS = ("set", "reset")
# A generation never targets a profile-fixed value: only managed Start_Settings are written.
GENERATION_VALUE_SOURCES = ("never_set", "explicit_default", "user_override")

# Tables that reject UPDATE and DELETE (Requirements 26.5, 41.10, 43.12).
APPEND_ONLY_TABLES = ("audit_log", "execution_journals", "desired_state_snapshots")

_STATUS_LIST = ", ".join(f"'{status}'" for status in CHANGE_SET_STATUSES)
_ORIGIN_LIST = ", ".join(f"'{origin}'" for origin in SNAPSHOT_ORIGINS)
_KIND_LIST = ", ".join(f"'{kind}'" for kind in CHANGE_ITEM_KINDS)
_VALUE_SOURCE_LIST = ", ".join(f"'{source}'" for source in GENERATION_VALUE_SOURCES)

_APPEND_ONLY_TRIGGERS = "\n".join(
    f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT, '{table} is append-only: UPDATE rejected'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT, '{table} is append-only: DELETE rejected'); END;
"""
    for table in APPEND_ONLY_TABLES
)

_SCHEMA_TEMPLATE = """
CREATE TABLE app_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    pwd_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1))
);

CREATE TABLE api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    expires_at TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES app_users (id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX sessions_user ON sessions (user_id);
CREATE INDEX sessions_expiry ON sessions (expires_at);

CREATE TABLE settings_values (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE desired_state_snapshots (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    origin TEXT NOT NULL CHECK (origin IN (__ORIGIN_LIST__)),
    actor TEXT NOT NULL,
    base_revision INTEGER REFERENCES desired_state_snapshots (revision),
    change_set_id INTEGER UNIQUE REFERENCES change_sets (id),
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    CHECK ((origin = 'apply') = (change_set_id IS NOT NULL)),
    CHECK ((origin = 'bootstrap') = (base_revision IS NULL))
);
CREATE TRIGGER desired_state_bootstrap_first BEFORE INSERT ON desired_state_snapshots
WHEN NEW.origin = 'bootstrap' AND EXISTS (SELECT 1 FROM desired_state_snapshots)
BEGIN SELECT RAISE(ABORT, 'bootstrap is only possible without an existing snapshot'); END;

CREATE TABLE change_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    creator TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    base_revision INTEGER REFERENCES desired_state_snapshots (revision),
    status TEXT NOT NULL CHECK (status IN (__STATUS_LIST__)),
    validation_status TEXT NOT NULL DEFAULT 'open',
    result TEXT,
    journal_id TEXT
);
CREATE INDEX change_sets_status ON change_sets (status);

CREATE TABLE change_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_set_id INTEGER NOT NULL REFERENCES change_sets (id),
    logical_key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    apply_class TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN (__KIND_LIST__))
);
CREATE INDEX change_items_change_set ON change_items (change_set_id);

CREATE TABLE config_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_set_id INTEGER NOT NULL REFERENCES change_sets (id),
    file TEXT NOT NULL,
    content_before BLOB NOT NULL,
    encrypted INTEGER NOT NULL CHECK (encrypted IN (0, 1)),
    content_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX config_snapshots_change_set ON config_snapshots (change_set_id);
CREATE INDEX config_snapshots_file ON config_snapshots (file, id);

CREATE TABLE execution_journals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    journal_id TEXT NOT NULL,
    change_set_id INTEGER NOT NULL REFERENCES change_sets (id),
    step TEXT NOT NULL,
    ts TEXT NOT NULL,
    operation TEXT NOT NULL,
    result TEXT NOT NULL,
    sanitized_error TEXT
);
CREATE INDEX execution_journals_change_set ON execution_journals (change_set_id);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    source_ip TEXT,
    action TEXT NOT NULL,
    target TEXT,
    change_set_id INTEGER REFERENCES change_sets (id),
    result TEXT NOT NULL
);
CREATE INDEX audit_log_ts ON audit_log (ts_utc);

CREATE TABLE login_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    ts TEXT NOT NULL,
    success INTEGER NOT NULL CHECK (success IN (0, 1))
);
CREATE INDEX login_attempts_key ON login_attempts (key, ts);

CREATE TABLE dms_capabilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    detected_at TEXT NOT NULL,
    version TEXT NOT NULL,
    compat_status TEXT NOT NULL,
    capabilities TEXT NOT NULL
);

CREATE TABLE dashboard_layouts (
    user_id INTEGER PRIMARY KEY REFERENCES app_users (id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    layout_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Observation data only: no address or content columns (Requirement 51.7).
CREATE TABLE metric_samples (
    metric TEXT NOT NULL,
    bucket_ts TEXT NOT NULL,
    raw_counter INTEGER,
    value INTEGER,
    gap INTEGER NOT NULL DEFAULT 0 CHECK (gap IN (0, 1)),
    gap_reason TEXT,
    source TEXT NOT NULL,
    PRIMARY KEY (metric, bucket_ts)
);
__APPEND_ONLY_TRIGGERS__

-- Apply runs, exports and drift records (Requirements 43.8, 45.9, 44.3, 44.9). The unique partial index is the Apply
-- lock per DMS instance, so a crash leaves a visible "running" row the next start marks as interrupted (43.9).
CREATE TABLE apply_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance TEXT NOT NULL,
    change_set_id INTEGER NOT NULL REFERENCES change_sets (id),
    kind TEXT NOT NULL CHECK (kind IN ('apply', 'compensation')),
    plan_id TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT '{}',
    confirmer TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('running', 'finished', 'interrupted')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    note TEXT
);
CREATE UNIQUE INDEX apply_runs_one_running ON apply_runs (instance) WHERE state = 'running';
CREATE INDEX apply_runs_change_set ON apply_runs (change_set_id);

-- Target state per Start_Setting and applied Change_Set; non-sensitive values only. The row id orders generations.
CREATE TABLE start_setting_generations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    change_set_id INTEGER NOT NULL REFERENCES change_sets (id),
    logical_key TEXT NOT NULL,
    written_at TEXT NOT NULL,
    present INTEGER NOT NULL CHECK (present IN (0, 1)),
    value TEXT,
    value_source TEXT NOT NULL CHECK (value_source IN (__VALUE_SOURCE_LIST__)),
    UNIQUE (change_set_id, logical_key),
    CHECK ((present = 1) = (value IS NOT NULL)),
    CHECK ((present = 0) = (value_source = 'never_set'))
) STRICT;
CREATE INDEX start_setting_generations_key ON start_setting_generations (logical_key, id);

CREATE TABLE deployment_exports (
    change_set_id INTEGER PRIMARY KEY REFERENCES change_sets (id),
    created_at TEXT NOT NULL,
    reference TEXT NOT NULL,
    base_revision INTEGER,
    wait_until TEXT NOT NULL,
    manifest TEXT NOT NULL
);

CREATE TABLE drift_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at TEXT NOT NULL,
    trigger TEXT NOT NULL,
    revision INTEGER REFERENCES desired_state_snapshots (revision),
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    drift_count INTEGER NOT NULL
);

CREATE TABLE drift_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    logical_key TEXT NOT NULL,
    desired TEXT,
    actual TEXT,
    reason TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX drift_decisions_key ON drift_decisions (logical_key, id);
CREATE TRIGGER drift_decisions_no_update BEFORE UPDATE ON drift_decisions
BEGIN SELECT RAISE(ABORT, 'drift_decisions is append-only: UPDATE rejected'); END;
CREATE TRIGGER drift_decisions_no_delete BEFORE DELETE ON drift_decisions
BEGIN SELECT RAISE(ABORT, 'drift_decisions is append-only: DELETE rejected'); END;

CREATE TABLE user_theme_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES app_users (id) ON DELETE CASCADE,
    theme TEXT NOT NULL CHECK (theme IN ('system', 'light', 'dark')),
    updated_at TEXT NOT NULL
) STRICT;

-- Cursor of the incremental mail.log reader: positions and cumulative counts only (Requirement 51.7).
CREATE TABLE log_cursor_state (
    source TEXT PRIMARY KEY,
    device INTEGER NOT NULL,
    inode INTEGER NOT NULL,
    head_len INTEGER NOT NULL CHECK (head_len >= 0),
    head_hash TEXT NOT NULL,
    offset INTEGER NOT NULL CHECK (offset >= 0),
    counters_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

BASELINE_SCHEMA = (
    _SCHEMA_TEMPLATE.replace("__ORIGIN_LIST__", _ORIGIN_LIST)
    .replace("__STATUS_LIST__", _STATUS_LIST)
    .replace("__KIND_LIST__", _KIND_LIST)
    .replace("__VALUE_SOURCE_LIST__", _VALUE_SOURCE_LIST)
    .replace("__APPEND_ONLY_TRIGGERS__", _APPEND_ONLY_TRIGGERS)
)

_SCHEMA_OBJECTS = (
    "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
)


def initialize_schema(database: Database) -> None:
    """Create the current schema in an empty database or refuse an incompatible existing schema unchanged."""
    with database.maintenance_lock():
        existing = _database_schema_objects(database)
        if not existing:
            with database.transaction() as connection:
                for statement in _statements(BASELINE_SCHEMA):
                    connection.execute(statement)
            return
        if existing != _baseline_schema_objects():
            message = (
                f"the database {database.path} does not match the current development schema; "
                "no upgrade path is available. The manager leaves it unchanged. Before 1.0 this release needs a "
                "fresh manager database that the operator creates deliberately; see the release notes "
                "(docs/configuration/release-notes.md). Backups of an older schema cannot be restored."
            )
            raise DatabaseSchemaError(message)


def schema_matches_current(connection: sqlite3.Connection) -> bool:
    return _schema_objects(connection.execute(_SCHEMA_OBJECTS)) == _baseline_schema_objects()


@lru_cache(maxsize=1)
def current_schema_hash() -> str:
    """A backup compatibility identifier for the exact schema shipped with this application."""
    payload = json.dumps(_baseline_schema_objects(), separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(payload).hexdigest()


def _database_schema_objects(database: Database) -> tuple[tuple[str, str, str, str | None], ...]:
    return _schema_objects(database.query_all(_SCHEMA_OBJECTS))


def _schema_objects(rows: Iterable[Sequence[object]]) -> tuple[tuple[str, str, str, str | None], ...]:
    return tuple((str(row[0]), str(row[1]), str(row[2]), None if row[3] is None else str(row[3])) for row in rows)


@lru_cache(maxsize=1)
def _baseline_schema_objects() -> tuple[tuple[str, str, str, str | None], ...]:
    connection = sqlite3.connect(":memory:")
    try:
        for statement in _statements(BASELINE_SCHEMA):
            connection.execute(statement)
        return _schema_objects(connection.execute(_SCHEMA_OBJECTS))
    finally:
        connection.close()


def _statements(script: str) -> tuple[str, ...]:
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                statements.append(buffer.strip())
            buffer = ""
    if buffer.strip() and not _only_comments(buffer):
        statements.append(buffer.strip())
    return tuple(statements)


def _only_comments(text: str) -> bool:
    return all(not line.strip() or line.strip().startswith("--") for line in text.splitlines())
