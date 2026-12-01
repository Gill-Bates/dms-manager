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

import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.v17 import MANAGED_FILES, QUOTAS_FILE

from .master import MASTERS_FILE
from .rspamd import COMMANDS_FILE, RspamdOutcome, provision_rspamd
from .service import StorageError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

# The runtime user of docker/Dockerfile (groupadd/useradd and USER); tests/deploy checks both stay equal.
MANAGER_UID = 10001
MANAGER_GID = 10001
OWNED_DIRS_ENV = "DMS_MANAGER_OWNED_DIRS"
DEFAULT_OWNED_DIRS = ("/var/lib/dms-manager", "/var/backups/dms-manager", "/srv/dms-managed", "/srv/dms-tls")
PRIVATE_DIR_MODE = 0o700
# Root-owned and sticky: the manager (group member) creates and replaces its own files but can neither remove nor
# rename the root-owned quota file, which DMS 17 may (re)create as root through a link (docs/security/overview.md).
MANAGED_DIR_MODE = 0o1775
QUOTA_FILE_MODE = 0o664
ROOT_OWNED_DIRS = frozenset({"/srv/dms-managed"})
QUOTA_FILE_NAME = QUOTAS_FILE
# DMS reads the certificate files as root; the key file keeps its own 0600 mode.
TLS_DIR_MODE = 0o755
DIR_MODES = {"/srv/dms-managed": MANAGED_DIR_MODE, "/srv/dms-tls": TLS_DIR_MODE}
_RECOVERY = "run the dms-prepare job with CAP_CHOWN on this volume, or give the directory to the manager user by hand"

_QUOTA_RECOVERY = (
    "a link, a hard link (another name for the same file, for example one made by the manager) or a non-regular "
    "file is never replaced; find and remove the other names or move the file away after saving its content, "
    "then run the dms-prepare job again"
)
_LINK_RECOVERY = "make the config root writable for root (owner root, mode 0755), then run docker compose up again"
LINK_DIR = "managed"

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
        # Only the directory itself is root-owned; the files inside stay the manager's (the quota file is separate).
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


def provision_rspamd_access(secrets_dir: Path, managed_dir: Path, config_dir: Path) -> RspamdOutcome:
    """Provision the Rspamd controller access (credential, root-owned hashes file, link); see `rspamd.py`."""
    return provision_rspamd(secrets_dir, managed_dir, config_dir)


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
