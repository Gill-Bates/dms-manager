#!/usr/bin/env python3
#
# tests/test_main_storage_check.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The server stops with one clear log line when the data directories are not writable (first start)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from app import __main__ as entry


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
    assert "dms-bootstrap" in message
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
