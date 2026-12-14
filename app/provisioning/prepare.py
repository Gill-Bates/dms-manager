#!/usr/bin/env python3
#
# app/provisioning/prepare.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Prepare the directories the unprivileged manager writes (Requirements 4.4, 34.6, 52).

The one-shot job runs as root with only CAP_CHOWN. It creates each directory when missing and gives
the root directory to the manager user, so no operator has to run ``mkdir`` or ``chown``. Without
CAP_DAC_OVERRIDE root cannot enter a directory already owned by the manager, so a directory that is
already correct is left alone and is never opened. The one exception is the managed directory: it stays
root-owned and sticky, so the manager can neither remove nor replace the root-owned quota file inside it.
"""

from __future__ import annotations

import errno
import logging
import os
import secrets
import stat
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.v17 import MANAGED_FILES, QUOTAS_FILE
from app.adapters.v17.start_set import DMS_MANAGED_MOUNT, TLS_MOUNT

from .master import MASTERS_FILE, CredentialState, build_master, read_credential, verify_masters_file
from .rspamd import COMMANDS_FILE
from .service import MANAGER_GID, MANAGER_UID, StorageError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

OWNED_DIRS_ENV = "DMS_MANAGER_OWNED_DIRS"
DEFAULT_OWNED_DIRS = ("/var/lib/dms-manager", "/var/backups/dms-manager", DMS_MANAGED_MOUNT, TLS_MOUNT)
PRIVATE_DIR_MODE = 0o700
# Root-owned and sticky: the manager (group member) creates and replaces its own files but can neither remove nor
# rename the root-owned quota file, which DMS 17 may (re)create as root through a link (docs/security/overview.md).
MANAGED_DIR_MODE = 0o1775
QUOTA_FILE_MODE = 0o640
ROOT_OWNED_DIRS = frozenset({DMS_MANAGED_MOUNT})
QUOTA_FILE_NAME = QUOTAS_FILE
POSTFIX_FILE_MODE = 0o640
POSTFIX_MANAGED_FILES = tuple(name for name in MANAGED_FILES if name != QUOTAS_FILE)
# DMS reads the certificate files as root; the key file keeps its own 0600 mode.
TLS_DIR_MODE = 0o755
DIR_MODES = {DMS_MANAGED_MOUNT: MANAGED_DIR_MODE, TLS_MOUNT: TLS_DIR_MODE}
_RECOVERY = (
    "the image bootstrap needs CAP_CHOWN on this volume; otherwise give the directory to the manager user by hand"
)

_QUOTA_RECOVERY = (
    "a link, a hard link (another name for the same file, for example one made by the manager) or a non-regular "
    "file is never replaced; find and remove the other names or move the file away after saving its content, "
    "then restart the container so the image bootstrap runs again"
)
_LINK_RECOVERY = "make the config root writable for root (owner root, mode 0755), then run docker compose up again"
LINK_DIR = "managed"

LOG_ACCESS_ACL = "acl"
LOG_ACCESS_SETGID = "setgid"
LOG_ACCESS_UNSUPPORTED = "unsupported"
LOG_ACCESS_FOREIGN_OWNER = "foreign-owner"
LOG_ACCESS_NOT_MOUNTED = "not-mounted"
_ACL_ACCESS = "system.posix_acl_access"
_ACL_DEFAULT = "system.posix_acl_default"
_ACL_VERSION = 2
_ACL_UNDEFINED_ID = 0xFFFFFFFF
_ACL_HEADER, _ACL_ENTRY = 4, 8
_ACL_USER_OBJ, _ACL_USER, _ACL_GROUP_OBJ, _ACL_GROUP, _ACL_MASK, _ACL_OTHER = 1, 2, 4, 8, 0x10, 0x20
_PERM_READ, _PERM_EXECUTE = 4, 1
_NO_ACL_ERRNOS = frozenset({errno.EOPNOTSUPP, errno.ENOSYS})

log = logging.getLogger("dms-provisioning")


@dataclass
class PrepareReport:
    created: list[Path]
    changed: list[Path]
    fixed_files: list[Path]
    skipped: list[Path]


def owned_directories(environment: Mapping[str, str]) -> list[Path]:
    """The directories named by DMS_MANAGER_OWNED_DIRS (colon separated) or the defaults."""
    raw = (environment.get(OWNED_DIRS_ENV) or "").strip()
    names = [part.strip() for part in raw.split(os.pathsep) if part.strip()] if raw else list(DEFAULT_OWNED_DIRS)
    return [Path(name) for name in names]


def prepare(
    directories: Iterable[Path],
    *,
    protected: Iterable[Path] = (),
    uid: int | None = None,
    gid: int | None = None,
) -> PrepareReport:
    """Create and hand over every directory; idempotent. ``protected`` paths are never touched."""
    uid = MANAGER_UID if uid is None else uid
    gid = MANAGER_GID if gid is None else gid
    targets = [Path(os.path.normpath(directory)) for directory in directories]
    _check_targets(targets, [Path(os.path.normpath(path)) for path in protected])
    report = PrepareReport([], [], [], [])
    for directory in targets:
        # Only the directory itself is root-owned; the executor creates the files inside (root:manager, 0640).
        owner = 0 if str(directory) in ROOT_OWNED_DIRS else uid
        _prepare_directory(directory, DIR_MODES.get(str(directory), PRIVATE_DIR_MODE), (owner, uid), gid, report)
    return report


def protect_quota_file(managed_dir: Path, *, uid: int = 0, gid: int | None = None) -> str:
    """Create or verify the root-owned quota file in the managed directory; returns created, verified or fixed.

    Content is never touched. A link, a non-regular or hard-linked file is refused, not replaced. Owner, group
    and mode of a regular file are corrected through the inode that was checked, never through the name.
    """
    gid = MANAGER_GID if gid is None else gid
    try:
        directory = os.open(managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise StorageError(_describe(managed_dir, error)) from error
    try:
        return _protect_entry(directory, managed_dir / QUOTA_FILE_NAME, uid, gid)
    except OSError as error:
        raise StorageError(_describe(managed_dir / QUOTA_FILE_NAME, error)) from error
    finally:
        os.close(directory)


def precreate_postfix_files(managed_dir: Path, *, uid: int = 0, gid: int | None = None) -> list[str]:
    """Create each missing Postfix managed file empty as `uid:gid` 0640; returns the names created.

    Without it the manager could create the file in the group-writable directory before the first install and
    root would parse it. An existing regular file is left as it is; a link or non-regular entry is refused.
    """
    gid = MANAGER_GID if gid is None else gid
    try:
        directory = os.open(managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise StorageError(_describe(managed_dir, error)) from error
    created: list[str] = []
    try:
        for name in POSTFIX_MANAGED_FILES:
            path = managed_dir / name
            try:
                existing = _lstat_at(directory, name)
                if existing is None:
                    descriptor = os.open(
                        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, POSTFIX_FILE_MODE, dir_fd=directory
                    )
                    try:
                        os.fchown(descriptor, uid, gid)
                        os.fchmod(descriptor, POSTFIX_FILE_MODE)
                    finally:
                        os.close(descriptor)
                    log.info("created %s (uid %d, gid %d, mode %03o)", path, uid, gid, POSTFIX_FILE_MODE)
                    created.append(name)
                elif not stat.S_ISREG(existing.st_mode):
                    message = f"{path} is a link or not a regular file; it is not replaced. {_QUOTA_RECOVERY}"
                    raise StorageError(message)
            except OSError as error:
                raise StorageError(_describe(path, error)) from error
    finally:
        os.close(directory)
    return created


def install_masters_file(managed_dir: Path, secrets_dir: Path, *, uid: int = 0, gid: int | None = None) -> str:
    """Write `dovecot-masters.cf` from the quota master credential as `uid:gid` 0640; created, verified or skipped.

    Only root writes it and Dovecot parses it as root. A valid file is kept; any other existing entry (wrong owner,
    group or mode, hard link, link, non-regular or non-matching content) is a startup error, never replaced.
    """
    gid = MANAGER_GID if gid is None else gid
    path = managed_dir / MASTERS_FILE
    state, password = read_credential(secrets_dir)
    if state is CredentialState.ABSENT:
        log.info("no quota master credential: %s is not written", path)
        return "skipped"
    try:
        directory = os.open(managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise StorageError(_describe(managed_dir, error)) from error
    try:
        existing = _lstat_at(directory, MASTERS_FILE)
        if existing is not None:
            _verify_masters_entry(directory, path, existing, password, (uid, gid))
            return "verified"
        _create_masters_file(directory, build_master(password).masters_file, uid, gid)
    except OSError as error:
        raise StorageError(_describe(path, error)) from error
    else:
        log.info("created %s (uid %d, gid %d, mode %03o)", path, uid, gid, POSTFIX_FILE_MODE)
        return "created"
    finally:
        os.close(directory)


def _masters_recovery(path: Path, problem: str) -> str:
    return (
        f"{path} is unusable: {problem}. It was not changed. Remove it (its content is derived from the quota master "
        "credential) and restart the container so the image bootstrap writes it again"
    )


def _verify_masters_entry(
    directory: int, path: Path, info: os.stat_result, password: str, owner: tuple[int, int]
) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise StorageError(_masters_recovery(path, "it is a link, a hard link or not a regular file"))
    observed = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
    if observed != (*owner, POSTFIX_FILE_MODE):
        found = f"{observed[0]}:{observed[1]} mode {observed[2]:04o}"
        expected = f"{owner[0]}:{owner[1]} mode {POSTFIX_FILE_MODE:04o}"
        raise StorageError(_masters_recovery(path, f"owner, group and mode are {found}, expected {expected}"))
    descriptor = os.open(MASTERS_FILE, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        content = stream.read()
    try:
        matches = verify_masters_file(content, password)
    except ValueError:
        matches = False
    if not matches:
        raise StorageError(_masters_recovery(path, "it does not hold the master entry of the quota master credential"))


def _create_masters_file(directory: int, content: bytes, uid: int, gid: int) -> None:
    temporary = f".{MASTERS_FILE}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, POSTFIX_FILE_MODE, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), POSTFIX_FILE_MODE)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, MASTERS_FILE, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.unlink(temporary, dir_fd=directory)


def _protect_entry(directory: int, path: Path, uid: int, gid: int) -> str:
    existing = _lstat_at(directory, path.name)
    if existing is None:
        descriptor = os.open(
            path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, QUOTA_FILE_MODE, dir_fd=directory
        )
        try:
            os.fchown(descriptor, uid, gid)
            os.fchmod(descriptor, QUOTA_FILE_MODE)
        finally:
            os.close(descriptor)
        log.info("created %s (uid %d, gid %d, mode %03o)", path, uid, gid, QUOTA_FILE_MODE)
        return "created"
    # O_PATH needs no read permission and pins the inode; a link is opened as the link and refused below.
    handle = os.open(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            message = f"{path} is a link, not a regular file or hard-linked; it is not replaced. {_QUOTA_RECOVERY}"
            raise StorageError(message)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (uid, gid, QUOTA_FILE_MODE):
            return "verified"
        _chown_path(_proc_path(handle), uid, gid)
        _chmod_path(_proc_path(handle), QUOTA_FILE_MODE)
        log.warning("corrected owner, group and mode of %s (content untouched)", path)
        return "fixed"
    finally:
        os.close(handle)


def link_managed_files(config_dir: Path) -> list[Path]:
    """Link each managed file from the DMS config root (`<name> -> managed/<name>`); never replaces an entry.

    The job owns this step because the manager mounts the config root read-only. A link may dangle until the
    manager writes the file; an existing file or link of the operator stays as it is.
    """
    try:
        handle = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        message = f"cannot open the DMS config root {config_dir}: {error.strerror or error}; {_LINK_RECOVERY}"
        raise StorageError(message) from error
    created: list[Path] = []
    try:
        for name in (*MANAGED_FILES, MASTERS_FILE):
            if _lstat_at(handle, name) is not None:
                continue
            try:
                os.symlink(f"{LINK_DIR}/{name}", name, dir_fd=handle)
            except OSError as error:
                message = f"cannot link {config_dir / name}: {error.strerror or error}; {_LINK_RECOVERY}"
                raise StorageError(message) from error
            created.append(config_dir / name)
    finally:
        os.close(handle)
    for path in created:
        log.info("linked %s -> %s/%s", path, LINK_DIR, path.name)
    return created


@dataclass(frozen=True)
class LogAccess:
    """Outcome of the log access step: one of the LOG_ACCESS_* states and a sentence the job logs."""

    state: str
    detail: str


def grant_log_access(directory: Path, *, uid: int | None = None, gid: int | None = None) -> LogAccess:
    """Let the manager user read the DMS log directory; idempotent and never beyond read for that one user.

    A default ACL makes files DMS creates later readable, an access ACL does the same for the files already
    there. A filesystem without ACLs gets a setgid directory with the manager group instead. Owner, group and
    mode of DMS files are never changed. A state that grants nothing is returned, not raised.
    """
    uid = MANAGER_UID if uid is None else uid
    gid = MANAGER_GID if gid is None else gid
    try:
        handle = os.open(directory, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return LogAccess(LOG_ACCESS_NOT_MOUNTED, f"{directory} does not exist; the job has no log mount")
    except OSError as error:
        return LogAccess(LOG_ACCESS_UNSUPPORTED, f"{directory} is a symbolic link or not a directory: {error.strerror}")
    try:
        info = os.fstat(handle)
        if info.st_uid != _effective_uid() and not _holds_fowner():
            owner = f"{directory} is owned by uid {info.st_uid}; the job holds no CAP_FOWNER, so it cannot change it"
            return LogAccess(LOG_ACCESS_FOREIGN_OWNER, owner)
        try:
            return _grant_acl(handle, directory, info, uid)
        except OSError as error:
            if error.errno in _NO_ACL_ERRNOS:
                return _grant_group(handle, directory, info, gid)
            return LogAccess(LOG_ACCESS_UNSUPPORTED, f"cannot set an ACL on {directory}: {error.strerror or error}")
    finally:
        os.close(handle)


def _grant_acl(handle: int, directory: Path, info: os.stat_result, uid: int) -> LogAccess:
    mode = stat.S_IMODE(info.st_mode)
    # The default entry is read only: it is copied to files, and the directory holds no subdirectories to search.
    changed = _set_read_acl(handle, _ACL_DEFAULT, mode, uid, _PERM_READ)
    changed |= _set_read_acl(handle, _ACL_ACCESS, mode, uid, _PERM_READ | _PERM_EXECUTE)
    skipped = _grant_files(handle, uid)
    detail = f"uid {uid} has read access to {directory} by ACL" + (" (already set)" if not changed else "")
    if skipped:
        detail += f"; {len(skipped)} file(s) were left alone: {', '.join(sorted(skipped))}"
    return LogAccess(LOG_ACCESS_ACL, detail)


def _grant_files(handle: int, uid: int) -> list[str]:
    """Add the read entry on regular files already present, because a default ACL is not retroactive.

    Returns the names left alone (hard-linked, or the ACL call failed); links and directories are not log files.
    """
    skipped: list[str] = []
    try:
        listing = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
    except PermissionError:
        return ["(directory not listable)"]
    try:
        with os.scandir(listing) as entries:
            names = [entry.name for entry in entries]
        skipped.extend(name for name in names if not _grant_file(listing, name, uid))
    finally:
        os.close(listing)
    return skipped


def _grant_file(listing: int, name: str, uid: int) -> bool:
    try:
        file_handle = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=listing)
    except OSError:
        return False
    try:
        info = os.fstat(file_handle)
        if not stat.S_ISREG(info.st_mode):
            return True
        if info.st_nlink != 1:
            return False
        _set_read_acl(file_handle, _ACL_ACCESS, stat.S_IMODE(info.st_mode), uid, _PERM_READ)
    except OSError:
        return False
    finally:
        os.close(file_handle)
    return True


def _set_read_acl(handle: int, attribute: str, mode: int, uid: int, permission: int) -> bool:
    path = _proc_path(handle)
    try:
        current: bytes | None = os.getxattr(path, attribute)
    except OSError as error:
        if error.errno != errno.ENODATA:
            raise
        current = None
    try:
        updated = _with_user_entry(current, mode, uid, permission)
    except ValueError as error:
        raise OSError(errno.EINVAL, str(error)) from error
    if updated == current:
        return False
    os.setxattr(path, attribute, updated)
    return True


def _with_user_entry(current: bytes | None, mode: int, uid: int, permission: int) -> bytes:
    """The ACL with exactly one entry for ``uid``; every other entry keeps its permissions.

    Without an ACL the base entries mirror the mode bits. The mask is only ever raised to the new permission.
    """
    if current is None:
        entries = [
            (_ACL_USER_OBJ, (mode >> 6) & 7, _ACL_UNDEFINED_ID),
            (_ACL_GROUP_OBJ, (mode >> 3) & 7, _ACL_UNDEFINED_ID),
            (_ACL_OTHER, mode & 7, _ACL_UNDEFINED_ID),
        ]
    else:
        if (
            len(current) < _ACL_HEADER
            or (len(current) - _ACL_HEADER) % _ACL_ENTRY
            or struct.unpack_from("<I", current)[0] != _ACL_VERSION
        ):
            message = "the ACL attribute has an unknown format"
            raise ValueError(message)
        entries = [
            struct.unpack_from("<HHI", current, offset) for offset in range(_ACL_HEADER, len(current), _ACL_ENTRY)
        ]
    entries = [entry for entry in entries if entry[0] != _ACL_USER or entry[2] != uid]
    entries.append((_ACL_USER, permission, uid))
    masks = [entry[1] for entry in entries if entry[0] == _ACL_MASK]
    group_class = 0
    for tag, perm, _ in entries:
        if tag in (_ACL_GROUP_OBJ, _ACL_USER, _ACL_GROUP):
            group_class |= perm
    entries = [entry for entry in entries if entry[0] != _ACL_MASK]
    entries.append((_ACL_MASK, (masks[0] | permission) if masks else group_class, _ACL_UNDEFINED_ID))
    entries.sort(key=lambda entry: (entry[0], entry[2]))
    return struct.pack("<I", _ACL_VERSION) + b"".join(struct.pack("<HHI", *entry) for entry in entries)


def _grant_group(handle: int, directory: Path, info: os.stat_result, gid: int) -> LogAccess:
    """Setgid directory in the manager group: files created inside inherit the group (weaker than an ACL).

    The mode is set before the group; a chown first would silently drop the setgid bit.
    """
    mode = stat.S_IMODE(info.st_mode)
    wanted = mode | stat.S_ISGID | 0o050
    try:
        if wanted != mode:
            _chmod_path(_proc_path(handle), wanted)
        if info.st_gid != gid:
            _chown_path(_proc_path(handle), -1, gid)
        after = os.fstat(handle)
    except OSError as error:
        return LogAccess(
            LOG_ACCESS_UNSUPPORTED, f"no ACL and no setgid group on {directory}: {error.strerror or error}"
        )
    if after.st_gid != gid or not after.st_mode & stat.S_ISGID:
        return LogAccess(LOG_ACCESS_UNSUPPORTED, f"no ACL and the setgid group on {directory} did not take effect")
    note = "only files created from now on are readable"
    return LogAccess(LOG_ACCESS_SETGID, f"the filesystem of {directory} has no ACLs; setgid group {gid} set; {note}")


def _effective_uid() -> int:
    return os.geteuid()


_CAP_FOWNER = 3


def _holds_fowner() -> bool:
    """True when CapEff of this process has CAP_FOWNER; an unreadable status counts as not held."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("CapEff:"):
                return bool(int(line.split()[1], 16) >> _CAP_FOWNER & 1)
    except OSError, ValueError, IndexError:
        return False
    return False


