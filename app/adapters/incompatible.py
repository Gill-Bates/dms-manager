#!/usr/bin/env python3
#
# app/adapters/incompatible.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The adapter chosen for a DMS release without a released adapter: it reads and writes nothing.
The manager stays reachable and shows ``version_lock_reason``; the Capability_Detector reports
no confirmed version, no available capability and writing locked, so every Apply is refused.
"""

from __future__ import annotations

from app.adapters.base import (
    Availability,
    CapabilityObservation,
    DmsRepr,
    NotTranslatableError,
    OperationCall,
    OperationExecutor,
    OperationResult,
)
from app.adapters.contract import VersionResult
from app.schemas.capabilities import Capability
from app.schemas.domain import ObservationState, SettingValue


class IncompatibleDmsAdapter:
    """Satisfies the DmsAdapter protocol without touching DMS; it never counts as simulated."""

    simulated = False

    def __init__(self, reason: str) -> None:
        self._reason = reason
        self._executor = OperationExecutor({}, availability=lambda _capability: Availability.UNKNOWN, simulated=False)

    def detect_version(self) -> VersionResult:
        return VersionResult(version=None, confirmed=False)

    def detect_capabilities(self) -> list[CapabilityObservation]:
        return [CapabilityObservation(capability=c, state=Availability.UNKNOWN, basis=None) for c in Capability]

    def read_state(self, _keys: list[str]) -> dict[str, SettingValue]:
        return {}

    def to_dms(self, key: str, _value: object) -> DmsRepr:
        raise NotTranslatableError(key, self._reason)

    def from_dms(self, key: str, _representation: DmsRepr) -> SettingValue:
        return SettingValue(key=key, state=ObservationState.UNKNOWN)

    def run_operation(self, call: OperationCall) -> OperationResult:
        return self._executor.run(call)

    def wait_for_writers(self, timeout: float) -> bool:
        return self._executor.wait_for_writers(timeout)

    def version_lock_reason(self) -> str:
        """Why no adapter is active; the detector shows it as the reason writing is locked."""
        return self._reason
