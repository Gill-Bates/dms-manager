#!/usr/bin/env python3
#
# tests/db/test_schema.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Direct creation of the current SQLite schema without an upgrade path."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db.sqlite.connection import Database
from app.db.sqlite.schema import DatabaseSchemaError, initialize_schema, schema_matches_current


def test_an_empty_database_gets_the_current_schema_without_a_migration_ledger(raw_database: Database) -> None:
    initialize_schema(raw_database)

    connection = sqlite3.connect(raw_database.path)
    try:
        assert schema_matches_current(connection)
    finally:
        connection.close()
    tables = {row["name"] for row in raw_database.query_all("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "app_users" in tables
    assert "desired_state_snapshots" in tables
    assert "schema_migrations" not in tables
    assert "start_setting_generations" in tables
    strict = raw_database.query_one("SELECT strict FROM pragma_table_list('start_setting_generations')")
    assert strict is not None
    assert strict["strict"] == 1
    assert "kind" in {
        row["name"] for row in raw_database.query_all("SELECT name FROM pragma_table_info('change_items')")
    }


def test_the_current_schema_can_be_opened_again_without_changing_data(raw_database: Database) -> None:
    initialize_schema(raw_database)
    raw_database.execute("INSERT INTO settings_values (key, value, updated_at) VALUES ('marker', 'keep', 'now')")

    initialize_schema(raw_database)

    assert raw_database.query_one("SELECT value FROM settings_values WHERE key = 'marker'")["value"] == "keep"


def test_an_incompatible_existing_database_is_refused_without_changes(raw_database: Database) -> None:
    raw_database.execute("CREATE TABLE old_state (value TEXT NOT NULL)")
    raw_database.execute("INSERT INTO old_state VALUES ('keep')")

    content_before = Path(raw_database.path).read_bytes()

    with pytest.raises(DatabaseSchemaError, match="no upgrade path") as refusal:
        initialize_schema(raw_database)

    # Requirement 6.6: the refusal names the reason and the documented way, a fresh manager database.
    message = str(refusal.value)
    assert str(raw_database.path) in message
    assert "fresh manager database" in message
    assert "release notes" in message
    assert Path(raw_database.path).read_bytes() == content_before
    assert {row["name"] for row in raw_database.query_all("SELECT name FROM sqlite_master WHERE type = 'table'")} == {
        "old_state"
    }
    assert raw_database.query_one("SELECT value FROM old_state")["value"] == "keep"


def test_a_database_with_the_schema_before_the_generations_and_item_kind_is_refused_without_changes(
    raw_database: Database,
) -> None:
    initialize_schema(raw_database)
    raw_database.execute("DROP TABLE start_setting_generations")
    raw_database.execute("ALTER TABLE change_items DROP COLUMN kind")
    raw_database.execute("INSERT INTO settings_values (key, value, updated_at) VALUES ('marker', 'keep', 'now')")
    content_before = Path(raw_database.path).read_bytes()

    with pytest.raises(DatabaseSchemaError, match="no upgrade path"):
        initialize_schema(raw_database)

    assert Path(raw_database.path).read_bytes() == content_before
    tables = {row["name"] for row in raw_database.query_all("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "start_setting_generations" not in tables
    assert raw_database.query_one("SELECT value FROM settings_values WHERE key = 'marker'")["value"] == "keep"
