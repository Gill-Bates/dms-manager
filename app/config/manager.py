#!/usr/bin/env python3
#
# app/config/manager.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Config_Manager: generic file I/O with snapshot, conflict check and atomic replacement (Requirement 14).

Scope and limits, stated plainly:

* It writes only in the name of the Apply_Engine and only what the version-specific adapter has
  rendered and validated. It knows no DMS file format.
* `os.replace` swaps the file atomically for readers only within one POSIX file system; across
  mounts it fails, and network, FUSE or host-shared mounts (Docker Desktop, WSL) may weaken it.
  Surviving a crash additionally needs the fsync of the temporary file and of the directory; when
  the directory sync fails, `DurabilityUnconfirmedError` says the new content may be lost.
  It is NOT coordination with other writers: a hash comparison before the replace cannot stop an
  external writer between the check and the replace (Requirement 14.13). The conflict check below
  narrows that window and reports a change that already happened; it proves no exclusivity.
* Which rights, mount and coordination model protects a real DMS configuration directory is not
  proven (gate operations 8 and 10). The manager therefore works on the directory it is given,
  has no default path and nothing in the application hands it a real DMS directory yet.
* A target is never reached through a symlink: DMS replaces a symlinked entry by a regular file,
  so identity (type, device, inode) is part of the revision next to the content hash.
