#!/usr/bin/env python3
#
# tests/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared fixtures: a private SQLite database, a key ring, a backup service and a served executor."""

from __future__ import annotations

import shutil
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from gillbates_geoip import GeoIPDatabases

from app.db.sqlite.connection import Database
from app.db.sqlite.schema import initialize_schema
from app.executor_link import DATA_DIR_ENV, RUN_DIR_ENV
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupService
from tests.executor_world import ExecutorWorld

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
def database(raw_database: Database) -> Database:
    """A database at the current schema."""
    initialize_schema(raw_database)
    return raw_database


class _IdleUpdater:
    def stop(self) -> None:
        pass


@pytest.fixture(autouse=True)
def no_geoip_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app lifespan starts the GeoIP updater; tests must neither use the network nor share the temp directory."""
    monkeypatch.setattr(GeoIPDatabases, "start_auto_update", lambda *_args, **_kwargs: _IdleUpdater())


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A private directory with a short path: a Unix socket path is limited to about 108 bytes."""
    path = Path(tempfile.mkdtemp(prefix="dms-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def executor_world(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ExecutorWorld]:
    """A served executor; the environment points every default ExecutorLink at it."""
    world = ExecutorWorld(short_dir)
    world.serve()
    monkeypatch.setenv(RUN_DIR_ENV, str(world.paths.run_dir))
    monkeypatch.setenv(DATA_DIR_ENV, str(world.paths.data_dir))
    try:
        yield world
    finally:
        world.stop()


@pytest.fixture
def silent_executor(short_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A socket that accepts connections (backlog) but never answers, like an executor busy in a wrapper run."""
    run_dir = short_dir / "busy"
    run_dir.mkdir()
    monkeypatch.setenv(RUN_DIR_ENV, str(run_dir))
    monkeypatch.setenv(DATA_DIR_ENV, str(short_dir / "data"))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(run_dir / "executor.sock"))
        server.listen(8)
        yield run_dir
