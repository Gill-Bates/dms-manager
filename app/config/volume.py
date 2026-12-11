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

The protected quota file does not depend on nosymfollow: the root-owned sticky directory that the image
bootstrap creates is what stops the manager from removing or replacing it (see app.config.inplace).

A managed name may sit one directory below the root (``start/<NAME>``). Such a file is reached through an opened
parent directory (no component is a symlink) and every operation on it is relative to that descriptor.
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
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.config import inplace
from app.config.inplace import InPlaceError, PendingWrite, ProtectedFiles
from app.config.manager import ConfigManagerError, ConflictError, UnsafeTargetError

LOCK_NAME = ".manager.lock"
FILE_MODE = 0o644
# Files that hold password hashes are created private; DMS reads them as root.
PRIVATE_FILE_MODE = 0o600
PRIVATE_FILES = frozenset({"postfix-accounts.cf"})
RENAME_NOREPLACE = 1
RENAME_EXCHANGE = 2
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FOREIGN_WRITE = stat.S_IWGRP | stat.S_IWOTH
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


@dataclass(frozen=True)
class BeforeState:
    """What a change set found in a file before its first write; ``content`` is None when the file was absent."""

    content: bytes | None
    digest: str


@runtime_checkable
class SnapshotJournal(VolumeJournal, Protocol):
    """A journal that can also read back a change set, which :meth:`ManagedVolume.restore` needs."""

    def before_state(self, change_set_id: int, name: str) -> BeforeState | None: ...

    def after_hash(self, change_set_id: int, name: str) -> str | None: ...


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


@dataclass(frozen=True)
class _Slot:
    """An opened, checked parent directory and the file name below it."""

    directory: int
    leaf: str


@dataclass
class _HeldLock:
    """The flock one thread holds; ``lock()`` blocks and the helpers below it reuse it instead of locking again."""

    thread: int
    open: bool = True


def renameat2(old_directory: int, old: str, new_directory: int, new: str, flags: int) -> None:
    result = _libc.renameat2(old_directory, os.fsencode(old), new_directory, os.fsencode(new), flags)
    if result != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), new)


