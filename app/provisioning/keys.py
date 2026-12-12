#!/usr/bin/env python3
#
# app/provisioning/keys.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""First-start generation of the session and the backup key (Requirements 27.2, 27.4, 27.5; decision D5).

The keys are files in the `manager-secrets` directory: outside SQLite, the repository, `manager/data`
and `manager/backups`, so no regular backup carries them. Each file is created once with O_EXCL and
hard-linked into place, so an existing key is never replaced. They are generated only for an installation
proven new, or to finish a first start that a marker file records as interrupted. A missing key on any
other installation is an error, never a silent new key: the data it protected would be lost.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.v17 import QUOTAS_FILE
from app.config.volume import LOCK_NAME
from app.security.crypto import KEY_FILE_ENV, KEY_FILE_NAME, CryptoError, generate_key_text, load_keyring
from app.startup import MIN_SESSION_KEY_LENGTH, SESSION_KEY_FILE_ENV, StartupError, load_session_key

from .master import HASH_PREFIX, MASTER_USER, MASTERS_FILE
from .prepare import MANAGER_GID, MANAGER_UID, POSTFIX_MANAGED_FILES
from .rspamd import COMMANDS_FILE
from .service import ProvisioningError, StorageError, log

if TYPE_CHECKING:
    from collections.abc import Iterable

SESSION_KEY_FILE = "session-key"
BACKUP_KEY_FILE = KEY_FILE_NAME
MARKER_FILE = ".keys-initializing"
KEY_OWNER_UID = 0
# Root owns the keys and the manager group reads them: the manager can neither replace nor rewrite a key.
_SECRET_MODE = 0o440
_ACCEPTED_MODES = frozenset({_SECRET_MODE})
_SESSION_KEY_BYTES = 48


class KeysMissingError(ProvisioningError):
    """Keys are missing on an installation that is not proven new."""


class KeysInvalidError(KeysMissingError):
    """An existing key file is unusable; it is never rotated or replaced automatically."""


_MASTERS_MAX_BYTES = 1024


def installation_is_new(directories: Iterable[Path]) -> bool:
    """True only when every directory is missing or readable and empty; unreadable or unusual means unknown."""
    for directory in directories:
        try:
            info = os.lstat(directory)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if not stat.S_ISDIR(info.st_mode):
            return False
        try:
            with os.scandir(directory) as entries:
                if any(not _is_prepared_quota_file(entry) for entry in entries):
                    return False
        except OSError:
            return False
    return True


def _is_prepared_quota_file(entry: os.DirEntry[str]) -> bool:
    """The empty quota and Postfix files, the master entry, the Rspamd hashes file and the lock file show no use."""
    try:
        if entry.name in (COMMANDS_FILE, LOCK_NAME):
            return entry.is_file(follow_symlinks=False)
        if entry.name == MASTERS_FILE:
            return _is_bootstrap_masters_file(entry)
        return (
            entry.name in (QUOTAS_FILE, *POSTFIX_MANAGED_FILES)
            and entry.is_file(follow_symlinks=False)
            and entry.stat().st_size == 0
        )
    except OSError:
        return False


def _is_bootstrap_masters_file(entry: os.DirEntry[str]) -> bool:
    """The bootstrap writes the master entry itself before the wizard, so it shows no use either."""
    if not entry.is_file(follow_symlinks=False) or entry.stat(follow_symlinks=False).st_size > _MASTERS_MAX_BYTES:
        return False
    with Path(entry.path).open("rb") as stream:
        return stream.read().startswith(f"{MASTER_USER}|{HASH_PREFIX}".encode())


