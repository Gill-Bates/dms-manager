#!/usr/bin/env python3
#
# app/config/volume.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Writer for the managed M2b volume: own lock file, ledger hash, compare-and-swap (gate operations 8 and 10).

Proven by the gate for DMS 17.0.0: the volume is mounted read-only with nosymfollow into DMS, so DMS
cannot write or redirect it. Writers that follow this protocol serialize on the lock file; a writer
that does not (a host administrator) is detected by the ledger hash and by the exchange check. A
privileged host administrator stays outside the model.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import os
import secrets
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.config.manager import ConfigManagerError, ConflictError, UnsafeTargetError

LOCK_NAME = ".manager.lock"
FILE_MODE = 0o644
_AT_FDCWD = -100
_RENAME_EXCHANGE = 2
_LOCK_POLL_SECONDS = 0.05
ABSENT_HASH = "absent"
_libc = ctypes.CDLL(None, use_errno=True)


class VolumeJournal(Protocol):
    """Where the volume records previous content and the hash its last write left behind."""

    def last_known(self, name: str) -> str | None: ...

    def record_before(self, change_set_id: int, name: str, content: bytes | None) -> None: ...

    def record_after(self, change_set_id: int, name: str, digest: str) -> None: ...

    def last_change_set(self, name: str) -> int | None: ...


@dataclass(frozen=True)
class ExternalChange:
    """A managed file whose content differs from what the last manager write left behind."""

    name: str
    recorded: str
    found: str


class ExternalChangeError(ConflictError):
    """The file differs from what the last manager write left; nothing was written or adopted."""

    def __init__(self, name: str) -> None:
        super().__init__(name, "the file differs from the last state the manager wrote (external change)")


class SnapshotScopeError(ConfigManagerError):
    """A journaled volume was written outside a change set; nothing was written."""

    def __init__(self, name: str) -> None:
        super().__init__(f"{name}: a write needs a change set for its snapshot")