def _check_target(name: str, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        message = f"{name} is not a regular file"
        raise UnsafeTargetError(message)
    if "/" in name and info.st_mode & _FOREIGN_WRITE:
        message = f"{name} is writable by group or others; drop that write permission (e.g. mode 0644 or 0600)"
        raise UnsafeTargetError(message)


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

        A name with a directory part (``start/<NAME>``) is reachable through every operation but is not part of
        :attr:`files`, so backups and the fingerprint stay as they were; :attr:`extra_files` lists it.

        Each value validates the complete new text before anything is written. A protected file must already
        exist as a regular file owned by ``in_place_owner``; the volume never creates or replaces it.
        """
        self._root = root
        protected = in_place or ProtectedFiles({})
        self._in_place = dict(protected.validators)
        self._in_place_owner = protected.owner
        self._files = tuple(sorted(name for name in files if "/" not in name))
        self._extra_files = tuple(sorted(name for name in files if "/" in name))
        self._lock_timeout = lock_timeout
        self._journal = journal
        self._ledger: dict[str, str] = {}
        self._scope = threading.Lock()
        self._active: contextvars.ContextVar[_ChangeSetScope | None] = contextvars.ContextVar(
            "change_set", default=None
        )
        self._lock_scope: contextvars.ContextVar[_HeldLock | None] = contextvars.ContextVar("volume_lock", default=None)

    @property
    def files(self) -> tuple[str, ...]:
        return self._files

    @property
    def extra_files(self) -> tuple[str, ...]:
        return self._extra_files

    def read(self, name: str) -> str:
        """Content of a managed file; a missing file reads as empty text."""
        content = self._read_bytes(name)
        return "" if content is None else content.decode("utf-8")

    def read_optional(self, name: str) -> str | None:
        """Content of a managed file; None when it is missing, so a missing file differs from an empty one."""
        content = self._read_bytes(name)
        return None if content is None else content.decode("utf-8")

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the volume lock for a batch; :meth:`update`, :meth:`remove` and :meth:`restore` reuse it.

        Raises:
            LockTimeoutError: another writer holds the lock.
        """
        with self._locked():
            yield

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
        self._check_name(name)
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
                self._update_in_place(name, current, text, change_set_id, expected)
                return
            with self._open_parent(name) as slot:
                current = self._read_leaf(name, slot)
                expected = self._baseline(name, _digest(current))
                if _digest(current) != expected:
                    raise ConflictError(name, "the file changed outside the manager")
                data = change("" if current is None else current.decode("utf-8")).encode("utf-8")
                if self._journal is not None and change_set_id is not None:
                    self._journal.record_before(change_set_id, name, current)
                self._swap_in(name, slot, data, expected)
                self._ledger[name] = _digest(data)
                if self._journal is not None and change_set_id is not None:
                    self._journal.record_after(change_set_id, name, _digest(data))

    def remove(self, name: str) -> bool:
        """Remove ``name`` when it holds what the manager last wrote; True when a file was removed.

        The journal keeps the previous content first. The file is moved aside to a reserved name, compared with
        the expected hash and only then deleted; a file that changed meanwhile is put back, unless its name was
        taken in the meantime, in which case the displaced content stays under the reserved name.

        Raises:
            ExternalChangeError: the content differs from the last recorded manager write.
            ConflictError: the file changed before or during the removal.
            UnsafeTargetError: the name or its directory is not safe, or the file is protected.
            SnapshotScopeError: a journaled volume was changed outside :meth:`change_set`.
            LockTimeoutError: another writer holds the lock.
        """
        self._check_name(name)
        self._check_not_protected(name)
        change_set_id = self._change_set_id()
        if self._journal is not None and change_set_id is None:
            raise SnapshotScopeError(name)
        with self._locked(), self._open_parent(name) as slot:
            current = self._read_leaf(name, slot)
            expected = self._baseline(name, _digest(current))
            if _digest(current) != expected:
                raise ConflictError(name, "the file changed outside the manager")
            if current is None:
                return False
            if self._journal is not None and change_set_id is not None:
                self._journal.record_before(change_set_id, name, current)
            self._take_out(name, slot, expected)
            self._ledger[name] = ABSENT_HASH
            if self._journal is not None and change_set_id is not None:
                self._journal.record_after(change_set_id, name, ABSENT_HASH)
            return True

    def restore(self, change_set_id: int, names: Collection[str]) -> list[str]:
        """Put each file back to the state a change set found it in; returns the files that were written back.

        A file that already holds that state only gets its baseline recorded. A file is changed only while it
        still holds what the change set wrote (compare-and-swap); any other content is left in place.

        Raises:
            ConfigManagerError: the volume has no journal that can be read back, or the change set holds no
                snapshot of a file.
            ConflictError: a file holds neither the state before nor the state the change set wrote.
            LockTimeoutError: another writer holds the lock.
        """
        journal = self._journal
        if not isinstance(journal, SnapshotJournal):
            message = "the volume has no journal that can restore a change set"
            raise ConfigManagerError(message)
        restored = []
        with self._locked():
            for name in names:
                self._check_name(name)
                self._check_not_protected(name)
                before = journal.before_state(change_set_id, name)
                if before is None:
                    message = f"{name}: change set {change_set_id} holds no snapshot"
                    raise ConfigManagerError(message)
                with self._open_parent(name) as slot:
                    found = self._read_leaf(name, slot)
                    state = _digest(found)
                    if state != before.digest:
                        if state != journal.after_hash(change_set_id, name):
                            raise ConflictError(name, "the file holds neither the state before nor the state written")
                        if before.content is None:
                            self._take_out(name, slot, state)
                        else:
                            self._swap_in(name, slot, before.content, state)
                        restored.append(name)
                    self._ledger[name] = before.digest
                    journal.record_after(change_set_id, name, before.digest)
        return restored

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
        for name in (*self._files, *self._extra_files):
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
                    if owner is None:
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
        return (
            f"the managed directory {self._root} is not the layout the image bootstrap creates ({', '.join(problems)})"
        )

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
        found_hash = _digest(self._read_bytes(name))
        discarded = found_hash == record.before and found_hash != record.after
        if discarded:
            outcome = "discarded (the file was never touched)"
        else:
            outcome = "already complete"
            if found_hash != record.after:
                self._validate_roll_forward(name, record)
                inplace.rewrite(self._path(name), record.content.encode("utf-8"), self._in_place_owner)
                outcome = "completed (roll-forward from the pending record)"
            if self._journal is not None and record.change_set is not None:
                self._journal.record_after(record.change_set, name, record.after)
        self._ledger[name] = record.before if discarded else record.after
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
            message = f"{name} is missing; the image bootstrap creates it"
            raise InPlaceError(message)
        problem = self.layout_problem()
        if problem is not None:
            message = f"{problem}; quota writes are refused until the image bootstrap has run"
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

    def _swap_in(self, name: str, slot: _Slot, data: bytes, expected: str) -> None:
        """Write ``data`` through a temporary file in the target directory, compare-and-swap against ``expected``."""
        temporary = self._write_temporary(slot, data, self._replacement_mode(slot, expected))
        try:
            self._commit(name, slot, temporary, expected)
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=slot.directory)
            raise

    def _commit(self, name: str, slot: _Slot, temporary: str, expected: str) -> None:
        directory = slot.directory
        if expected == ABSENT_HASH:
            # link() fails when a foreign writer created the file in the meantime.
            try:
                os.link(temporary, slot.leaf, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError as exc:
                raise ConflictError(name, "the file was created outside the manager") from exc
            os.unlink(temporary, dir_fd=directory)
            return
        renameat2(directory, temporary, directory, slot.leaf, RENAME_EXCHANGE)
        displaced = _digest(self._read_named(name, directory, temporary))
        if displaced != expected:
            renameat2(directory, temporary, directory, slot.leaf, RENAME_EXCHANGE)
            os.unlink(temporary, dir_fd=directory)
            raise ConflictError(name, "the file changed between the check and the swap")
        os.unlink(temporary, dir_fd=directory)

    def _take_out(self, name: str, slot: _Slot, expected: str) -> None:
        """Move the file to a reserved name, check it against ``expected`` and delete it; else put it back."""
        directory = slot.directory
        reserved = f".mgr-{secrets.token_hex(8)}.rm"
        try:
            renameat2(directory, slot.leaf, directory, reserved, RENAME_NOREPLACE)
        except FileNotFoundError as exc:
            raise ConflictError(name, "the file was removed outside the manager") from exc
        try:
            matches = _digest(self._read_named(name, directory, reserved)) == expected
        except BaseException:
            self._put_back(slot, reserved)
            raise
        if matches:
            os.unlink(reserved, dir_fd=directory)
            return
        if self._put_back(slot, reserved):
            raise ConflictError(name, "the file changed between the check and the removal")
        message = f"the file changed and its name was taken meanwhile; the displaced content stays in {reserved}"
        raise ConflictError(name, message)

    def _put_back(self, slot: _Slot, reserved: str) -> bool:
        """Give the displaced file its name back; False when the name is taken (the content stays reserved)."""
        try:
            renameat2(slot.directory, reserved, slot.directory, slot.leaf, RENAME_NOREPLACE)
        except FileExistsError:
            log.warning("%s was taken by someone else; the displaced content stays in %s", slot.leaf, reserved)
            return False
        return True

    @staticmethod
    def _replacement_mode(slot: _Slot, expected: str) -> int:
        """New files get 0644 (0600 for ``PRIVATE_FILES``); a replaced file keeps its bits, capped at that default."""
        default = PRIVATE_FILE_MODE if slot.leaf in PRIVATE_FILES else FILE_MODE
        if expected == ABSENT_HASH:
            return default
        try:
            info = os.stat(slot.leaf, dir_fd=slot.directory, follow_symlinks=False)
        except FileNotFoundError:
            return default
        return stat.S_IMODE(info.st_mode) & default

    def _write_temporary(self, slot: _Slot, content: bytes, mode: int) -> str:
        temporary = f".mgr-{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(temporary, flags, mode, dir_fd=slot.directory)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                os.fchmod(handle.fileno(), mode)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=slot.directory)
            raise
        return temporary

    def _read_bytes(self, name: str) -> bytes | None:
        self._check_name(name)
        if name in self._in_place:
            try:
                descriptor = inplace.open_protected(self._root / name, os.O_RDONLY, self._in_place_owner)
            except FileNotFoundError:
                return None
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.EMLINK}:
                    message = f"{name} is a symbolic link"
                    raise UnsafeTargetError(message) from exc
                raise
            with os.fdopen(descriptor, "rb") as handle:
                return handle.read()
        # A missing directory reads as an absent file; only a write refuses it.
        with self._open_parent(name, missing_ok=True) as slot:
            return None if slot is None else self._read_leaf(name, slot)

    def _read_leaf(self, name: str, slot: _Slot) -> bytes | None:
        return self._read_named(name, slot.directory, slot.leaf)

    def _read_named(self, name: str, directory: int, leaf: str) -> bytes | None:
        """Read a regular file below an opened directory; a symlink, a FIFO or a foreign-writable target is refused."""
        try:
            # O_NONBLOCK keeps a FIFO from blocking the open; it has no effect on a regular file.
            descriptor = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.EMLINK}:
                message = f"{name} is a symbolic link"
                raise UnsafeTargetError(message) from exc
            raise
        try:
            _check_target(name, os.fstat(descriptor))
        except BaseException:
            os.close(descriptor)
            raise
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read()

    @contextmanager
    def _open_parent(self, name: str, *, missing_ok: bool = False) -> Iterator[_Slot | None]:
        """Open the directory of ``name`` component by component without following a symlink.

        Every directory below the root must be owned by the root's owner or the manager and not writable by
        group or others. A missing directory is never created: it is an error for a write, None for a read.
        """
        *directories, leaf = name.split("/")
        descriptor = self._walk(directories, name, missing_ok=missing_ok)
        if descriptor is None:
            yield None
            return
        try:
            yield _Slot(descriptor, leaf)
        finally:
            os.close(descriptor)

    def _walk(self, directories: list[str], name: str, *, missing_ok: bool) -> int | None:
        try:
            descriptor = os.open(self._root, _DIRECTORY_FLAGS)
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                message = f"the managed directory {self._root} is not a plain directory"
                raise UnsafeTargetError(message) from exc
            raise
        try:
            owners = {os.fstat(descriptor).st_uid, os.geteuid()}
            for part in directories:
                child = self._descend(descriptor, part, owners, name)
                os.close(descriptor)
                descriptor = child
        except FileNotFoundError:
            os.close(descriptor)
            if missing_ok:
                return None
            message = f"{'/'.join(directories)}/ is missing below {self._root}; the setup wizard creates it"
            raise UnsafeTargetError(message) from None
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    @staticmethod
    def _descend(parent: int, part: str, owners: set[int], name: str) -> int:
        """The checked descriptor of ``part`` below ``parent``, which stays open."""
        try:
            child = os.open(part, _DIRECTORY_FLAGS, dir_fd=parent)
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                message = f"{part} in {name} is not a plain directory (symbolic link or file)"
                raise UnsafeTargetError(message) from exc
            raise
        info = os.fstat(child)
        problem = None
        if not stat.S_ISDIR(info.st_mode):
            problem = "is not a directory"
        elif info.st_uid not in owners:
            problem = f"is owned by uid {info.st_uid}"
        elif info.st_mode & _FOREIGN_WRITE:
            problem = "is writable by group or others"
        if problem is not None:
            os.close(child)
            message = f"{part}/ in {name} {problem}; the manager only uses a directory it owns and others cannot write"
            raise UnsafeTargetError(message)
        return child

    def _check_name(self, name: str) -> None:
        if name not in self._files and name not in self._extra_files:
            message = f"{name!r} is not a managed file name"
            raise UnsafeTargetError(message)

    def _check_not_protected(self, name: str) -> None:
        if name in self._in_place:
            message = f"{name} is a protected file; the manager rewrites it in place and never removes it"
            raise UnsafeTargetError(message)

    def _path(self, name: str) -> Path:
        """Path of a protected root-level file; its in-place helpers work on paths."""
        self._check_name(name)
        return self._root / name

    @contextmanager
    def _locked(self) -> Iterator[None]:
        held = self._lock_scope.get()
        if held is not None and held.open and held.thread == threading.get_ident():
            yield
            return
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
            scope = _HeldLock(threading.get_ident())
            token = self._lock_scope.set(scope)
            try:
                yield
            finally:
                scope.open = False
                self._lock_scope.reset(token)
                fcntl.flock(handle, fcntl.LOCK_UN)
