#!/usr/bin/env python3
#
# tests/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared fixtures: a private SQLite database, a key ring and a backup service."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.db.sqlite.connection import Database
from app.db.sqlite.migrations import migrate
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupService

KEY_TEXT = "q83vEjQ0cWt1b0gk3Cj2mXxY0rVfS6dUo1nZ9aHhP4A="
OTHER_KEY_TEXT = "7mYb3VtKq0oXr2NfD8uLwE5sGzJc1HaPiT6yBvQxRk4="


@pytest.fixture
def keyring() -> KeyRing:
    return KeyRing(EncryptionKey.from_text(KEY_TEXT))


@pytest.fixture
def backup_dir(tmp_path: Path) -> Path:
    return tmp_path / "backups"


@pytest.fixture
def raw_database(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "state.db")
    yield database
    database.close()


@pytest.fixture
def backup_service(raw_database: Database, backup_dir: Path, keyring: KeyRing) -> BackupService:
    return BackupService(raw_database, BackupConfig(backup_dir, keyring, app_version="0.1.0"))


@pytest.fixture
def database(raw_database: Database, backup_service: BackupService) -> Database:
    """A database at the current schema."""
    migrate(raw_database, backup_service)
    return raw_database
