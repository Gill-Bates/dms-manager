#!/usr/bin/env python3
#
# app/db/sqlite/migrations.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Versioned schema migrations with an encrypted backup before any pending migration (Requirement 41.3)."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .connection import Database
from .schema import BASELINE_SCHEMA

_NAME_PATTERN = re.compile(r"^[a-z0-9_]+$")
_LEDGER = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


# Before 1.0 the baseline is edited in place and stays version 1; from 1.0 it is frozen and later changes are
# appended as migrations 2, 3, ...
MIGRATIONS: tuple[Migration, ...] = (Migration(1, "baseline", BASELINE_SCHEMA),)
# Ledger names of the eight development migrations that the baseline replaced; they identify a pre-baseline database.
PRE_BASELINE_LEDGER_NAMES = frozenset(
    {
        "initial_schema",
        "apply_and_drift",
        "auth",
        "bootstrap_password",
        "user_theme_preferences",
        "log_cursor_state",
        "english_role_values",
        "english_status_values",
    }
)
PRE_BASELINE_MESSAGE = (
    "this is a pre-baseline development database and is no longer compatible with this application; "
    "nothing was changed. Export what you need, then re-initialize: start with a new, empty database"
)
SCHEMA_VERSION = MIGRATIONS[-1].version


class MigrationError(RuntimeError):
    """A migration or its preparation failed; the start is aborted without applying further migrations."""

    def __init__(self, message: str, *, migration: str | None = None) -> None:
        super().__init__(message if migration is None else f"{migration}: {message}")
        self.migration = migration


class PreMigrationBackup(Protocol):
    """What the migration needs from the Backup_Service; the backup is encrypted, so the key must exist first."""

    def check_ready(self) -> None:
        """Raise when the backup cannot be written (for example no encryption key)."""

    def create_pre_migration_backup(self, database: Database, *, schema_version: int) -> Path:
        """Write a verified backup of the current state and return its path."""


@dataclass(frozen=True)
class MigrationReport:
    applied: tuple[str, ...]
    backup: Path | None


def current_version(database: Database) -> int:
    """Highest applied migration; 0 for a database without ledger."""
    if not _has_table(database, "schema_migrations"):
        return 0
    row = database.query_one("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations")
    return int(row["version"]) if row else 0


def migrate(
    database: Database,
    backup: PreMigrationBackup,
    migrations: tuple[Migration, ...] = MIGRATIONS,
) -> MigrationReport:
    """Apply pending migrations; abort naming the migration when a step fails."""
    _validate(migrations)
    # One exclusive maintenance operation: no other thread or manager process migrates or backs up in between.
    with database.maintenance_lock():
        return _migrate_locked(database, backup, migrations)


def _migrate_locked(
    database: Database, backup: PreMigrationBackup, migrations: tuple[Migration, ...]
) -> MigrationReport:
    ledger = _read_ledger(database)
    if ledger_is_pre_baseline(name for _, name, _ in ledger):
        raise MigrationError(PRE_BASELINE_MESSAGE)
    version = max((entry[0] for entry in ledger), default=0)
    latest = migrations[-1].version
    if version > latest:
        message = f"database schema {version} is newer than this application ({latest})"
        raise MigrationError(message)
    if version and not ledger_matches([(number, checksum) for number, _, checksum in ledger], migrations):
        message = "an applied migration differs from the version shipped with this application"
        raise MigrationError(message)
    pending = [migration for migration in migrations if migration.version > version]
    if not pending:
        return MigrationReport(applied=(), backup=None)
    if version == 0 and _has_user_tables(database):
        message = "the database has tables but no migration ledger"
        raise MigrationError(message)

    try:
        backup.check_ready()
    except Exception as exc:
        message = f"no backup before the migration is possible: {exc}"
        raise MigrationError(message, migration=pending[0].label) from exc
    backup_path = None
    if version:
        try:
            backup_path = backup.create_pre_migration_backup(database, schema_version=version)
        except Exception as exc:
            message = f"the backup before the migration failed: {exc}"
            raise MigrationError(message, migration=pending[0].label) from exc

    database.execute(_LEDGER)
    for migration in pending:
        _apply(database, migration)
    return MigrationReport(applied=tuple(m.label for m in pending), backup=backup_path)


def _apply(database: Database, migration: Migration) -> None:
    try:
        with database.transaction() as conn:
            for statement in _statements(migration.sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                (migration.version, migration.name, migration.checksum, datetime.now(UTC).isoformat()),
            )
    except sqlite3.Error as exc:
        raise MigrationError(str(exc), migration=migration.label) from exc


def _statements(script: str) -> list[str]:
    """Split a script at statement ends; `complete_statement` also understands trigger bodies."""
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
    return statements


def _only_comments(text: str) -> bool:
    return all(not line.strip() or line.strip().startswith("--") for line in text.splitlines())


def _validate(migrations: tuple[Migration, ...]) -> None:
    if not migrations:
        message = "no migrations defined"
        raise MigrationError(message)
    for expected, migration in enumerate(migrations, start=1):
        if migration.version != expected:
            message = f"versions must be consecutive from 1, found {migration.version} at position {expected}"
            raise MigrationError(message, migration=migration.label)
        if not _NAME_PATTERN.fullmatch(migration.name):
            message = "the migration name must consist of a-z, 0-9 and underscore"
            raise MigrationError(message, migration=migration.label)


def ledger_is_pre_baseline(names: Iterable[str]) -> bool:
    """True when a ledger carries a name of the development migrations that the baseline replaced."""
    return any(name in PRE_BASELINE_LEDGER_NAMES for name in names)


def ledger_matches(applied: Sequence[tuple[int, str]], migrations: tuple[Migration, ...] = MIGRATIONS) -> bool:
    """The ledger (version, checksum pairs) must hold exactly the shipped prefix 1..current with shipped checksums."""
    shipped = migrations[: len(applied)]
    return len(applied) == len(shipped) and all(
        version == m.version and checksum == m.checksum
        for (version, checksum), m in zip(sorted(applied), shipped, strict=True)
    )


def _read_ledger(database: Database) -> list[tuple[int, str, str]]:
    if not _has_table(database, "schema_migrations"):
        return []
    rows = database.query_all("SELECT version, name, checksum FROM schema_migrations ORDER BY version")
    return [(row["version"], row["name"], row["checksum"]) for row in rows]


def _has_table(database: Database, name: str) -> bool:
    row = database.query_one("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
    return row is not None


def _has_user_tables(database: Database) -> bool:
    row = database.query_one(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name != 'schema_migrations'"
    )
    return row is not None
