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

The protected quota file does not depend on nosymfollow: the root-owned sticky directory that dms-prepare
creates is what stops the manager from removing or replacing it (see app.config.inplace).
"""

from __future__ import annotations

import contextvars
import ctypes
import errno
import fcntl
import hashlib
import logging
import os
import secrets
import stat
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.config import inplace
from app.config.inplace import InPlaceError, PendingWrite, ProtectedFiles
from app.config.manager import ConfigManagerError, ConflictError, UnsafeTargetError

LOCK_NAME = ".manager.lock"
FILE_MODE = 0o644
_AT_FDCWD = -100
_RENAME_EXCHANGE = 2
_LOCK_POLL_SECONDS = 0.05
ABSENT_HASH = "absent"
_libc = ctypes.CDLL(None, use_errno=True)
log = logging.getLogger("app.config.volume")


class VolumeJournal(Protocol):
    """Where the volume records previous content and the hash its last write left behind."""

    def last_known(self, name: str) -> str | None: ...

    def record_before(self, change_set_id: int, name: str, content: bytes | None) -> None: ...

    def record_after(self, change_set_id: int, name: str, digest: str) -> None: ...

    def last_change_set(self, name: str) -> int | None: ...


class _ChangeSetScope:
    """One :meth:`ManagedVolume.change_set` block; closed when the block ends."""

    def __init__(self, change_set_id: int) -> None:
        self.change_set_id = change_set_id
        self.open = True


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
        in_place: ProtectedFiles | None = None,
    ) -> None:
        """``in_place`` names the protected files written in place (NOT atomic, see app.config.inplace).

        Each value validates the complete new text before anything is written. A protected file must already
        exist as a regular file owned by ``in_place_owner``; the volume never creates or replaces it.
        """
        self._root = root
        protected = in_place or ProtectedFiles({})
        self._in_place = dict(protected.validators)
        self._in_place_owner = protected.owner
        self._files = tuple(sorted(files))
        self._lock_timeout = lock_timeout
        self._journal = journal
        self._ledger: dict[str, str] = {}
        self._scope = threading.Lock()
        self._active: contextvars.ContextVar[_ChangeSetScope | None] = contextvars.ContextVar(
            "change_set", default=None
        )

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

        Blocks serialize. The change set travels with the context a handler is started in, so a
        handler still running after the block ended keeps no change set and cannot write on a
        journaled volume, whatever block is open by then.
        """
        with self._scope:
            scope = _ChangeSetScope(change_set_id)
            token = self._active.set(scope)
            try:
                yield
            finally:
                scope.open = False
                self._active.reset(token)

    def _change_set_id(self) -> int | None:
        scope = self._active.get()
        return scope.change_set_id if scope is not None and scope.open else None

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
        change_set_id = self._change_set_id()
        if self._journal is not None and change_set_id is None:
            raise SnapshotScopeError(name)
        with self._locked():
            if name in self._in_place:
                self._recover(name)
            current = self._read_bytes(name)
            expected = self._baseline(name, _digest(current))
            if _digest(current) != expected:
                raise ConflictError(name, "the file changed outside the manager")
            text = change("" if current is None else current.decode("utf-8"))
            if name in self._in_place:
                self._update_in_place(name, current, text, change_set_id, expected)
                return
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
        change_set_id = self._change_set_id()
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

    def layout_problem(self) -> str | None:
        """Why the protected-file layout is missing (not root-owned, not sticky, world-writable); None when fine."""
        if not self._in_place:
            return None
        try:
            info = self._root.lstat()
        except OSError as error:
            return f"the managed directory {self._root} cannot be inspected ({error.strerror or error})"
        problems = []
        if info.st_uid != self._in_place_owner:
            problems.append(f"owned by uid {info.st_uid}, expected {self._in_place_owner}")
        if not info.st_mode & stat.S_ISVTX:
            problems.append("the sticky bit is not set")
        if info.st_mode & stat.S_IWOTH:
            problems.append("writable by everyone")
        if not problems:
            return None
        return f"the managed directory {self._root} is not the layout dms-prepare creates ({', '.join(problems)})"

    def recover_in_place(self) -> list[str]:
        """Finish or discard an interrupted in-place write of every protected file; returns the files handled.

        An unusable record is logged and leaves the file as it is; writes to it stay refused until an operator acts.
        """
        handled = []
        with self._locked():
            for name in sorted(self._in_place):
                try:
                    if self._recover(name):
                        handled.append(name)
                except InPlaceError, OSError:
                    log.exception("in-place recovery of %s failed", name)
        return handled

    def _recover(self, name: str) -> bool:
        inplace.remove_orphans(self._root, name)
        record = inplace.load_pending(self._root, name)
        if record is None:
            return False
        found = self._read_bytes(name)
        found_hash = _digest(found)
        if found_hash == record.before and found_hash != record.after:
            outcome = "discarded (the file was never touched)"
        else:
            outcome = "already complete"
            if found_hash != record.after:
                self._validate_roll_forward(name, record)
                inplace.rewrite(self._path(name), record.content.encode("utf-8"), self._in_place_owner)
                outcome = "completed (roll-forward from the pending record)"
            if self._journal is not None and record.change_set is not None:
                self._journal.record_after(record.change_set, name, record.after)
        self._ledger[name] = record.before if outcome.startswith("discarded") else record.after
        inplace.remove_pending(self._root, name)
        log.warning("interrupted in-place write of %s %s; change set %s", name, outcome, record.change_set)
        return True

    def _validate_roll_forward(self, name: str, record: PendingWrite) -> None:
        """A record with a matching hash is not proof of valid content: apply the checks of a normal write again."""
        try:
            inplace.validate_content(name, record.content.encode("utf-8"))
            self._in_place[name](record.content)
        except (ConfigManagerError, ValueError) as error:
            reason = f"the pending record of {name} holds content that fails validation ({error})"
            message = f"{reason}; {inplace.RECOVERY_HINT}"
            raise inplace.InPlaceRecoveryError(message) from error

    def _update_in_place(
        self, name: str, current: bytes | None, text: str, change_set_id: int | None, expected: str
    ) -> None:
        """Rewrite the protected file in place; NOT atomic. A failed write is rolled back, else the record stays."""
        if current is None:
            message = f"{name} is missing; the dms-prepare job creates it"
            raise InPlaceError(message)
        problem = self.layout_problem()
        if problem is not None:
            message = f"{problem}; quota writes are refused until the dms-prepare job has run"
            raise UnsafeTargetError(message)
        data = text.encode("utf-8")
        inplace.validate_content(name, data)
        self._in_place[name](text)
        if self._journal is not None and change_set_id is not None:
            self._journal.record_before(change_set_id, name, current)
        path = self._path(name)
        # Owner, link count and write access are checked before a record exists, so a refusal leaves no record.
        os.close(inplace.open_protected(path, os.O_WRONLY, self._in_place_owner))
        written = _digest(data)
        record = PendingWrite(name, change_set_id, expected, written, text)
        inplace.store_pending(self._root, record)
        if _digest(self._read_bytes(name)) != expected:
            inplace.remove_pending(self._root, name)
            raise ConflictError(name, "the file changed between the check and the write")
        try:
            inplace.rewrite(path, data, self._in_place_owner)
            read_back = _digest(self._read_bytes(name))
        except BaseException:
            self._roll_back(name, path, current)
            raise
        if read_back != written:
            self._roll_back(name, path, current)
            message = f"{name}: the content read back differs from what was written"
            raise InPlaceError(message)
        self._ledger[name] = written
        # The record stays until the journal holds the new hash, so an interruption in between is completed by recovery.
        if self._journal is not None and change_set_id is not None:
            self._journal.record_after(change_set_id, name, written)
        inplace.remove_pending(self._root, name)

    def _roll_back(self, name: str, path: Path, previous: bytes) -> None:
        try:
            inplace.rewrite(path, previous, self._in_place_owner)
            inplace.remove_pending(self._root, name)
        except ConfigManagerError, OSError:
            log.exception(
                "in-place write of %s failed and the rollback failed too; the pending record stays and the "
                "next start or write completes it",
                name,
            )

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
            if name in self._in_place:
                descriptor = inplace.open_protected(path, os.O_RDONLY, self._in_place_owner)
            else:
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
