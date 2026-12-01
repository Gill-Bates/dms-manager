#!/usr/bin/env python3
#
# app/provisioning/legacy.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read-only detection of state left by the former two-phase setup (dms.env, dms-bootstrap).
Nothing is converted or deleted: the finding names the cause, the affected path and the recovery step.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .inputs import DEFAULT_MANAGER_SECRETS_DIR, managed_directory

if TYPE_CHECKING:
    from collections.abc import Mapping
LEGACY_START_FILE = "dms.env"
LEGACY_CREDENTIALS_FILE = ".bootstrap-mailbox-credentials"
_HOST_PATHS = {
    LEGACY_START_FILE: "mailserver/managed/dms.env",
    LEGACY_CREDENTIALS_FILE: "manager/secrets/.bootstrap-mailbox-credentials",
}
_CAUSES = {
    LEGACY_START_FILE: (
        "A start file of the former two-phase setup exists. The mail server no longer reads it; "
        "the setup wizard configures it instead."
    ),
    LEGACY_CREDENTIALS_FILE: (
        "A credentials file of the former dms-bootstrap job exists. The wizard sets the postmaster password now."
    ),
}


@dataclass(frozen=True)
class LegacyFinding:
    """One leftover: what it is, where it is, and the exact step that clears it."""

    code: str
    path: str
    host_path: str
    cause: str
    recovery: str


def detect_legacy_state(environment: Mapping[str, str]) -> tuple[LegacyFinding, ...]:
    """Leftovers of the old flow in the directories the manager sees; an unreadable directory reports nothing."""
    secrets = Path(environment.get("DMS_MANAGER_SECRETS_DIR") or DEFAULT_MANAGER_SECRETS_DIR)
    locations = {LEGACY_START_FILE: managed_directory(environment), LEGACY_CREDENTIALS_FILE: secrets}
    return tuple(
        _finding(name, directory / name) for name, directory in locations.items() if os.path.lexists(directory / name)
    )


def _finding(name: str, path: Path) -> LegacyFinding:
    host_path = _HOST_PATHS[name]
    recovery = (
        "In the directory that holds docker-compose.yml: "
        "1. docker compose --profile dms down (with the old compose file). "
        "2. Replace docker-compose.yml with the one of the current release. "
        f"3. rm {host_path}. "
        "4. docker compose up -d, then finish the setup wizard. "
        "Existing mail data is not converted and stays in mailserver/mail."
    )
    return LegacyFinding(name, str(path), host_path, _CAUSES[name], recovery)
