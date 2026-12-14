#!/usr/bin/env python3
#
# tests/provisioning/conftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Every provisioning test runs in its own temporary tree, as the unprivileged user that runs it.

The job's production defaults point at /srv and its files belong to uid 10001. Neither is reachable
for a CI user, and a test must never write to the real paths of the host it runs on.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from app.provisioning import __main__ as cli
from app.provisioning import inputs, keys, master, prepare

if TYPE_CHECKING:
    from pathlib import Path

_DEFAULTS = (
    "DEFAULT_CONFIG_DIR",
    "DEFAULT_TLS_DIR",
    "DEFAULT_MANAGER_SECRETS_DIR",
    "DEFAULT_MANAGED_DIR",
)


@pytest.fixture(autouse=True)
def isolated_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # An unset directory variable then lands in the test's tree, never on the real /srv paths.
    for name in _DEFAULTS:
        monkeypatch.setattr(inputs, name, str(tmp_path / "unconfigured" / name.lower()))
    for module in (keys, master, prepare, cli):
        monkeypatch.setattr(module, "MANAGER_UID", os.getuid(), raising=False)
        monkeypatch.setattr(module, "MANAGER_GID", os.getgid(), raising=False)
    monkeypatch.setattr(keys, "KEY_OWNER_UID", os.geteuid())
    if os.geteuid() != 0:
        monkeypatch.setattr(cli, "QUOTA_FILE_OWNER", os.geteuid())
