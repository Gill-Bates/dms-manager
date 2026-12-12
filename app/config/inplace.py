#!/usr/bin/env python3
#
# app/config/inplace.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""In-place write of a protected managed file, with a roll-forward record for a crash. NOT atomic.

The executor performs the write and the recovery; the manager only stages the content.

DMS 17 runs `: >dovecot-quotas.cf` as root when `-f` is false for it. The file is therefore a regular file
owned by root inside a sticky managed directory (set by the image bootstrap), which the unprivileged manager can write
but neither unlink, rename nor replace. The temp-and-rename protocol cannot work for such a file, so it is
rewritten in place: readers can see a mix of old and new content while a write runs, and a crash can leave
a torn file. Before touching the file the full new content is stored in a pending record (written atomically,
fsynced); recovery completes or discards an interrupted write from that record.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.config.manager import ConfigManagerError, UnsafeTargetError, fsync_directory

PENDING_VERSION = 1
MAX_BYTES = 1 << 20
# json.dumps escapes every non-ASCII character, so a record can be several times larger than its content.
MAX_RECORD_BYTES = MAX_BYTES * 8
RECOVERY_HINT = (
    "restore the file from the change-set snapshot of the last manager write, or fix the content by hand, then "
    "remove the pending record"
)


class InPlaceError(ConfigManagerError):
    """The in-place write was refused or failed; the message names the file."""


class InPlaceRecoveryError(InPlaceError):
    """An interrupted in-place write cannot be completed or discarded safely; nothing was changed."""


@dataclass(frozen=True)
class ProtectedFiles:
    """The files written in place: name to a validator of the complete new text, and the owner they must have."""

    validators: Mapping[str, Callable[[str], None]]
    owner: int = 0


@dataclass(frozen=True)
class PendingWrite:
    """What an in-place write is about to do; written before the file is touched."""

    name: str
    change_set: int | None
    before: str
    after: str
    content: str


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def pending_name(name: str) -> str:
    return f".{name}.pending"


def validate_content(name: str, content: bytes) -> None:
    """Refuse content that must never reach a file DMS parses; the caller validates the format itself."""
    if len(content) > MAX_BYTES:
        message = f"{name}: the new content exceeds {MAX_BYTES} bytes; nothing was written"
        raise InPlaceError(message)
    if b"\x00" in content:
        message = f"{name}: the new content holds a NUL byte; nothing was written"
        raise InPlaceError(message)
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as error:
        message = f"{name}: the new content is not valid UTF-8; nothing was written"
        raise InPlaceError(message) from error


def open_protected(path: Path, flags: int, owner: int) -> int:
    """Open without following a link and check the open descriptor; no O_CREAT, no O_TRUNC."""
    try:
        descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.EMLINK}:
            message = f"{path.name} is a symbolic link"
            raise UnsafeTargetError(message) from error
        raise
    try:
        _check(descriptor, path.name, owner)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _check(descriptor: int, name: str, owner: int) -> None:
    info = os.fstat(descriptor)
    problems = []
    if not stat.S_ISREG(info.st_mode):
        problems.append("not a regular file")
    if info.st_nlink != 1:
        problems.append("hard-linked")
    if info.st_uid != owner:
        problems.append(f"owned by uid {info.st_uid}, expected {owner}")
    if info.st_mode & stat.S_IWOTH:
        problems.append("writable by everyone")
    if problems:
        message = (
            f"{name} is not the protected file the image bootstrap creates ({', '.join(problems)}); "
            "restart the container so the image bootstrap runs again"
        )
        raise UnsafeTargetError(message)


def write_all(descriptor: int, data: bytes) -> None:
    """Write ``data`` at offset 0 with short-write handling, cut the file to its length and fsync it."""
    view = memoryview(data)
    offset = 0
    while offset < len(data):
        written = os.pwrite(descriptor, view[offset:], offset)
        if written <= 0:
            raise OSError(errno.EIO, "the write made no progress")
        offset += written
    os.ftruncate(descriptor, len(data))
    os.fsync(descriptor)


def rewrite(path: Path, data: bytes, owner: int) -> None:
    descriptor = open_protected(path, os.O_WRONLY, owner)
    try:
        write_all(descriptor, data)
    finally:
        os.close(descriptor)


def store_pending(root: Path, record: PendingWrite) -> None:
    """Write the pending record atomically (temp, fsync, rename, directory fsync)."""
    payload = json.dumps(
        {
            "version": PENDING_VERSION,
            "name": record.name,
            "change_set": record.change_set,
            "before": record.before,
            "after": record.after,
            "content": record.content,
        },
        sort_keys=True,
    ).encode()
    temporary = root / f".{record.name}.{secrets.token_hex(8)}.pending-tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(root / pending_name(record.name))
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    fsync_directory(root)


def load_pending(root: Path, name: str) -> PendingWrite | None:
    """The pending record of ``name``; None when there is none; InPlaceRecoveryError when it is unusable."""
    path = root / pending_name(name)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        message = f"{path.name} cannot be opened ({error.strerror or error}); {RECOVERY_HINT}"
        raise InPlaceRecoveryError(message) from error
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_RECORD_BYTES:
        os.close(descriptor)
        message = f"{path.name} is not a plain record of a usable size; {RECOVERY_HINT}"
        raise InPlaceRecoveryError(message)
    try:
        with os.fdopen(descriptor, "rb") as handle:
            raw = json.loads(handle.read(MAX_RECORD_BYTES))
        record = PendingWrite(
            name=str(raw["name"]),
            change_set=None if raw["change_set"] is None else int(raw["change_set"]),
            before=str(raw["before"]),
            after=str(raw["after"]),
            content=str(raw["content"]),
        )
        version = raw["version"]
    except (ValueError, KeyError, TypeError, OSError) as error:
        message = f"{path.name} is unusable ({error}); {RECOVERY_HINT}"
        raise InPlaceRecoveryError(message) from error
    if version != PENDING_VERSION or record.name != name or digest(record.content.encode()) != record.after:
        message = f"{path.name} is unusable (version, name or content hash does not match); {RECOVERY_HINT}"
        raise InPlaceRecoveryError(message)
    return record


def remove_pending(root: Path, name: str) -> None:
    (root / pending_name(name)).unlink(missing_ok=True)
    fsync_directory(root)


def recover_pending(root: Path, name: str, descriptor: int, validate: Callable[[bytes], None]) -> str | None:
    """Finish or discard an interrupted write of ``name`` held open as ``descriptor``; None without a record.

    The roll-forward content is validated again, because a matching hash does not prove it is valid content.
    """
    remove_orphans(root, name)
    record = load_pending(root, name)
    if record is None:
        return None
    found = digest(os.pread(descriptor, MAX_BYTES + 1, 0))
    if found == record.after:
        outcome = "already complete"
    elif found == record.before:
        outcome = "discarded (the file was never touched)"
    else:
        data = record.content.encode("utf-8")
        try:
            validate_content(name, data)
            validate(data)
        except (ConfigManagerError, ValueError) as error:
            message = f"the pending record of {name} holds content that fails validation ({error}); {RECOVERY_HINT}"
            raise InPlaceRecoveryError(message) from error
        write_all(descriptor, data)
        outcome = "completed (roll-forward from the pending record)"
    remove_pending(root, name)
    return outcome


def remove_orphans(root: Path, name: str) -> None:
    """Delete temporary record files a crash left behind (``store_pending`` renames or removes its own)."""
    for orphan in root.glob(f".{name}.*.pending-tmp"):
        if orphan.is_file() and not orphan.is_symlink():
            orphan.unlink(missing_ok=True)
