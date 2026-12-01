#!/usr/bin/env python3
#
# app/services/onboarding_profile.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail server baseline of the wizard: the secure minimal DMS 17 start values, checked against the matrix.
The baseline is the starting proposal of the versioned adapter. This module relates each value to the
Settings_Registry and the Capability_Matrix and reports a value the matrix proves unsupported; it changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.adapters.v17.definitions import SERVICE_ENV, STARTING_PROPOSAL_ENV
from app.settings.registry import SettingType, UnknownSettingError, default_registry

if TYPE_CHECKING:
    from app.adapters.capability_matrix import CapabilityMatrix
    from app.settings.registry import SettingsRegistry

PROFILE_NAME = "dms-17-starting-proposal"
NOT_IN_MATRIX = "not_in_matrix"
_NOT_FEASIBLE = "not_feasible"
_SETTING_KEYS = {
    "RSPAMD_GREYLISTING": "spam.greylisting.enabled",
    "RSPAMD_LEARN": "spam.learning.auto.enabled",
}
_KEY_BY_VARIABLE = {variable: f"services.{name}.enabled" for name, variable in SERVICE_ENV.items()} | _SETTING_KEYS


@dataclass(frozen=True)
class ProfileEntry:
    variable: str
    value: str
    key: str | None
    evidence: str
    matches_registry_default: bool | None


@dataclass(frozen=True)
class ProfileAssessment:
    name: str
    entries: tuple[ProfileEntry, ...]

    @property
    def conflicts(self) -> tuple[str, ...]:
        """Baseline variables the matrix proves unsupported; undocumented evidence is no conflict."""
        return tuple(entry.variable for entry in self.entries if entry.evidence == _NOT_FEASIBLE)


def recommended_profile() -> dict[str, str]:
    """The DMS 17 baseline; a copy of the adapter's starting proposal."""
    return dict(STARTING_PROPOSAL_ENV)


def assess_profile(matrix: CapabilityMatrix, registry: SettingsRegistry | None = None) -> ProfileAssessment:
    """Relate every profile value to the registry default and to the matrix evidence."""
    settings = registry or default_registry()
    evidence: dict[str, str] = {}
    for function in matrix.functions:
        for variable in function.variables:
            proven_unsupported = _NOT_FEASIBLE in (function.evidence.value, variable.verification.value)
            if proven_unsupported or evidence.get(variable.name) != _NOT_FEASIBLE:
                evidence[variable.name] = _NOT_FEASIBLE if proven_unsupported else variable.verification.value
    entries = []
    for variable, value in STARTING_PROPOSAL_ENV.items():
        key = _KEY_BY_VARIABLE.get(variable)
        entries.append(
            ProfileEntry(variable, value, key, evidence.get(variable, NOT_IN_MATRIX), _matches(settings, key, value))
        )
    return ProfileAssessment(PROFILE_NAME, tuple(entries))


def _matches(registry: SettingsRegistry, key: str | None, value: str) -> bool | None:
    if key is None:
        return None
    try:
        definition, _ = registry.lookup(key)
    except UnknownSettingError:
        return None
    if definition.type is not SettingType.BOOLEAN or definition.default is None:
        return None
    return definition.default is (value == "1")
