#!/usr/bin/env python3
#
# tests/executor_world.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""A real Privileged_Executor on a real Unix socket below a temporary directory, for tests of the manager side.

Supervisord is replaced by a recorder. The gate against the real image proves the same path with the real
supervisor, wrappers and file system.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

from app.adapters.v17 import MANAGED_FILES
from app.executor_link import ExecutorLink
from app.provisioning.master import build_master, store_secret

EXECUTOR_SOURCE = Path(__file__).resolve().parents[1] / "docker" / "image" / "executor.py"
ME = os.getuid()
RUNNING = "mailserver   RUNNING   pid 42, uptime 0:00:05\n"
STOPPED = "mailserver   STOPPED   Not started\n"


def _load(name: str, path: Path) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(EXECUTOR_SOURCE.parent))
executor_module = _load("executor_under_test", EXECUTOR_SOURCE)


class RecordingSupervisor:
    def __init__(self) -> None:
        self.state = STOPPED
        self.starts = 0

    def status(self, program: str | None = None) -> str:
        return self.state if program in (None, "mailserver") else ""

    def start_mailserver(self) -> int:
        self.starts += 1
        self.state = RUNNING
        return 0


class ExecutorWorld:
    """The executor, a link to it and the directories of the wizard's writer, all below ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        # The socket sits in a short directory: a Unix socket path is limited to about 108 bytes.
        self._socket_dir = Path(tempfile.mkdtemp(prefix="ex-", dir="/tmp"))
        self.supervisor = RecordingSupervisor()
        self.paths = executor_module.Paths(
            run_dir=self._socket_dir / "r",
            managed_dir=root / "managed",
            data_dir=root / "data",
            tls_dir=root / "tls",
            tls_group=os.getgid(),
            managed_group=os.getgid(),
        )
        for directory in (
            self.paths.run_dir,
            self.paths.active,
            self.paths.staging,
            self.paths.tls_staging,
            self.paths.managed_staging,
            root / "tls",
            root / "secrets",
        ):
            directory.mkdir(parents=True)
            directory.chmod(0o755)
        self.paths.staging.chmod(0o700)
        self.paths.tls_staging.chmod(0o700)
        self.paths.managed_staging.chmod(0o700)
        (root / "config").mkdir()
        self.paths.managed_dir.mkdir(exist_ok=True)
        for name in MANAGED_FILES:  # the image bootstrap creates these before the wizard runs
            (self.paths.managed_dir / name).touch(mode=0o640)
        store_secret(root / "secrets", build_master(), uid=os.getuid(), gid=os.getgid())
        self.executor = executor_module.Executor(
            self.paths,
            allowed_uids=frozenset({ME}),
            staging_owner=ME,
            active_owner=ME,
            supervisor=self.supervisor,
        )
        self.link = ExecutorLink(run_dir=self.paths.run_dir, data_dir=self.paths.data_dir, timeout=5.0)
        self.server: socket.socket | None = None
        self.thread: threading.Thread | None = None

    def serve(self) -> None:
        self.server = executor_module.open_socket(self.paths, group=os.getgid(), owner=ME)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        while self.server is not None:
            try:
                connection, _address = self.server.accept()
            except OSError:
                return
            executor_module.serve_connection(self.executor, connection)

    def stop(self) -> None:
        server, self.server = self.server, None
        if server is not None:
            server.shutdown(socket.SHUT_RDWR)
            server.close()
        if self.thread is not None:
            self.thread.join()
        shutil.rmtree(self._socket_dir, ignore_errors=True)

    def write_failure_state(self, message: str = "Invalid value for LOGROTATE_INTERVAL!") -> None:
        state: dict[str, Any] = {
            "phase": "stopped",
            "message": message,
            "time": "2026-12-09T15:00:00+00:00",
            "programs": {},
        }
        self.paths.failure_state.write_text(json.dumps(state))
