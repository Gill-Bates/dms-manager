#!/usr/bin/env python3
#
# app/__main__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Start the application with Uvicorn: ``python -m app``."""

from __future__ import annotations

import logging
import os
import signal
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from gillbates_logging import LineLog
from gillbates_shutdown_handler import chain_signal_handlers

from .container import BACKUP_DIR_ENV, DATABASE_ENV, MAX_PORT, check_database_setting
from .db.sqlite.connection import DatabaseBrokenError, InsecureDatabaseFileError
from .db.sqlite.migrations import MigrationError
from .main import create_app
from .settings.banner import print_banner
from .startup import StartupError

LOG_LEVEL_ENV = "DMS_MANAGER_LOG_LEVEL"
DEFAULT_LOG_LEVEL = "WARNING"
DATA_DIR_ENV = "DMS_MANAGER_DATA_DIR"
HOST_ENV = "DMS_MANAGER_HOST"
PORT_ENV = "DMS_MANAGER_PORT"
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_log = logging.getLogger(__name__)


def _log_signal(signum: int) -> None:
    _log.info("received %s", signal.Signals(signum).name)


def _default_data_paths() -> None:
    """Default the database and backup paths below DMS_MANAGER_DATA_DIR or <project root>/data.

    Paths already set win, as in the container image; the factory reads os.environ.
    """
    check_database_setting(os.environ)
    data_dir = Path(os.environ.get(DATA_DIR_ENV) or _PROJECT_ROOT / "data")
    # Only create the directory when used: the image's root filesystem is read-only.
    if DATABASE_ENV not in os.environ:
        (data_dir / "sqlite").mkdir(parents=True, exist_ok=True, mode=0o700)
        os.environ[DATABASE_ENV] = str(data_dir / "sqlite" / "dms-manager.sqlite")
    os.environ.setdefault(BACKUP_DIR_ENV, str(data_dir / "backups"))


def _bind_port() -> int:
    text = os.environ.get(PORT_ENV, "8000").strip()
    try:
        port = int(text)
    except ValueError:
        port = 0
    if not 1 <= port <= MAX_PORT:
        message = f"{PORT_ENV} must be a port number between 1 and {MAX_PORT}"
        raise StartupError(message)
    return port


def _writable_target(path: Path, *, is_file: bool) -> Path | None:
    """The path that blocks writing ``path``, or None; a missing path needs a writable existing parent."""
    if path.exists():
        needed = os.R_OK | os.W_OK if is_file else os.W_OK | os.X_OK
        return None if os.access(path, needed) else path
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return None if os.access(parent, os.W_OK | os.X_OK) else parent


def check_storage_access() -> None:
    """Stop with one log line, not a traceback, when the data directories are not writable for this user."""
    targets = (
        (Path(os.environ[DATABASE_ENV]), True),
        (Path(os.environ[BACKUP_DIR_ENV]), False),
    )
    for path, is_file in targets:
        blocked = _writable_target(path, is_file=is_file)
        if blocked is not None:
            _log.error(
                "cannot write %s as uid %d: permission denied on %s; run the dms-prepare job "
                "(docker compose up -d) to prepare the directories",
                path,
                os.geteuid(),
                blocked,
            )
            sys.exit(1)


def build_application() -> FastAPI:
    """Build the app before Uvicorn starts; an expected startup refusal ends with one log line, not a traceback."""
    try:
        return create_app()
    except (MigrationError, StartupError, InsecureDatabaseFileError, DatabaseBrokenError) as error:
        _log.error("startup refused: %s", error)
        sys.exit(1)


class AccessLogAsDebug(logging.Filter):
    """Uvicorn logs every request at INFO; demote it to DEBUG so polling does not flood the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.levelno, record.levelname = logging.DEBUG, logging.getLevelName(logging.DEBUG)
        return logging.getLogger().getEffectiveLevel() <= logging.DEBUG


def main() -> None:
    """Run the ASGI server; the bind address comes from the environment, loopback by default."""
    print_banner()
    LineLog("dms-manager").setup(os.environ.get(LOG_LEVEL_ENV, DEFAULT_LOG_LEVEL))
    logging.getLogger("uvicorn.access").addFilter(AccessLogAsDebug())
    try:
        _default_data_paths()
        port = _bind_port()
    except (OSError, StartupError) as error:
        _log.error("startup refused: %s", error)
        sys.exit(1)
    check_storage_access()
    host = os.environ.get(HOST_ENV, "127.0.0.1")
    # Uvicorn takes over SIGINT/SIGTERM while serving and re-raises them afterwards, which reaches this hook.
    restore = chain_signal_handlers(_log_signal)
    try:
        # log_config=None lets the uvicorn loggers propagate to the root logger set up above.
        # The application resolves forwarded headers against DMS_MANAGER_TRUSTED_PROXIES.
        uvicorn.run(build_application(), host=host, port=port, log_config=None, proxy_headers=False)
    finally:
        restore()


if __name__ == "__main__":
    main()
