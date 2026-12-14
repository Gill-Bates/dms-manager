#!/usr/bin/env python3
#
# app/services/service_profile.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The service switches of the mail server as the Services page shows them (Requirement 11).

Reads only: the registry says whether a switch can be changed, the adapter's start-file reading says what is
written, and the staged changes say what is waiting. Staging itself goes through the StagingService.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.adapters.contract import StartSettingReading
from app.schemas.domain import Adoption, ValueSource
from app.services.ports import Actor, PermissionChecker
from app.services.staging import OPEN_STATUSES, PERMISSION_VIEW, ChangeItemKind, StagingService
from app.services.start_adoption import (
    StartAdoptionService,
    StateKind,
    StateValue,
)
from app.settings.registry import (
    FIXED_BY_PROFILE_REASON,
    SERVICE_DEFINITIONS,
    Restriction,
    SettingDefinition,
    SettingsRegistry,
    service_name,
)


class ServiceAccess(StrEnum):
    CHANGEABLE = "changeable"
    FIXED = "fixed"
    UNSUPPORTED = "unsupported"


class ServiceEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    name: str
    description: str
    default: bool
    access: ServiceAccess
    reason: str | None
    written: StateValue
    value_source: ValueSource | None
    adoption: Adoption | None
    staged: bool | None
    conflicting: bool
    approved: bool | None
    control_value: bool | None


class ServiceProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: list[ServiceEntry]


@dataclass(frozen=True)
class ServiceProfileDependencies:
    registry: SettingsRegistry
    staging: StagingService
    adoption: StartAdoptionService
    permissions: PermissionChecker


# SRS is no services.* key, but its enable switch lives on the Services page like the service switches.
SRS_KEY = "forwarding.srs.enabled"
SRS_NAME = "srs"


def _switch_keys() -> list[str]:
    return [*(item.key for item in SERVICE_DEFINITIONS), SRS_KEY]


def _switch_name(key: str) -> str:
    return SRS_NAME if key == SRS_KEY else str(service_name(key))


def service_names() -> dict[str, str]:
    """Logical key of every service switch by the service name the status probe uses."""
    return {str(service_name(item.key)): item.key for item in SERVICE_DEFINITIONS}


def _access(definition: SettingDefinition) -> ServiceAccess:
    if definition.restriction is None:
        return ServiceAccess.CHANGEABLE
    return ServiceAccess.FIXED if definition.restriction is Restriction.PROFILE_FIXED else ServiceAccess.UNSUPPORTED


def _page_reason(definition: SettingDefinition) -> str | None:
    """The reason the Services page shows; the generic profile reason repeats the value source and is left out."""
    return None if definition.restriction_reason == FIXED_BY_PROFILE_REASON else definition.restriction_reason


class ServiceProfileService:
    """The read case behind the Services page; it changes nothing."""

    def __init__(self, dependencies: ServiceProfileDependencies) -> None:
        self._deps = dependencies

    def access(self, key: str) -> tuple[str, ServiceAccess, str | None] | None:
        """Name, access class and reason of a service switch from the registry alone; None for any other key."""
        if key not in _switch_keys():
            return None
        definition = self._deps.registry.lookup(key)[0]
        return _switch_name(key), _access(definition), definition.restriction_reason

    def profile(self, actor: Actor) -> ServiceProfile:
        self._deps.permissions.require(actor, PERMISSION_VIEW)
        definitions = [self._deps.registry.lookup(key)[0] for key in _switch_keys()]
        keys = [d.key for d in definitions]
        stored = self._deps.adoption.read_stored(keys)
        adoption = self._deps.adoption.summary(actor).settings
        staged = self._staged(actor)
        approved_values = self._deps.staging.approved_values(actor, keys)
        conflicting = self._deps.staging.keys_with_overlapping_changes(actor)
        entries = []
        for definition in definitions:
            key = definition.key
            written = self._written(stored, key)
            source = None
            if stored is not None and key in stored and stored[key].state == "known":
                source = stored[key].value_source
            approved = approved_values.get(key)
            entries.append(
                ServiceEntry(
                    key=key,
                    name=_switch_name(key),
                    description=definition.description,
                    default=bool(definition.default),
                    access=_access(definition),
                    reason=_page_reason(definition),
                    written=written,
                    value_source=source,
                    adoption=self._adoption(adoption.get(key)),
                    staged=staged.get(key),
                    conflicting=key in conflicting,
                    approved=approved if isinstance(approved, bool) else None,
                    control_value=self._control_value(definition, written, staged.get(key), approved),
                )
            )
        return ServiceProfile(entries=entries)

    @staticmethod
    def _adoption(view: object) -> Adoption | None:
        return getattr(view, "state", None)

    def _staged(self, actor: Actor) -> dict[str, bool]:
        """The staged switch values; of several open changes the actor's own wins, else the oldest change set."""
        found: dict[str, bool] = {}
        sets = self._deps.staging.list_change_sets(actor, OPEN_STATUSES)
        for change_set in sorted(sets, key=lambda c: (c.creator == actor.name, -c.id)):
            for item in change_set.items:
                if item.kind is not ChangeItemKind.RESET and isinstance(item.new_value, bool):
                    found[item.logical_key] = item.new_value
        return found

    @staticmethod
    def _written(stored: dict[str, StartSettingReading] | None, key: str) -> StateValue:
        reading = None if stored is None else stored.get(key)
        if reading is None or reading.state != "known":
            return StateValue(state=StateKind.UNKNOWN)
        if reading.value_source is ValueSource.NEVER_SET:
            return StateValue(state=StateKind.NOT_SET)
        return StateValue(state=StateKind.KNOWN, value=reading.value)

    @staticmethod
    def _control_value(
        definition: SettingDefinition, written: StateValue, staged: bool | None, approved: object
    ) -> bool | None:
        """The position the switch starts in: staged, else written, else approved, else the DMS default if unset."""
        if staged is not None:
            return staged
        if written.state is StateKind.KNOWN and isinstance(written.value, bool):
            return written.value
        if isinstance(approved, bool):
            return approved
        return bool(definition.default) if written.state is StateKind.NOT_SET else None
