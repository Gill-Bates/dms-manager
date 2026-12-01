#!/usr/bin/env python3
#
# tests/test_main_storage_check.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The server stops with one clear log line when the data directories are not writable (first start)."""

from __future__ import annotations

import base64
import logging
import os
from pathlib import Path

import pytest

from app import __main__ as entry
from app.adapters.imap_login import PORT_ENV as IMAP_PORT_ENV
from app.adapters.registry import MANAGED_DIR_ENV
from app.adapters.version_declaration import DIGEST_ENV, HOST_ENV, REVIEWED_RELEASES, VERSION_ENV
from app.config.volume import ManagedVolume
from app.db.sqlite.connection import InsecureDatabaseFileError
from app.db.sqlite.migrations import PRE_BASELINE_MESSAGE, MigrationError
from app.security.crypto import KEY_ENV as BACKUP_KEY_ENV
from app.startup import SESSION_KEY_ENV, StartupError


def test_unwritable_directory_ends_with_one_hint_and_no_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(entry.DATABASE_ENV, str(tmp_path / "data" / "manager.sqlite"))
    monkeypatch.setenv(entry.BACKUP_DIR_ENV, str(tmp_path / "backups"))
    (tmp_path / "backups").mkdir()
    monkeypatch.setattr(entry.os, "access", lambda path, _mode: Path(path) != tmp_path / "data")
    (tmp_path / "data").mkdir()
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.check_storage_access()
    assert stop.value.code == 1
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert str(tmp_path / "data" / "manager.sqlite") in message
    assert f"uid {os.geteuid()}" in message
    assert "dms-prepare" in message
    assert caplog.records[0].exc_info is None


@pytest.mark.parametrize(
    "error",
    [
        MigrationError("database schema 2 is newer than this application (1)"),
        MigrationError(PRE_BASELINE_MESSAGE),
        MigrationError("an applied migration differs from the version shipped with this application"),
        StartupError("no backup key"),
        InsecureDatabaseFileError("state.db is a symbolic link"),
    ],
)
def test_an_expected_startup_refusal_ends_with_one_log_line_and_no_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    def refuse() -> None:
        raise error

    monkeypatch.setattr(entry, "create_app", refuse)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.build_application()
    assert stop.value.code == 1
    assert [record.getMessage() for record in caplog.records] == [f"startup refused: {error}"]
    assert caplog.records[0].exc_info is None


@pytest.mark.parametrize("port", ["0", "65536", "99999", "imap", "-1", "9 3"])
def test_an_invalid_imap_port_in_productive_mode_stops_the_start_with_one_log_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, port: str
) -> None:
    managed = tmp_path / "managed"
    managed.mkdir()
    # The test directory is not the dms-prepare layout; its own error line would hide the one under test.
    monkeypatch.setattr(ManagedVolume, "layout_problem", lambda _volume: None)
    values = {
        entry.DATABASE_ENV: str(tmp_path / "manager.sqlite"),
        entry.BACKUP_DIR_ENV: str(tmp_path / "backups"),
        BACKUP_KEY_ENV: base64.b64encode(b"b" * 32).decode("ascii"),
        SESSION_KEY_ENV: "k8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe",
        MANAGED_DIR_ENV: str(managed),
        VERSION_ENV: "17.0.0",
        DIGEST_ENV: REVIEWED_RELEASES["17.0.0"],
        HOST_ENV: "dms.invalid",
        IMAP_PORT_ENV: port,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.build_application()
    assert stop.value.code == 1
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert messages[0].startswith("startup refused: ")
    assert IMAP_PORT_ENV in messages[0]
    assert caplog.records[0].exc_info is None


def test_writable_directories_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(entry.DATABASE_ENV, str(tmp_path / "new" / "manager.sqlite"))
    monkeypatch.setenv(entry.BACKUP_DIR_ENV, str(tmp_path / "new" / "backups"))
    entry.check_storage_access()


@pytest.mark.parametrize(
    ("root_level", "shown"), [(logging.WARNING, False), (logging.INFO, False), (logging.DEBUG, True)]
)
def test_request_access_lines_appear_only_at_debug(
    monkeypatch: pytest.MonkeyPatch, root_level: int, shown: bool
) -> None:
    monkeypatch.setattr(logging.getLogger(), "level", root_level)
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, "GET /ui/x 200", None, None)
    assert entry.AccessLogAsDebug().filter(record) is shown
    assert record.levelno == logging.DEBUG


