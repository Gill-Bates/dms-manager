#!/usr/bin/env python3
#
# app/db/sqlite/connection.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""SQLite connection: WAL, busy timeout, foreign keys, serialized access, one transaction per change.

All access goes through one connection guarded by one re-entrant lock. SQLite allows one writer
anyway; the lock makes the serialization explicit and keeps a transaction from interleaving with
another thread (Requirement 41.2).
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import stat
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

DEFAULT_BUSY_TIMEOUT_MS = 5000
_MEMORY = ":memory:"
_PRIVATE_FILE_MODE = 0o600
_GROUP_OTHER_BITS = 0o077


class InsecureDatabaseFileError(RuntimeError):
    """An existing database file is accessible to group or others; it holds password hashes and key references."""


type SqlParams = Sequence[Any] | dict[str, Any]


class Database:
    """Serialized SQLite access with explicit transactions."""

    def __init__(self, path: Path | str, *, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._depth = 0
        if self.path != _MEMORY:
            # Create the file private from the start: it holds password hashes and key references.
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, _PRIVATE_FILE_MODE)
            try:
                actual_mode = stat.S_IMODE(os.fstat(descriptor).st_mode)
            finally:
                os.close(descriptor)
            if actual_mode & _GROUP_OTHER_BITS:
                message = f"{self.path} has mode {actual_mode:03o}; group and others must have no access (expected 600)"
                raise InsecureDatabaseFileError(message)
        # isolation_level=None: transactions are opened and closed explicitly below.
        self._conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != _MEMORY:
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = FULL")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One transaction for one coherent change; nested use becomes a savepoint."""
        with self._lock:
            outer = self._depth == 0
            savepoint = f"sp_{self._depth}"
            self._conn.execute("BEGIN IMMEDIATE" if outer else f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield self._conn
            except BaseException:
                self._depth -= 1
                self._conn.execute("ROLLBACK" if outer else f"ROLLBACK TO {savepoint}")
                if not outer:
                    self._conn.execute(f"RELEASE {savepoint}")
                raise
            else:
                self._depth -= 1
                self._conn.execute("COMMIT" if outer else f"RELEASE {savepoint}")

    def execute(self, sql: str, params: SqlParams = ()) -> sqlite3.Cursor:
        """Run one statement; inside `transaction()` it takes part in it, outside it commits alone."""
        with self._lock:
            return self._conn.execute(sql, params)

    def query_all(self, sql: str, params: SqlParams = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: SqlParams = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def online_backup(self, target: Path) -> None:
        """Consistent copy of the live database into a new private file (shared with Task 13)."""
        with self._lock:
            online_backup(self._conn, target)

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the connection lock so that no other thread reads or writes in between."""
        with self._lock:
            yield

    def replace_contents(self, source: Path) -> None:
        """Replace the whole content with a verified database file in one backup-API transaction."""
        with self._lock:
            if self._depth:
                message = "the contents cannot be replaced inside a transaction"
                raise RuntimeError(message)
            origin = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
            try:
                origin.backup(self._conn)
            finally:
                origin.close()
            if self.path != _MEMORY:
                self._conn.execute("PRAGMA journal_mode = WAL")


def online_backup(source: sqlite3.Connection, target: Path) -> None:
    """Copy `source` into `target` with the SQLite online backup API; the result is one private file."""
    descriptor = os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL, _PRIVATE_FILE_MODE)
    os.close(descriptor)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
        # A copy of a WAL database stays a single file only in rollback-journal mode.
        destination.execute("PRAGMA journal_mode = DELETE")
    except BaseException:
        destination.close()
        target.unlink(missing_ok=True)
        raise
    destination.close()
