#!/usr/bin/env python3
#
# app/provisioning/service.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Errors and the read-only provisioning marker of earlier installations (Requirement 52).

The manager writes the DMS start files itself (app/services/dms_start_writer.py); nothing here provisions a volume.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

MARKER_FILE = ".dms-manager-provisioning.json"
MARKER_VERSION = 1
STATE_PENDING = "pending"
STATE_COMPLETE = "complete"
# The runtime user of docker/Dockerfile (groupadd/useradd and USER); tests/provisioning checks both stay equal.
MANAGER_UID = 10001
MANAGER_GID = 10001
_MAX_FILE_BYTES = 1_000_000

log = logging.getLogger("dms-provisioning")


class ProvisioningError(RuntimeError):
    """The state is not safe to continue; nothing was changed beyond what the message says."""

    def __init__(self, message: str, recovery: str = "") -> None:
        super().__init__(f"{message}. {recovery}".strip() if recovery else message)


class StorageError(RuntimeError):
    """A volume is missing or not writable."""


@dataclass(frozen=True)
class Marker:
    state: str
    hostname: str
    domain: str
    tls_mode: str
    address: str
    accounts_sha256: str
    cert_sha256: str
    key_sha256: str
    provisioned_at: str
    version: int = MARKER_VERSION
    masters_sha256: str = ""

    def to_bytes(self) -> bytes:
        return (json.dumps(asdict(self), indent=2, sort_keys=True) + "\n").encode()

    @classmethod
    def from_bytes(cls, raw: bytes) -> Marker:
        try:
            marker = cls(**json.loads(raw))
        except (ValueError, TypeError) as error:
            message = f"the marker file {MARKER_FILE} is damaged"
            raise ProvisioningError(message, _MARKER_RECOVERY) from error
        if marker.version != MARKER_VERSION or marker.state not in {STATE_PENDING, STATE_COMPLETE}:
            message = f"the marker file {MARKER_FILE} has an unknown version or state"
            raise ProvisioningError(message, _MARKER_RECOVERY)
        return marker


_MARKER_RECOVERY = "Restore the config volume from a backup; do not delete the marker while DMS data exists"


def read_marker(config_dir: Path) -> Marker | None:
    raw = _read_file(config_dir / MARKER_FILE)
    return None if raw is None else Marker.from_bytes(raw)


def _read_file(path: Path) -> bytes | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as error:
        message = f"cannot read {path}: {error.strerror}"
        raise StorageError(message) from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            message = f"cannot read {path}: not a regular file"
            raise StorageError(message)
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            return stream.read(_MAX_FILE_BYTES)
    except OSError as error:
        message = f"cannot read {path}: {error.strerror}"
        raise StorageError(message) from error
    finally:
        if descriptor >= 0:
            os.close(descriptor)