class LockTimeoutError(Exception):
    """The lock file stayed taken; nothing was changed."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"the volume lock was not available within {seconds:g} s")


def _exchange(first: Path, second: Path) -> None:
    if _libc.renameat2(_AT_FDCWD, os.fsencode(first), _AT_FDCWD, os.fsencode(second), _RENAME_EXCHANGE) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), str(second))


def _digest(content: bytes | None) -> str:
    return ABSENT_HASH if content is None else hashlib.sha256(content).hexdigest()


class ManagedVolume:
    """The managed directory; every write goes through :meth:`update`."""

    def __init__(
        self,
        root: Path,
        files: Collection[str],
        *,
        lock_timeout: float = 10.0,
        journal: VolumeJournal | None = None,
    ) -> None:
        self._root = root
        self._files = tuple(sorted(files))
        self._lock_timeout = lock_timeout
        self._journal = journal
        self._ledger: dict[str, str] = {}
        self._scope = threading.Lock()
        self._change_set: int | None = None

    @property
    def files(self) -> tuple[str, ...]:
        return self._files

    def read(self, name: str) -> str:
        """Content of a managed file; a missing file reads as empty text."""
        content = self._read_bytes(name)
        return "" if content is None else content.decode("utf-8")

    def fingerprint(self) -> str:
        """Hash over the content hashes of all managed files; an external edit changes it."""
        parts = (f"{name}:{_digest(self._read_bytes(name))}" for name in self._files)
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    @contextmanager
    def change_set(self, change_set_id: int) -> Iterator[None]:
        """Name the change set that snapshots the writes made inside this block.

        Blocks serialize; a handler still running after the block ended has no change set and
        cannot write on a journaled volume.
        """
        with self._scope:
            self._change_set = change_set_id
            try:
                yield
            finally:
                self._change_set = None

    def update(self, name: str, change: Callable[[str], str]) -> None:
        """Apply ``change`` to the text of ``name`` and swap the result in.

        With a journal, the first update of a file in this process compares the content found with
        the hash the last manager write left; a difference is an external change and is not adopted.
        Without a recorded write the content found becomes the baseline.

        Raises:
            ExternalChangeError: the content differs from the last recorded manager write.
            ConflictError: the content differs from the ledger before or at the swap; the foreign
                content is left in place.
            SnapshotScopeError: a journaled volume was written outside :meth:`change_set`.
            LockTimeoutError: another writer holds the lock.
        """
        path = self._path(name)
        change_set_id = self._change_set
        if self._journal is not None and change_set_id is None:
            raise SnapshotScopeError(name)
        with self._locked():
            current = self._read_bytes(name)
            expected = self._baseline(name, _digest(current))
            if _digest(current) != expected:
                raise ConflictError(name, "the file changed outside the manager")
            text = change("" if current is None else current.decode("utf-8"))
            if self._journal is not None and change_set_id is not None:
                self._journal.record_before(change_set_id, name, current)
            temporary = self._write_temporary(text.encode("utf-8"))
            try:
                self._commit(name, path, temporary, expected)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
            written = _digest(text.encode("utf-8"))
            self._ledger[name] = written
            if self._journal is not None and change_set_id is not None:
                self._journal.record_after(change_set_id, name, written)

    def accept_external_change(self, name: str) -> None:
        """Take the content found as the new baseline after an operator decided on an external change."""
        change_set_id = self._change_set
        if self._journal is None or change_set_id is None:
            raise SnapshotScopeError(name)
        with self._locked():
            digest = _digest(self._read_bytes(name))
            self._journal.record_after(change_set_id, name, digest)
            self._ledger[name] = digest

    def external_changes(self) -> list[ExternalChange]:
        """Files that differ from the last manager write; read-only, nothing is adopted or written.

        A file without a recorded manager write has no baseline and is not listed.
        """
        changes = []
        for name in self._files:
            recorded = self._ledger.get(name)
            if recorded is None and self._journal is not None:
                recorded = self._journal.last_known(name)
            found = _digest(self._read_bytes(name))
            if recorded is not None and recorded != found:
                changes.append(ExternalChange(name, recorded, found))
        return changes

    def accept_external_changes(self, names: Collection[str]) -> list[str]:
        """Take the content found as the new baseline after an operator decision; returns the files adopted.

        The new baseline is recorded under the change set of the write it replaces, so no new change set is needed.
        """
        accepted = []
        with self._locked():
            for change in self.external_changes():
                if change.name not in names:
                    continue
                digest = change.found
                if self._journal is not None:
                    owner = self._journal.last_change_set(change.name)
                    if owner is None or digest == ABSENT_HASH:
                        continue
                    self._journal.record_after(owner, change.name, digest)
                self._ledger[change.name] = digest
                accepted.append(change.name)
        return accepted

    def _baseline(self, name: str, found: str) -> str:
        known = self._ledger.get(name)
        if known is not None:
            return known
        recorded = None if self._journal is None else self._journal.last_known(name)
        if recorded is not None and recorded != found:
            raise ExternalChangeError(name)
        self._ledger[name] = found
        return found

    def _commit(self, name: str, path: Path, temporary: Path, expected: str) -> None:
        if expected == ABSENT_HASH:
            # link() fails when a foreign writer created the file in the meantime.
            try:
                os.link(temporary, path)
            except FileExistsError as exc:
                raise ConflictError(name, "the file was created outside the manager") from exc
            temporary.unlink()
            return
        _exchange(temporary, path)
        displaced = _digest(temporary.read_bytes())
        if displaced != expected:
            _exchange(temporary, path)
            temporary.unlink()
            raise ConflictError(name, "the file changed between the check and the swap")
        temporary.unlink()

    def _write_temporary(self, content: bytes) -> Path:
        temporary = self._root / f".mgr-{secrets.token_hex(8)}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, FILE_MODE)
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), FILE_MODE)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        return temporary

    def _read_bytes(self, name: str) -> bytes | None:
        path = self._path(name)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.EMLINK}:
                message = f"{name} is a symbolic link"
                raise UnsafeTargetError(message) from exc
            raise
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read()

    def _path(self, name: str) -> Path:
        if name not in self._files:
            message = f"{name!r} is not a managed file name"
            raise UnsafeTargetError(message)
        return self._root / name

    @contextmanager
    def _locked(self) -> Iterator[None]:
        # flock on the data file would not survive the rename that swaps its inode.
        deadline = time.monotonic() + self._lock_timeout
        with (self._root / LOCK_NAME).open("a") as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise LockTimeoutError(self._lock_timeout) from None
                    time.sleep(_LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
