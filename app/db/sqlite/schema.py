#!/usr/bin/env python3
#
# app/db/sqlite/schema.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Schema of the Management_Application_State (design D.5); changes go through a new migration."""

from __future__ import annotations

# Statuses of a Change_Set (design D.3); the lifecycle itself belongs to the staging service.
CHANGE_SET_STATUSES = (
    "vorgemerkt",
    "in_pruefung",
    "in_anwendung",
    "awaiting_external_apply",
    "erfolgreich",
    "teilweise",
    "fehlgeschlagen",
    "konfliktbehaftet",
    "verworfen",
)
SNAPSHOT_ORIGINS = ("bootstrap", "apply", "adopt")

# Tables that reject UPDATE and DELETE (Requirements 26.5, 41.10, 43.12).
APPEND_ONLY_TABLES = ("audit_log", "execution_journals", "desired_state_snapshots")

_STATUS_LIST = ", ".join(f"'{status}'" for status in CHANGE_SET_STATUSES)
_ORIGIN_LIST = ", ".join(f"'{origin}'" for origin in SNAPSHOT_ORIGINS)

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
    updated_at TEXT NOT NULL
);

CREATE TABLE api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    expires_at TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL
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
    validation_status TEXT NOT NULL DEFAULT 'offen',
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
    apply_class TEXT NOT NULL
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
"""

INITIAL_SCHEMA = (
    _SCHEMA_TEMPLATE.replace("__ORIGIN_LIST__", _ORIGIN_LIST)
    .replace("__STATUS_LIST__", _STATUS_LIST)
    .replace("__APPEND_ONLY_TRIGGERS__", _APPEND_ONLY_TRIGGERS)
)

# Apply runs, exports and drift records (Requirements 43.8, 45.9, 44.3, 44.9). The unique partial index is the Apply
# lock per DMS instance, so a crash leaves a visible "running" row the next start marks as interrupted (43.9).
APPLY_AND_DRIFT_SCHEMA = """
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
"""

# An API key can be deactivated without being removed (Requirement 23.2); the last-use time already exists.
AUTH_SCHEMA = """
ALTER TABLE api_keys ADD COLUMN active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1));
"""

BOOTSTRAP_PASSWORD_SCHEMA = """
ALTER TABLE app_users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1));
"""  # noqa: S105 migration DDL, not credential data

THEME_PREFERENCE_SCHEMA = """
CREATE TABLE user_theme_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES app_users (id) ON DELETE CASCADE,
    theme TEXT NOT NULL CHECK (theme IN ('system', 'light', 'dark')),
    updated_at TEXT NOT NULL
) STRICT;
"""

# Cursor of the incremental mail.log reader: positions and cumulative counts only (Requirement 51.7).
LOG_CURSOR_SCHEMA = """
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
