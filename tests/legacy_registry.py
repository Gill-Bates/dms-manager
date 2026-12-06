#!/usr/bin/env python3
#
# tests/legacy_registry.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The unsupported service switches as Container_Recreate settings, for the Deployment_Export path (decision E4)."""

from __future__ import annotations

from app.schemas.capabilities import Capability
from app.settings.registry import DEFINITIONS, ApplyClass, SettingDefinition, SettingsRegistry


def legacy_definitions() -> tuple[SettingDefinition, ...]:
    """The registry definitions with every restricted setting as a Container_Recreate setting again."""
    return tuple(
        definition.model_copy(
            update={
                "apply_class": ApplyClass.CONTAINER_RECREATE,
                "capabilities": [Capability.SERVICE_PROFILE],
                "restriction": None,
                "restriction_reason": None,
            }
        )
        if definition.apply_class is ApplyClass.UNSUPPORTED
        else definition
        for definition in DEFINITIONS
    )


def legacy_registry() -> SettingsRegistry:
    return SettingsRegistry(legacy_definitions())
