#!/usr/bin/env python3
#
# tests/fake_installer.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""A test-only stand-in for the executor's install-managed, so volume test worlds can write managed files."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.config import inplace
from app.config.volume import EXECUTOR_INSTALLED, ManagedInstaller, ManagedVolume


def fake_installer(root: Path) -> ManagedInstaller:
    """Install the staged content into ``root`` atomically; the file mode of an existing file is kept."""
    staging = root.parent / f".{root.name}-staging"
    staging.mkdir(exist_ok=True)

    def install(name: str) -> Mapping[str, Any]:
        staged = staging / name
        data = staged.read_bytes()
        inplace.validate_content(name, data)
        target = root / name
        mode = target.stat().st_mode & 0o7777 if target.exists() else 0o644
        temporary = target.with_name(f".{name}.fake")
        temporary.write_bytes(data)
        temporary.chmod(mode)
        temporary.replace(target)
        staged.unlink()
        return {"sha256": hashlib.sha256(data).hexdigest()}

    return ManagedInstaller(EXECUTOR_INSTALLED, staging, install)


def attached[V: ManagedVolume](volume: V, root: Path) -> V:
    """Attach the fake installer to ``volume`` and return it."""
    volume.install_through(fake_installer(root))
    return volume