def _lstat_at(handle: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=handle, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _check_targets(targets: list[Path], protected: list[Path]) -> None:
    for target in targets:
        if not target.is_absolute():
            message = f"{OWNED_DIRS_ENV} entry '{target}' is not an absolute path"
            raise StorageError(message)
        for other in protected:
            # The managed directory is its own mount inside the DMS config root and belongs to the manager.
            if target == other / LINK_DIR:
                continue
            if target == other or target in other.parents or other in target.parents:
                message = f"{target} overlaps {other}, which the prepare step never touches"
                raise StorageError(message)


def _prepare_directory(directory: Path, mode: int, owners: tuple[int, int], gid: int, report: PrepareReport) -> None:
    owner, uid = owners
    try:
        before = _lstat(directory)
        if before is None:
            directory.parent.mkdir(parents=True, exist_ok=True)
            directory.mkdir(mode=mode)
            report.created.append(directory)
            log.info("created %s", directory)
        elif not stat.S_ISDIR(before.st_mode):
            message = f"{directory} is a symbolic link or not a directory; the prepare step does not follow it"
            raise StorageError(message)
        # O_PATH needs no permission on the directory itself and pins the inode against replacement.
        handle = os.open(directory, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise StorageError(_describe(directory, error)) from error
    try:
        current = os.fstat(handle)
        if _is_prepared(current, mode, owner, gid):
            log.info("%s already prepared (uid %d, gid %d, mode %03o)", directory, owner, gid, mode)
            return
        _fix_entries(handle, directory, uid, gid, report)
        _hand_over(handle, os.fstat(handle), mode, owner, gid)
        report.changed.append(directory)
        log.info("prepared %s (uid %d, gid %d, mode %03o)", directory, owner, gid, mode)
    except OSError as error:
        raise StorageError(_describe(directory, error)) from error
    finally:
        os.close(handle)


def _is_prepared(current: os.stat_result, mode: int, uid: int, gid: int) -> bool:
    return current.st_uid == uid and current.st_gid == gid and stat.S_IMODE(current.st_mode) == mode


def _hand_over(handle: int, current: os.stat_result, mode: int, uid: int, gid: int) -> None:
    # chmod needs ownership and the job holds no CAP_FOWNER: take the directory first when someone else owns it.
    if stat.S_IMODE(current.st_mode) != mode:
        if current.st_uid != os.geteuid():
            _chown_path(_proc_path(handle), os.geteuid(), os.getegid())
        _chmod_path(_proc_path(handle), mode)
    if current.st_uid != uid or current.st_gid != gid or stat.S_IMODE(current.st_mode) != mode:
        _chown_path(_proc_path(handle), uid, gid)


def _fix_entries(handle: int, directory: Path, uid: int, gid: int, report: PrepareReport) -> None:
    """Give wrong-owned manager files directly inside to the manager; no symlink, no descent, no shared inode."""
    try:
        listing = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
    except PermissionError:
        log.warning("cannot read %s as the job user; its files keep their owner", directory)
        return
    try:
        with os.scandir(listing) as entries:
            names = [entry.name for entry in entries]
        for name in names:
            _fix_entry(listing, directory / name, uid, gid, report)
    finally:
        os.close(listing)


def _fix_entry(listing: int, path: Path, uid: int, gid: int, report: PrepareReport) -> None:
    name = path.name
    if name in (QUOTA_FILE_NAME, COMMANDS_FILE):
        return
    info = os.stat(name, dir_fd=listing, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        if stat.S_ISLNK(info.st_mode) or stat.S_ISDIR(info.st_mode):
            log.warning("left %s untouched (symlink or directory)", path)
            report.skipped.append(path)
        return
    if info.st_nlink != 1:
        log.warning("left %s untouched (hard-linked)", path)
        report.skipped.append(path)
        return
    if info.st_uid == uid and info.st_gid == gid:
        return
    _chown_at(listing, name, uid, gid)
    report.fixed_files.append(path)
    log.info("gave %s to uid %d, gid %d", path, uid, gid)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _proc_path(handle: int) -> str:
    return f"/proc/self/fd/{handle}"


def _chown_path(path: str, uid: int, gid: int) -> None:
    os.chown(path, uid, gid)


def _chmod_path(path: str, mode: int) -> None:
    Path(path).chmod(mode)


def _chown_at(listing: int, name: str, uid: int, gid: int) -> None:
    os.chown(name, uid, gid, dir_fd=listing, follow_symlinks=False)


def _describe(directory: Path, error: OSError) -> str:
    return f"cannot prepare {directory}: {error.strerror or error}; {_RECOVERY}"
