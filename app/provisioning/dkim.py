#!/usr/bin/env python3
#
# app/provisioning/dkim.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DKIM selector map for Rspamd, prepared by `dms-prepare`; not called by the job yet.

The map lives in a root-owned `managed/rspamd/` so the manager user cannot rename or replace it inside the sticky
`managed/` directory, and reaches DMS through the link `rspamd/dkim_selectors.map`. An existing file or link of the
operator is never replaced. Signing uses the map only once `dkim_signing.conf` names it in `selector_map`.
"""

from __future__ import annotations

import contextlib
import logging
import os
import secrets
import stat
from enum import StrEnum
from pathlib import Path

from .service import ProvisioningError

MANAGED_SUBDIR = "rspamd"
MAP_NAME = "dkim_selectors.map"
CONFIG_SUBDIR = "rspamd"
LINK_TARGET = f"../managed/{MANAGED_SUBDIR}/{MAP_NAME}"
_DIR_MODE = 0o755
_MAP_MODE = 0o644
_UNSAFE_DIR = "is not a root-owned directory that only root can write"
_UNSAFE_MAP = "is not a regular, root-owned, single-linked file with mode 0644"

log = logging.getLogger("dms-provisioning")


class DkimProvisioningError(ProvisioningError):
    pass


class MapOutcome(StrEnum):
    CREATED = "created"
    VERIFIED = "verified"
    FOREIGN = "foreign"


def provision_selector_map(managed_dir: Path, config_dir: Path) -> MapOutcome:
    """Create the map (empty) and its link once; idempotent; the link comes last so DMS never sees a partial state."""
    link_state = _link_state(config_dir)
    if link_state is MapOutcome.FOREIGN:
        log.warning("%s/%s/%s is not ours; the DKIM selector map is left as it is", config_dir, CONFIG_SUBDIR, MAP_NAME)
        return MapOutcome.FOREIGN
    subdir = _open_root_dir(managed_dir, MANAGED_SUBDIR)
    try:
        created = _ensure_map(subdir, managed_dir / MANAGED_SUBDIR / MAP_NAME)
    finally:
        os.close(subdir)
    if link_state is MapOutcome.CREATED:
        _create_link(config_dir)
    return MapOutcome.CREATED if created or link_state is MapOutcome.CREATED else MapOutcome.VERIFIED


def _link_state(config_dir: Path) -> MapOutcome:
    """CREATED means the link is still absent, VERIFIED that it is ours."""
    directory = config_dir / CONFIG_SUBDIR
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return MapOutcome.CREATED
    if not stat.S_ISDIR(info.st_mode):
        return MapOutcome.FOREIGN
    try:
        target = str((directory / MAP_NAME).readlink())
    except FileNotFoundError:
        return MapOutcome.CREATED
    except OSError:
        return MapOutcome.FOREIGN
    return MapOutcome.VERIFIED if target == LINK_TARGET else MapOutcome.FOREIGN


def _open_root_dir(parent_dir: Path, name: str, *, check_owner: bool = True) -> int:
    parent = os.open(parent_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, _DIR_MODE, dir_fd=parent)
        try:
            handle = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except OSError as error:
            message = f"{parent_dir / name} {_UNSAFE_DIR}"
            raise DkimProvisioningError(message) from error
    finally:
        os.close(parent)
    info = os.fstat(handle)
    # The config root is outside the manager's reach, so an operator-owned rspamd/ there is acceptable.
    if check_owner and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022):
        os.close(handle)
        message = f"{parent_dir / name} {_UNSAFE_DIR}"
        raise DkimProvisioningError(message)
    return handle


def _ensure_map(directory: int, path: Path) -> bool:
    try:
        info = os.stat(MAP_NAME, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        if _write_empty_map(directory, path):
            log.info("created the empty DKIM selector map %s", path)
            return True
        try:
            info = os.stat(MAP_NAME, dir_fd=directory, follow_symlinks=False)
        except OSError as error:
            message = f"{path} changed while it was created; it was left as it is"
            raise DkimProvisioningError(message) from error
    unsafe = info.st_uid != os.geteuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != _MAP_MODE
    if not stat.S_ISREG(info.st_mode) or unsafe:
        message = f"{path} {_UNSAFE_MAP}; it was left as it is"
        raise DkimProvisioningError(message)
    return False


def _write_empty_map(directory: int, path: Path) -> bool:
    """False when a map appeared concurrently; the caller then checks that map instead of replacing it."""
    temporary = f".{MAP_NAME}.{secrets.token_hex(8)}.tmp"
    try:
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _MAP_MODE, dir_fd=directory
            )
            try:
                os.fchmod(descriptor, _MAP_MODE)
                os.fchown(descriptor, os.geteuid(), os.getegid())
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            try:
                os.link(temporary, MAP_NAME, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                return False
        except OSError as error:
            message = f"{path} could not be created: {error.strerror}"
            raise DkimProvisioningError(message) from error
    finally:
        # A failed cleanup must not mask the original error; the temporary name is never read by DMS.
        with contextlib.suppress(OSError):
            os.unlink(temporary, dir_fd=directory)
    return True


def _create_link(config_dir: Path) -> None:
    sub = _open_root_dir(config_dir, CONFIG_SUBDIR, check_owner=False)
    try:
        os.symlink(LINK_TARGET, MAP_NAME, dir_fd=sub)
    except FileExistsError:
        pass
    finally:
        os.close(sub)
    if _link_state(config_dir) is not MapOutcome.VERIFIED:
        message = f"{config_dir / CONFIG_SUBDIR / MAP_NAME} exists and is not the selector map link; left as it is"
        raise DkimProvisioningError(message)
    log.info("linked %s/%s/%s -> %s", config_dir, CONFIG_SUBDIR, MAP_NAME, LINK_TARGET)