def provision_keys(
    directory: Path, *, fresh: bool, uid: int | None = None, gid: int | None = None, owner: int | None = None
) -> list[str]:
    """Create the missing key files when allowed and return their names; idempotent, never overwrites.

    `uid` and `gid` are the manager's identity; the files belong to `owner` (root) and the group `gid`.
    """
    uid = MANAGER_UID if uid is None else uid
    gid = MANAGER_GID if gid is None else gid
    owner = KEY_OWNER_UID if owner is None else owner
    generators = {SESSION_KEY_FILE: _session_key, BACKUP_KEY_FILE: generate_key_text}
    missing = [name for name in generators if not _exists(directory / name)]
    for name in generators:
        if name not in missing:
            _require_usable(directory / name, owner, gid)
    marker = directory / MARKER_FILE
    resuming = _exists(marker)
    if not missing:
        if resuming:
            marker.unlink()
        return []
    if not (fresh or resuming):
        message = (
            f"existing installation without the key file(s) {', '.join(missing)} in {directory}: "
            "restore them from the recovery copy; no new key is generated"
        )
        raise KeysMissingError(message)
    # The marker lets an interrupted first start continue after the data directories are in use.
    _create_exclusive(marker, b"", owner, gid)
    created = []
    for name in missing:
        if _create_exclusive(directory / name, (generators[name]() + "\n").encode("ascii"), owner, gid):
            created.append(name)
            log.info("created key file %s", directory / name)
    marker.unlink(missing_ok=True)
    return created


def _session_key() -> str:
    return secrets.token_urlsafe(max(_SESSION_KEY_BYTES, MIN_SESSION_KEY_LENGTH))


def _exists(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        message = f"{path} is a symbolic link or not a regular file; the key step does not follow it"
        raise StorageError(message)
    return True


def _require_usable(path: Path, owner: int, gid: int) -> None:
    """Refuse an existing key the manager cannot use or others can reach; the file itself is never touched."""
    info = os.lstat(path)
    if unsafe := _unsafe_permissions(info, owner, gid):
        message = (
            f"existing key file {path} has unsafe permissions ({unsafe}): run "
            f'"chown {owner}:{gid} {path} && chmod 0440 {path}" on the host for both key files and start again; '
            "the key content is kept and no new key is generated. A key that others could already read stays "
            "exposed after the chmod: rotate it only with a recovery plan, because a rotated backup key "
            "cannot decrypt older backups"
        )
        raise KeysInvalidError(message)
    # A root job reads every key; an unprivileged caller that cannot is left to the manager's own start check.
    if not os.access(path, os.R_OK):
        return
    if problem := _content_problem(path):
        message = (
            f"existing key file {path} is unusable ({problem}): "
            "restore it from the recovery copy; no new key is generated"
        )
        raise KeysInvalidError(message)


def _unsafe_permissions(info: os.stat_result, owner: int, gid: int) -> str | None:
    mode = stat.S_IMODE(info.st_mode)
    if mode not in _ACCEPTED_MODES:
        return f"mode {mode:04o}; only 0440 is accepted"
    if info.st_uid != owner:
        return f"owner {info.st_uid}; only {owner} may own it"
    if info.st_gid != gid:
        return f"group {info.st_gid}; the key must belong to the manager group {gid}"
    return None


def _content_problem(path: Path) -> str | None:
    try:
        if path.name == SESSION_KEY_FILE:
            load_session_key({SESSION_KEY_FILE_ENV: str(path)})
        else:
            load_keyring({KEY_FILE_ENV: str(path)})
    except (StartupError, CryptoError) as error:
        return str(error)
    return None


def _withdraw(path: Path, own: os.stat_result) -> None:
    """Remove the published link only while it still is the own inode; a foreign file stays."""
    try:
        current = os.lstat(path)
        if (current.st_dev, current.st_ino) == (own.st_dev, own.st_ino):
            path.unlink()
    except OSError:
        log.warning("cannot withdraw the unfinished key file %s", path)


def _create_exclusive(path: Path, data: bytes, uid: int, gid: int) -> bool:
    """Write a private temporary file and link it to `path`; False when `path` already exists."""
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _SECRET_MODE)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), _SECRET_MODE)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            # Link before the handover: protected_hardlinks refuses linking a file the caller no longer owns.
            os.link(temporary, path)
            try:
                os.fchown(stream.fileno(), uid, gid)
            except OSError:
                _withdraw(path, os.fstat(stream.fileno()))
                raise
    except FileExistsError:
        return False
    except OSError as error:
        message = f"cannot write {path}: {error.strerror or error}"
        raise StorageError(message) from error
    finally:
        temporary.unlink(missing_ok=True)
    return True
