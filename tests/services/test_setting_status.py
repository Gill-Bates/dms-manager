#!/usr/bin/env python3
#
# tests/services/test_setting_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Per-setting status computed from the settings registry and the detection result."""

from __future__ import annotations

import pytest

from app.adapters.base import Availability
from app.adapters.capability_detector import CapabilityDetector
from app.adapters.capability_matrix import FunctionSupport, load_matrix
from app.adapters.simulated import SimulatedDmsAdapter
from app.apply.preflight import needed_capabilities
from app.schemas.capabilities import Capability
from app.services.setting_status import SettingAvailability, setting_status, setting_statuses
from app.settings.registry import Restriction, default_registry

REGISTRY = default_registry()


def _detection(adapter: SimulatedDmsAdapter | None = None):
    return CapabilityDetector(adapter or SimulatedDmsAdapter(), load_matrix()).detect()


def _outcomes(detection, **changes):
    capabilities = {c: o.model_copy(update=changes) for c, o in detection.capabilities.items()}
    return detection.model_copy(update={"capabilities": capabilities})


def test_every_registry_setting_gets_a_status_with_a_reason() -> None:
    statuses = setting_statuses(REGISTRY, _detection(), simulated=False)

    assert {s.key for s in statuses} == {d.key for d in REGISTRY.definitions}
    assert all(s.reason for s in statuses)


def test_manager_owned_settings_stay_available_whatever_the_dms_state() -> None:
    definition = REGISTRY.lookup("metrics.retention.raw_days")[0]

    status = setting_status(definition, _detection(), simulated=False)

    assert status.status is SettingAvailability.AVAILABLE


def test_a_real_adapter_with_locked_writes_marks_a_dms_setting_restricted() -> None:
    definition = REGISTRY.lookup("mailbox.anna@example.org.quota")[0]
    detection = _outcomes(_detection(), state=Availability.AVAILABLE, support=FunctionSupport.SUPPORTED)
    detection = detection.model_copy(update={"writes_enabled": False, "reason": "Version not confirmed"})

    status = setting_status(definition, detection, simulated=False)

    assert status.status is SettingAvailability.RESTRICTED
    assert "Version not confirmed" in status.reason


@pytest.mark.parametrize(
    ("state", "support", "expected"),
    [
        (Availability.UNAVAILABLE, FunctionSupport.SUPPORTED, SettingAvailability.UNSUPPORTED),
        (Availability.AVAILABLE, FunctionSupport.UNSUPPORTED, SettingAvailability.UNSUPPORTED),
        (Availability.UNKNOWN, FunctionSupport.SUPPORTED, SettingAvailability.UNKNOWN),
        (Availability.AVAILABLE, FunctionSupport.UNVERIFIED, SettingAvailability.UNKNOWN),
        (Availability.AVAILABLE, FunctionSupport.SUPPORTED, SettingAvailability.AVAILABLE),
    ],
)
def test_the_capability_outcome_decides_the_status(state, support, expected) -> None:
    definition = REGISTRY.lookup("mailbox.anna@example.org.quota")[0]
    detection = _outcomes(_detection(), state=state, support=support).model_copy(update={"writes_enabled": True})

    status = setting_status(definition, detection, simulated=False)

    assert status.status is expected
    assert Capability.QUOTA_TARGET.value in status.reason or expected is SettingAvailability.AVAILABLE


def test_the_simulated_adapter_reports_available() -> None:
    definition = REGISTRY.lookup("mailbox.anna@example.org.quota")[0]

    assert setting_status(definition, _detection(), simulated=True).status is SettingAvailability.AVAILABLE


_READ_ONLY = frozenset(
    {
        Capability.DKIM_STATUS,
        Capability.SPAM_STATISTICS,
        Capability.QUOTA_USAGE,
        Capability.LOG_ACCESS,
        Capability.SERVICE_STATUS,
        Capability.CONFIG_STATE_READ,
        Capability.DEPLOYMENT_STATE_READ,
    }
)


def test_no_setting_needs_a_read_only_capability_to_be_written() -> None:
    offenders = {
        d.key: sorted(set(d.capabilities) & _READ_ONLY)
        for d in REGISTRY.definitions
        if set(d.capabilities) & _READ_ONLY
    }

    assert offenders == {}


def test_the_dkim_engine_is_unsupported_and_needs_no_write_capability() -> None:
    definition = REGISTRY.lookup("dkim.signing.engine")[0]

    assert needed_capabilities(definition) == [Capability.SERVICE_PROFILE]
    assert definition.restriction is Restriction.UNSUPPORTED
