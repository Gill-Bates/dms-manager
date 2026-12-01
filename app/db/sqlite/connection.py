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
import errno
import fcntl
import logging
import os
import sqlite3
import stat
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_BUSY_TIMEOUT_MS = 5000
_MEMORY = ":memory:"
_PRIVATE_FILE_MODE = 0o600
_GROUP_OTHER_BITS = 0o077


class InsecureDatabaseFileError(RuntimeError):
    """The database file or its directory is not private; it holds password hashes and key references."""


class DatabaseBrokenError(RuntimeError):
    """A failed COMMIT left the connection in an unknown state; it must not be used again."""


type SqlParams = Sequence[Any] | dict[str, Any]


class Database:
    """Serialized SQLite access with explicit transactions."""

    def __init__(self, path: Path | str, *, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._depth = 0
        self._broken = False
        self._maintenance_depth = 0
        self._closed = False
        descriptor = self._open_checked_file() if self.path != _MEMORY else None
        try:
            # isolation_level=None: transactions are opened and closed explicitly below.
            self._conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            try:
                self._conn.row_factory = sqlite3.Row
                self._conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
                self._conn.execute("PRAGMA foreign_keys = ON")
                if descriptor is not None:
                    self._enable_wal()
                    self._verify_same_file(descriptor)
                self._conn.execute("PRAGMA synchronous = FULL")
            except BaseException:
                self._conn.close()
                raise
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _open_checked_file(self) -> int:
        """Create or open the file without following a symlink and check type, owner, mode and directory."""
        # Create the file private from the start: it holds password hashes and key references.
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            descriptor = os.open(self.path, flags, _PRIVATE_FILE_MODE)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                message = f"{self.path} is a symbolic link; the database must be a regular file"
                raise InsecureDatabaseFileError(message) from exc
            raise
        try:
            self._check_file(os.fstat(descriptor))
            self._check_directory(Path(self.path).absolute().parent)
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    def _check_file(self, info: os.stat_result) -> None:
        if not stat.S_ISREG(info.st_mode):
            message = f"{self.path} is not a regular file"
            raise InsecureDatabaseFileError(message)
        if info.st_uid != os.geteuid():
            message = f"{self.path} is owned by uid {info.st_uid}, not by the running user"
            raise InsecureDatabaseFileError(message)
        actual_mode = stat.S_IMODE(info.st_mode)
        if actual_mode & _GROUP_OTHER_BITS:
            message = f"{self.path} has mode {actual_mode:03o}; group and others must have no access (expected 600)"
            raise InsecureDatabaseFileError(message)

    @staticmethod
    def _check_directory(directory: Path) -> None:
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode):
            message = f"{directory} is not a directory"
            raise InsecureDatabaseFileError(message)
        if info.st_uid not in (0, os.geteuid()):
            message = f"{directory} is owned by uid {info.st_uid}; expected root or the running user"
            raise InsecureDatabaseFileError(message)
        shared = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        if shared and not info.st_mode & stat.S_ISVTX:
            message = f"{directory} is writable by group or others without the sticky bit"
            raise InsecureDatabaseFileError(message)

    def _verify_same_file(self, descriptor: int) -> None:
        """SQLite reopens the path; fail when it no longer names the file that was checked."""
        checked = os.fstat(descriptor)
        current = os.lstat(self.path)
        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (checked.st_dev, checked.st_ino):
            message = f"{self.path} was replaced while it was opened"
            raise InsecureDatabaseFileError(message)

    def _enable_wal(self) -> None:
        # SQLite answers with the mode it kept, e.g. "delete" on a filesystem without shared memory.
        mode = self._conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            self._conn.close()
            message = f"{self.path} cannot use the WAL journal mode (SQLite kept {mode!r})"
            raise sqlite3.OperationalError(message)

    def close(self) -> None:
        """Fold the WAL into the database file and close the connection; a second call does nothing."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self.path != _MEMORY:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                logger.exception("the final WAL checkpoint failed; the WAL file stays for the next start")
            finally:
                self._conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One transaction for one coherent change; nested use becomes a savepoint."""
        with self._lock:
            self._ensure_usable()
            outer = self._depth == 0
            savepoint = f"sp_{self._depth}"
            self._conn.execute("BEGIN IMMEDIATE" if outer else f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield self._conn
            except BaseException:
                self._depth -= 1
                self._abort(outer, savepoint)
                raise
            self._depth -= 1
            try:
                self._conn.execute("COMMIT" if outer else f"RELEASE {savepoint}")
            except BaseException:
                self._abort(outer, savepoint)
                raise

    def _abort(self, outer: bool, savepoint: str) -> None:
        """Undo an open transaction or savepoint; a cleanup that fails marks the connection unusable."""
        try:
            if outer:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
            else:
                self._conn.execute(f"ROLLBACK TO {savepoint}")
                self._conn.execute(f"RELEASE {savepoint}")
        except sqlite3.Error:
            logger.exception("the rollback failed; the database connection is no longer usable")
            self._broken = True
        if outer and self._conn.in_transaction:
            self._broken = True

    def _ensure_usable(self) -> None:
        if self._broken:
            message = "the database connection is unusable after a failed transaction end; restart the application"
            raise DatabaseBrokenError(message)

    def execute(self, sql: str, params: SqlParams = ()) -> sqlite3.Cursor:
        """Run one statement; inside `transaction()` it takes part in it, outside it commits alone."""
        with self._lock:
            self._ensure_usable()
            return self._conn.execute(sql, params)

    def query_all(self, sql: str, params: SqlParams = ()) -> list[sqlite3.Row]:
        with self._lock:
            self._ensure_usable()
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: SqlParams = ()) -> sqlite3.Row | None:
        with self._lock:
            self._ensure_usable()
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

    @contextlib.contextmanager
    def maintenance_lock(self) -> Iterator[None]:
        """Exclusive maintenance operation (re-entrant): the connection lock plus a file lock other processes honour."""
        with self._lock:
            if self.path == _MEMORY or self._maintenance_depth:
                self._maintenance_depth += 1
                try:
                    yield
                finally:
                    self._maintenance_depth -= 1
                return
            descriptor = os.open(
                f"{self.path}.maintenance.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, _PRIVATE_FILE_MODE
            )
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                self._maintenance_depth = 1
                yield
            finally:
                self._maintenance_depth = 0
                os.close(descriptor)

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