"""

from __future__ import annotations

import errno
import hashlib
import os
import secrets
import stat
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from pathlib import Path

from app.db.sqlite.repositories import ConfigSnapshotRepository
from app.security.crypto import KeyRing, MissingKeyError, encrypt_blob

SECRET_FILE_MODE = 0o600
DEFAULT_FILE_MODE = 0o644
_GROUP_OTHER_BITS = 0o077
SNAPSHOT_CONTEXT = b"config-snapshot:"

ABSENT = "absent"
REGULAR = "regular"


class ConfigManagerError(Exception):
    """Base class; the target file is unchanged when one of these is raised, except DurabilityUnconfirmedError."""


class ConfigValidationError(ConfigManagerError):
    """The new content did not validate; the existing file stays as it is (Requirement 14.7)."""


class ConflictError(ConfigManagerError):
    """The file differs from the base revision (content, type or identity); reported to the Apply_Engine."""

    def __init__(self, file_name: str, reason: str) -> None:
        super().__init__(f"{file_name}: {reason}")
        self.file_name = file_name
        self.reason = reason


class UnsafeTargetError(ConfigManagerError):
    """The target is not a plain file in the managed directory (symlink, special file, bad name)."""


class PermissionPolicyError(ConfigManagerError):
    """The requested mode would let group or others read a secret file (Requirement 27.4)."""


class DurabilityUnconfirmedError(ConfigManagerError):
    """The file was replaced but the directory entry could not be made durable; the outcome after a crash is open."""


@dataclass(frozen=True)
class FileRevision:
    """State of a managed file: content hash plus identity, so a replaced file is noticed even if equal."""

    state: str
    sha256: str = ""
    device: int = 0
    inode: int = 0


@dataclass(frozen=True)
class FileMutation:
    """A validated change from the adapter: derives the new content from the current one and validates it."""

    file_name: str
    base: FileRevision
    render: Callable[[bytes], bytes]
    validate: Callable[[bytes], None]
    secret: bool = False
    mode: int | None = None


@dataclass(frozen=True)
class WriteResult:
    revision: FileRevision
    snapshot_id: int


class ConfigManager:
    """Writes mutations into one directory that the caller names."""

    def __init__(
        self,
        root: Path,
        snapshots: ConfigSnapshotRepository,
        keyring: KeyRing | None,
        allowed_files: Collection[str],
        secret_files: Collection[str] = (),
    ) -> None:
        self._root = root
        self._secret_files = frozenset(secret_files)
        self._snapshots = snapshots
        self._keyring = keyring
        self._allowed = frozenset(allowed_files)

    def read(self, file_name: str) -> tuple[FileRevision, bytes]:
        """Current revision and content; a missing file is revision `absent` with empty content."""
        path = self._target(file_name)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return FileRevision(ABSENT), b""
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.EMLINK}:
                message = f"{file_name} is a symbolic link"
                raise UnsafeTargetError(message) from exc
            raise
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                message = f"{file_name} is not a regular file"
                raise UnsafeTargetError(message)
            content = handle.read()
        return FileRevision(REGULAR, hashlib.sha256(content).hexdigest(), info.st_dev, info.st_ino), content

    def write(self, mutation: FileMutation, *, change_set_id: int) -> WriteResult:
        """Validate, check the base revision, snapshot the previous version, then replace atomically."""
        if mutation.file_name in self._secret_files and not mutation.secret:
            mutation = replace(mutation, secret=True)
        self._check_mode(mutation)
        revision, current = self._current(mutation)
        new_content = self._render(mutation, current)
        snapshot_id = self._snapshot(mutation, change_set_id, current)
        directory = self._root
        temporary = directory / f".{mutation.file_name}.{secrets.token_hex(8)}.tmp"
        try:
            self._write_temporary(temporary, new_content, mutation, revision)
            # Last check before the replace; it narrows the race window, it does not close it.
            self._ensure_unchanged(mutation, revision)
            temporary.replace(directory / mutation.file_name)
        except BaseException:
            temporary.unlink(missing_ok=True)
            # The file was not replaced; a snapshot of the unchanged state would mislead a rollback.
            self._snapshots.delete(snapshot_id)
            raise
        try:
            fsync_directory(directory)
        except OSError as exc:
            message = f"{mutation.file_name} was replaced, but the directory could not be synced: {exc}"
            raise DurabilityUnconfirmedError(message) from exc
        return WriteResult(self.read(mutation.file_name)[0], snapshot_id)

    def _current(self, mutation: FileMutation) -> tuple[FileRevision, bytes]:
        revision, content = self.read(mutation.file_name)
        if revision != mutation.base:
            raise ConflictError(mutation.file_name, _difference(mutation.base, revision))
        return revision, content

    def _ensure_unchanged(self, mutation: FileMutation, expected: FileRevision) -> None:
        latest, _ = self.read(mutation.file_name)
        if latest != expected:
            raise ConflictError(mutation.file_name, _difference(expected, latest))

    def _render(self, mutation: FileMutation, current: bytes) -> bytes:
        try:
            content = mutation.render(current)
            mutation.validate(content)
        except ValueError as exc:
            message = f"{mutation.file_name}: {exc}"
            raise ConfigValidationError(message) from exc
        return content

    def _snapshot(self, mutation: FileMutation, change_set_id: int, current: bytes) -> int:
        """Previous version into the database; secret content only encrypted, and without a key not at all."""
        stored = seal_snapshot(self._keyring, mutation.file_name, current) if mutation.secret else current
        return self._snapshots.add(
            change_set_id,
            mutation.file_name,
            stored,
            hashlib.sha256(current).hexdigest(),
            encrypted=mutation.secret,
        )

    def _write_temporary(self, temporary: Path, content: bytes, mutation: FileMutation, revision: FileRevision) -> None:
        mode = self._resulting_mode(mutation, revision)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
        with os.fdopen(descriptor, "wb") as handle:
            # The creation mode is reduced by the umask; the mode is part of the contract.
            os.fchmod(handle.fileno(), mode)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

    def _resulting_mode(self, mutation: FileMutation, revision: FileRevision) -> int:
        if mutation.mode is not None:
            return mutation.mode
        if mutation.secret:
            return SECRET_FILE_MODE
        if revision.state == REGULAR:
            return stat.S_IMODE((self._root / mutation.file_name).lstat().st_mode)
        return DEFAULT_FILE_MODE

    def _check_mode(self, mutation: FileMutation) -> None:
        if mutation.secret and mutation.mode is not None and mutation.mode & _GROUP_OTHER_BITS:
            message = f"{mutation.file_name}: a secret file must not be accessible to group or others"
            raise PermissionPolicyError(message)

    def _target(self, file_name: str) -> Path:
        if file_name not in self._allowed or Path(file_name).name != file_name or file_name.startswith("."):
            message = f"{file_name!r} is not a managed file name"
            raise UnsafeTargetError(message)
        return self._root / file_name


def _difference(expected: FileRevision, actual: FileRevision) -> str:
    if expected.state != actual.state:
        return f"the file is {actual.state}, the base revision had it {expected.state}"
    if (expected.device, expected.inode) != (actual.device, actual.inode):
        return "the file was replaced (different inode)"
    return "the content changed since the base revision"


def seal_snapshot(keyring: KeyRing | None, file_name: str, content: bytes) -> bytes:
    """Encrypt secret snapshot content; without a key it is refused, never stored in the clear."""
    if keyring is None:
        message = "secret content cannot be snapshotted without a key"
        raise MissingKeyError(message)
    return encrypt_blob(keyring.active, content, SNAPSHOT_CONTEXT + file_name.encode())


def fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
