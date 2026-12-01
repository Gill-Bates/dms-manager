#!/usr/bin/env python3
#
# app/provisioning/state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read-only installation state: fresh, partial or existing (Requirement 52, decision D5).

Only evidence that is positively empty counts as fresh; anything unreadable or unusual is existing, so a
restart never runs first-start steps on data that may be in use.
"""

from __future__ import annotations

import os
import stat
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.v17 import MANAGED_FILES
from app.config.volume import LOCK_NAME

from .keys import BACKUP_KEY_FILE, MARKER_FILE, SESSION_KEY_FILE, installation_is_new
from .master import CREDENTIAL_FILE, MASTERS_FILE
from .prepare import LINK_DIR
from .rspamd import COMMANDS_FILE, LINK_DIR_NAME, LINK_NAME, LINK_TARGET
from .rspamd import CREDENTIAL_FILE as RSPAMD_CREDENTIAL_FILE
from .service import STATE_PENDING, ProvisioningError, StorageError, read_marker

if TYPE_CHECKING:
    from collections.abc import Iterable

_IGNORED_CONFIG_ENTRIES = frozenset({"lost+found"})
# What dms-prepare and the manager create in the config root: `<name> -> managed/<name>` links and the `managed`
# directory (the DMS mount point, or the manager's own files below it). Nothing else is recognized.
_PREPARE_LINKS = {name: f"{LINK_DIR}/{name}" for name in (*MANAGED_FILES, MASTERS_FILE)}
# The manager creates its lock file at its start (recovery of an interrupted quota write).
_MANAGER_FILES = frozenset(_PREPARE_LINKS) | {COMMANDS_FILE, LOCK_NAME}
_START_DIR = "start"
# What dms-prepare itself leaves in the secrets directory before the wizard ran: the keys, their marker and the
# generated quota master credential. They never turn a fresh or interrupted first installation into an existing one.
_PREPARED_SECRETS = frozenset({SESSION_KEY_FILE, BACKUP_KEY_FILE, MARKER_FILE, CREDENTIAL_FILE, RSPAMD_CREDENTIAL_FILE})


class InstallationState(StrEnum):
    FRESH = "fresh"
    PARTIAL = "partial"
    EXISTING = "existing"


def detect_installation_state(owned: Iterable[Path], secrets_dir: Path, config_dir: Path) -> InstallationState:
    """Classify the installation from the manager directories, the key directory and the DMS config root."""
    keys_present = [
        name for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE, CREDENTIAL_FILE) if _present(secrets_dir / name)
    ]
    if _present(secrets_dir / MARKER_FILE) or config_state(config_dir) == STATE_PENDING:
        return InstallationState.PARTIAL
    nothing_else = installation_is_new(owned) and config_state(config_dir) == "fresh"
    if keys_present and nothing_else:
        return InstallationState.PARTIAL
    if nothing_else and not _has_entries(secrets_dir):
        return InstallationState.FRESH
    return InstallationState.EXISTING


def is_first_install(owned: Iterable[Path], secrets_dir: Path, config_dir: Path) -> bool:
    """True only when the installation is demonstrably a first one; unreadable or unusual evidence means no.

    All of these must hold: every manager directory (data, backups, managed, TLS) is missing or empty, the DMS
    config root holds nothing but the dms-prepare links and no marker, and the secrets directory holds nothing but
    what dms-prepare writes itself (keys, key marker, quota master credential).
    """
    return (
        installation_is_new(owned)
        and config_state(config_dir) == "fresh"
        and _only_entries(secrets_dir, _PREPARED_SECRETS)
    )


def _only_entries(directory: Path, allowed: frozenset[str]) -> bool:
    try:
        with os.scandir(directory) as entries:
            return all(entry.name in allowed for entry in entries)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def config_state(config_dir: Path) -> str:
    """fresh, pending, complete or existing for the DMS config root; a damaged marker counts as existing.

    Only the dms-prepare links and the manager's own artifacts keep a root fresh; any other entry, a link that
    points elsewhere, a real file in place of a link, or anything unreadable counts as existing.
    """
    try:
        marker = read_marker(config_dir)
    except ProvisioningError, StorageError:
        return "existing"
    if marker is not None:
        return marker.state
    return "fresh" if _only_prepared_entries(config_dir) else "existing"


def _only_prepared_entries(config_dir: Path) -> bool:
    try:
        with os.scandir(config_dir) as entries:
            return all(_is_prepared_entry(config_dir, entry) for entry in entries)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _is_prepared_entry(config_dir: Path, entry: os.DirEntry[str]) -> bool:
    if entry.name in _IGNORED_CONFIG_ENTRIES:
        return True
    try:
        if entry.name == LINK_DIR:
            return _is_managed_directory(config_dir / LINK_DIR)
        if entry.name == LINK_DIR_NAME:
            return _is_rspamd_directory(config_dir / LINK_DIR_NAME)
        expected = _PREPARE_LINKS.get(entry.name)
        return expected is not None and entry.is_symlink() and Path(entry.path).readlink().as_posix() == expected
    except OSError:
        return False


def _is_rspamd_directory(path: Path) -> bool:
    """A real directory holding at most the dms-prepare link to the Rspamd hashes file."""
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        return False
    with os.scandir(path) as entries:
        return all(
            entry.name == LINK_NAME and entry.is_symlink() and Path(entry.path).readlink().as_posix() == LINK_TARGET
            for entry in entries
        )


def _is_managed_directory(path: Path) -> bool:
    """A real directory holding at most the manager's files; `start` may hold plain files only."""
    if not stat.S_ISDIR(os.lstat(path).st_mode):
        return False
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name == _START_DIR:
                if not entry.is_dir(follow_symlinks=False) or not _only_regular_files(Path(entry.path)):
                    return False
            elif entry.name not in _MANAGER_FILES or not entry.is_file(follow_symlinks=False):
                return False
    return True


def _only_regular_files(path: Path) -> bool:
    with os.scandir(path) as entries:
        return all(entry.is_file(follow_symlinks=False) for entry in entries)


def _has_entries(directory: Path, ignored: frozenset[str] = frozenset()) -> bool:
    try:
        with os.scandir(directory) as entries:
            return any(entry.name not in ignored for entry in entries)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _present(path: Path) -> bool:
    return os.path.lexists(path)
