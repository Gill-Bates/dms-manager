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

PREPARED = "DMS automatisch vorbereitet"
OPERATIONAL = "DMS betriebsbereit"
ADOPTION_PENDING = "Initialübernahme ausstehend"
ADOPTION_CONFIRMED = "Initialübernahme bestätigt"


@dataclass(frozen=True)
class StatusItem:
    label: str
    status: str
    detail: str
    at: datetime | None = None


def provisioning_status(
    config_dir: Path, *, initialized: bool, dms_reachable: bool
) -> tuple[StatusItem, StatusItem, StatusItem]:
    """The prepared state, the operational state and the adoption state (pending or confirmed)."""
    return (_prepared(config_dir), _operational(dms_reachable), _adoption(initialized))


def _prepared(config_dir: Path) -> StatusItem:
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


def _operational(dms_reachable: bool) -> StatusItem:
    if dms_reachable:
        return StatusItem(OPERATIONAL, "ready", "DMS answered the last read of its actual state.")
    return StatusItem(OPERATIONAL, "unavailable", "DMS could not be read completely; check the mail server container.")


def _adoption(initialized: bool) -> StatusItem:
    if initialized:
        return StatusItem(ADOPTION_CONFIRMED, "ready", "A confirmed desired-state snapshot exists.")
    return StatusItem(ADOPTION_PENDING, "pending", "Adoption records the observed state; it changes nothing in DMS.")


def _parse(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