def _stub_server(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    started: list[int] = []
    monkeypatch.setattr(entry, "build_application", lambda: None)
    monkeypatch.setattr(entry.uvicorn, "run", lambda *_args, port, **_kwargs: started.append(port))
    monkeypatch.setattr(entry.LineLog, "setup", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(entry, "print_banner", lambda: None)
    return started


def test_an_unusable_data_directory_ends_with_one_log_line_and_no_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the data directory should be")
    monkeypatch.setenv(entry.DATA_DIR_ENV, str(blocker / "data"))
    monkeypatch.delenv(entry.DATABASE_ENV, raising=False)
    started = _stub_server(monkeypatch)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.main()
    assert stop.value.code == 1
    assert not started
    assert len(caplog.records) == 1
    assert caplog.records[0].getMessage().startswith("startup refused: ")
    assert str(blocker) in caplog.records[0].getMessage()
    assert caplog.records[0].exc_info is None


def test_a_denied_directory_creation_is_a_controlled_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def deny(self: Path, *_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setenv(entry.DATA_DIR_ENV, str(tmp_path / "data"))
    monkeypatch.delenv(entry.DATABASE_ENV, raising=False)
    monkeypatch.setattr(Path, "mkdir", deny)
    _stub_server(monkeypatch)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.main()
    assert stop.value.code == 1
    assert "Permission denied" in caplog.records[0].getMessage()


def test_missing_parent_directories_of_the_data_directory_are_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(entry.DATA_DIR_ENV, str(tmp_path / "a" / "b" / "data"))
    monkeypatch.delenv(entry.DATABASE_ENV, raising=False)
    monkeypatch.delenv(entry.BACKUP_DIR_ENV, raising=False)
    _stub_server(monkeypatch)
    entry.main()
    assert (tmp_path / "a" / "b" / "data" / "sqlite").is_dir()


@pytest.mark.parametrize("port", ["abc", "", "0", "65536", "-1", "80.5"])
def test_an_invalid_port_ends_with_one_log_line_and_no_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, port: str
) -> None:
    monkeypatch.setenv(entry.DATABASE_ENV, str(tmp_path / "manager.sqlite"))
    monkeypatch.setenv(entry.BACKUP_DIR_ENV, str(tmp_path / "backups"))
    monkeypatch.setenv(entry.PORT_ENV, port)
    started = _stub_server(monkeypatch)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.main()
    assert stop.value.code == 1
    assert not started
    assert [record.getMessage() for record in caplog.records] == [
        f"startup refused: {entry.PORT_ENV} must be a port number between 1 and 65535"
    ]


def test_a_valid_port_is_passed_to_the_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(entry.DATABASE_ENV, str(tmp_path / "manager.sqlite"))
    monkeypatch.setenv(entry.BACKUP_DIR_ENV, str(tmp_path / "backups"))
    monkeypatch.setenv(entry.PORT_ENV, "8443")
    started = _stub_server(monkeypatch)
    entry.main()
    assert started == [8443]


def test_a_blank_database_setting_is_refused_before_any_directory_is_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(entry.DATABASE_ENV, " ")
    monkeypatch.setenv(entry.DATA_DIR_ENV, str(tmp_path / "data"))
    _stub_server(monkeypatch)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as stop:
        entry.main()
    assert stop.value.code == 1
    assert entry.DATABASE_ENV in caplog.records[0].getMessage()
    assert not (tmp_path / "data").exists()
