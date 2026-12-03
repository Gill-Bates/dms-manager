#!/usr/bin/env python3
#
# app/services/setting_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Per-setting availability for the active adapter, derived from the settings registry and the detection result.

The registry stays the only source of managed settings; this view only informs the GUI and API. The
backend preflight remains the binding check.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.adapters.base import Availability
from app.adapters.capability_detector import DetectionResult
from app.adapters.capability_matrix import FunctionSupport
from app.apply.preflight import needed_capabilities
from app.settings.registry import MANAGER_INTERNAL_KEYS, SettingDefinition, SettingsRegistry


class SettingAvailability(StrEnum):
    AVAILABLE = "available"
    RESTRICTED = "restricted"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class SettingStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    status: SettingAvailability
    reason: str
    capabilities: list[str]
    apply_class: str


_RANK = {
    SettingAvailability.AVAILABLE: 0,
    SettingAvailability.RESTRICTED: 1,
    SettingAvailability.UNKNOWN: 2,
    SettingAvailability.UNSUPPORTED: 3,
}


def setting_status(definition: SettingDefinition, detection: DetectionResult, *, simulated: bool) -> SettingStatus:
    """Worst outcome of the capabilities; a locked write path restricts every DMS setting of a real adapter."""
    needed = needed_capabilities(definition)
    names = [capability.value for capability in needed]

    def result(status: SettingAvailability, reason: str) -> SettingStatus:
        return SettingStatus(
            key=definition.key,
            status=status,
            reason=reason,
            capabilities=names,
            apply_class=definition.apply_class.value,
        )

    if definition.key in MANAGER_INTERNAL_KEYS:
        return result(SettingAvailability.AVAILABLE, "manager-owned setting, independent of the DMS version")
    worst = (SettingAvailability.AVAILABLE, "all required capabilities are verified")
    for capability in needed:
        outcome = detection.capabilities.get(capability)
        if outcome is None or outcome.state is Availability.UNKNOWN:
            candidate = (SettingAvailability.UNKNOWN, f"capability {capability.value} is unknown")
        elif outcome.state is Availability.UNAVAILABLE:
            candidate = (SettingAvailability.UNSUPPORTED, f"capability {capability.value} is not available")
        elif simulated:
            continue
        elif outcome.support is FunctionSupport.UNSUPPORTED:
            candidate = (SettingAvailability.UNSUPPORTED, f"capability {capability.value} is not supported")
        elif outcome.support is FunctionSupport.UNVERIFIED:
            candidate = (SettingAvailability.UNKNOWN, f"capability {capability.value} is not verified")
        elif outcome.support is FunctionSupport.RESTRICTED:
            candidate = (SettingAvailability.RESTRICTED, f"capability {capability.value} is restricted")
        else:
            continue
        if _RANK[candidate[0]] > _RANK[worst[0]]:
            worst = candidate
    if worst[0] is SettingAvailability.AVAILABLE and not (detection.writes_enabled or simulated):
        worst = (SettingAvailability.RESTRICTED, f"writing is blocked: {detection.reason}")
    return result(*worst)


def setting_statuses(registry: SettingsRegistry, detection: DetectionResult, *, simulated: bool) -> list[SettingStatus]:
    return [setting_status(definition, detection, simulated=simulated) for definition in _sorted(registry.definitions)]


def _sorted(definitions: Iterable[SettingDefinition]) -> list[SettingDefinition]:
    return sorted(definitions, key=lambda definition: definition.key)
