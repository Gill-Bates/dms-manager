#!/usr/bin/env python3
#
# app/services/provisioning_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The four first-provisioning states shown by the Web_GUI (Requirement 52.23).

Read-only: the marker comes from the read-only config mount, the rest from the drift state view.
Nothing here applies a change or opens a DMS write.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.provisioning.service import STATE_COMPLETE, ProvisioningError, StorageError, read_marker

log = logging.getLogger(__name__)

PREPARED = "DMS prepared automatically"


@dataclass(frozen=True)
class StatusItem:
    label: str
    status: str
    detail: str
    at: datetime | None = None


def prepared_status(config_dir: Path) -> StatusItem:
    """Whether the automatic first start left its completed marker in the read-only config mount."""
    try:
        marker = read_marker(config_dir)
    except (ProvisioningError, StorageError) as error:
        log.warning("provisioning marker unreadable: %s", error)
        return StatusItem(PREPARED, "unknown", "The provisioning marker is unreadable; see the bootstrap log.")
    if marker is None:
        return StatusItem(PREPARED, "unknown", "No provisioning marker: not prepared by the automatic first start.")
    if marker.state != STATE_COMPLETE:
        return StatusItem(PREPARED, "pending", "The automatic preparation was interrupted; rerun the bootstrap.")
    return StatusItem(PREPARED, "ready", f"Prepared for {marker.address}.", _parse(marker.provisioned_at))


def _parse(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
