#!/usr/bin/env python3
#
# app/provisioning/adopt.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Move the managed files of an existing installation into the managed directory and link them (model M2b).
Explicit and idempotent: nothing else touches an existing installation. Every file is checked before
the first one is changed; each moved file is copied to a backup first. Symbolic links to somewhere
else, hard links and other file types stop the run.
"""

from __future__ import annotations

import logging
import os
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.v17 import MANAGED_FILES

from .service import (
    LINK_DIR,
    ProvisioningError,
    StorageError,
    _fsync_directory,
    _link_target,
    _read_file,
    _write_atomic,
    link_state,
)

BACKUP_DIR = ".dms-manager-adopt-backup"
_FILE_MODE = 0o644
_PRIVATE_FILE = 0o600
_PRIVATE_DIR = 0o700
_PUBLIC_DIR = 0o755
log = logging.getLogger("dms-provisioning")


@dataclass
class AdoptReport:
    moved: list[str] = field(default_factory=list)
    linked: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    backup: Path | None = None


@dataclass(frozen=True)
class _Run:
    stamp: str
    owner: tuple[int, int] | None
    report: AdoptReport


def adopt_managed(
    config_dir: Path, managed_dir: Path, *, owner: tuple[int, int] | None = None, now: datetime | None = None
) -> AdoptReport:
    """Make every managed file a real file in ``managed_dir`` and link it from ``config_dir``."""
    for directory in (config_dir, managed_dir):
        if not directory.is_dir():
            message = f"{directory} is not a mounted directory"
            raise StorageError(message)
    plan = _plan(config_dir, managed_dir)
    report = AdoptReport()
    work = {name: action for name, action in plan.items() if action != "done"}
    report.unchanged = [name for name, action in plan.items() if action == "done"]
    if not work:
        log.info("the managed files are already linked from %s, nothing changed", config_dir)
        return report
    if not os.access(managed_dir, os.W_OK | os.X_OK):
        message = (
            f"no write permission on {managed_dir}: run the job with --cap-add DAC_OVERRIDE "
            "(the directory belongs to the manager user)"
        )
        raise StorageError(message)
    (config_dir / LINK_DIR).mkdir(mode=_PUBLIC_DIR, exist_ok=True)
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    try:
        for name, action in work.items():
            _adopt_one(config_dir, managed_dir, name, action, _Run(stamp, owner, report))
    except OSError as error:
        message = f"adopting the managed files failed: {error.strerror or error}"
        raise StorageError(message) from error
    _fsync_directory(config_dir)
    log.info(
        "adopted %d file(s) into %s, linked %d; backup %s",
        len(report.moved),
        managed_dir,
        len(report.linked),
        report.backup or "not needed",
    )
    return report


def _plan(config_dir: Path, managed_dir: Path) -> dict[str, str]:
    """name -> done, move, link or create; any unsafe entry raises before something was written."""
    plan: dict[str, str] = {}
    problems: list[str] = []
    for name in MANAGED_FILES:
        problem, action = _classify(config_dir, managed_dir, name)
        if problem:
            problems.append(problem)
        else:
            plan[name] = action
    if problems:
        message = "; ".join(problems)
        raise ProvisioningError(message, "Nothing was changed; resolve these entries by hand and run the command again")
    return plan


def _classify(config_dir: Path, managed_dir: Path, name: str) -> tuple[str, str]:
    config_state = link_state(config_dir, name)
    managed_kind = _kind(managed_dir / name)
    problem = ""
    action = "create"
    if config_state == "foreign":
        problem = f"{config_dir / name} is a {_kind(config_dir / name)} that does not link to {_link_target(name)}"
    elif managed_kind not in {"absent", "file"}:
        problem = f"{managed_dir / name} is a {managed_kind}, not a regular file"
    elif config_state == "linked":
        action = "done"
        if managed_kind != "file":
            problem = f"{config_dir / name} links to a missing file"
    elif config_state == "file":
        action = "move"
        if os.lstat(config_dir / name).st_nlink != 1:
            problem = f"{config_dir / name} is hard-linked"
        elif managed_kind == "file" and _read_file(config_dir / name) != _read_file(managed_dir / name):
            problem = f"{managed_dir / name} exists with other content than {config_dir / name}"
    elif managed_kind == "file":
        action = "link"
    return problem, action


def _kind(path: Path) -> str:
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return "absent"
    if stat.S_ISLNK(mode):
        return "symbolic link"
    return "file" if stat.S_ISREG(mode) else "special entry"


def _adopt_one(config_dir: Path, managed_dir: Path, name: str, action: str, run: _Run) -> None:
    if action == "move":
        content = _read_file(config_dir / name) or b""
        run.report.backup = _backup(config_dir, name, content, run.stamp)
        _write_atomic(managed_dir / name, content, _FILE_MODE)
        run.report.moved.append(name)
    elif action == "create":
        _write_atomic(managed_dir / name, b"", _FILE_MODE)
    if action in {"move", "create"} and run.owner is not None:
        os.chown(managed_dir / name, *run.owner)
    link = config_dir / f".{name}.adopt.lnk"
    link.unlink(missing_ok=True)
    link.symlink_to(_link_target(name))
    link.replace(config_dir / name)
    run.report.linked.append(name)


def _backup(config_dir: Path, name: str, content: bytes, stamp: str) -> Path:
    folder = config_dir / BACKUP_DIR / stamp
    folder.parent.mkdir(mode=_PRIVATE_DIR, exist_ok=True)
    folder.mkdir(mode=_PRIVATE_DIR, exist_ok=True)
    _write_atomic(folder / name, content, _PRIVATE_FILE)
    return folder
