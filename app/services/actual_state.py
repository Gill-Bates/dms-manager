#!/usr/bin/env python3
#
# app/services/actual_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Observation of the Actual_State, shared by the Apply_Engine and the drift detection (Requirement 41.8, 44.12).

The Actual_State is read from DMS through the adapter every time and carries the time of the reading.
A value that cannot be observed stays Unknown or Not_Observable; no default is assumed. Settings that
only exist in the deployment (services, spam options) are read from the running configuration, the
only observation channel they have, and the observation names that source.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import OperationStatus, Role
from app.db.sqlite.repositories import Record, utc_now
from app.schemas.domain import AliasKind, ObservationState
from app.services.staging import ChangeItemKind
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_EXISTS,
    KEY_REGEX_ALIAS_TARGETS,
    ApplyClass,
    SettingsRegistry,
    UnknownSettingError,
)

logger = logging.getLogger(__name__)

SOURCE_STATE = "read_state"
SOURCE_RUNNING = "running_configuration"
SOURCE_INVENTORY = "inventory"
SOURCE_NONE = "not_observed"


def mailbox_key(address: str, attribute: str) -> str:
    return f"mailbox.{address}.{attribute}"


def alias_key(kind: AliasKind, source: str) -> str:
    return f"regex-alias.{source}.targets" if kind is AliasKind.REGEX else f"alias.{source}.targets"


@dataclass(frozen=True)
class Observed:
    """One observed setting; ``value`` is set exactly when the state is known."""

    state: ObservationState
    value: Any = None
    source: str = SOURCE_STATE

    @property
    def known(self) -> bool:
        return self.state is ObservationState.KNOWN


@dataclass(frozen=True)
class ActualState:
    """The Actual_State at a point in time; ``complete`` is False when a reading failed."""

    read_at: datetime
    values: Mapping[str, Observed]
    simulated: bool
    complete: bool = True

    def known(self) -> dict[str, Any]:
        return {key: observed.value for key, observed in sorted(self.values.items()) if observed.known}

    def unknown_keys(self) -> list[str]:
        return sorted(key for key, observed in self.values.items() if not observed.known)

    def digest(self) -> str:
        """Fingerprint of what was observed; the time of the reading is not part of it."""
        material = {"known": self.known(), "unknown": self.unknown_keys(), "complete": self.complete}
        return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def snapshot_values(snapshot: Record | None) -> dict[str, Any]:
    """The Desired_State values of a snapshot; empty without a snapshot."""
    return {} if snapshot is None else dict(snapshot["payload"].get("values", {}))


def snapshot_unknown(snapshot: Record | None) -> frozenset[str]:
    """Keys the baseline marked as unknown (Requirement 41.14)."""
    return frozenset() if snapshot is None else frozenset(snapshot["payload"].get("unknown", []))


class ActualStateReader:
    """Reads the Actual_State of settings and of all mail objects through the adapter."""

    def __init__(
        self, adapter: DmsAdapter, registry: SettingsRegistry, clock: Callable[[], datetime] = utc_now
    ) -> None:
        self._adapter = adapter
        self._registry = registry
        self._clock = clock

    def read(self, keys: Iterable[str]) -> ActualState:
        """The state of the named Logical_Keys; unreadable ones stay Unknown."""
        wanted = sorted(set(keys))
        values: dict[str, Observed] = {}
        readable: list[str] = []
        deployment: list[str] = []
        for key in wanted:
            kind = self._channel(key)
            if kind is None:
                values[key] = Observed(ObservationState.UNKNOWN, source=SOURCE_NONE)
            elif kind == SOURCE_STATE:
                readable.append(key)
            elif kind == SOURCE_RUNNING:
                deployment.append(key)
            else:
                values[key] = Observed(ObservationState.NOT_OBSERVABLE, source=SOURCE_NONE)
        complete = self._read_state(readable, values)
        complete = self._read_running(deployment, values) and complete
        return ActualState(self._clock(), values, self._adapter.simulated, complete)

    def read_running(self, keys: Iterable[str]) -> ActualState:
        """The Running_Configuration of the named keys (Requirement 45.4); other keys stay Unknown."""
        values = {key: Observed(ObservationState.UNKNOWN, source=SOURCE_NONE) for key in sorted(set(keys))}
        complete = self._read_running(list(values), values)
        return ActualState(self._clock(), values, self._adapter.simulated, complete)

    def read_all(self, tracked: Iterable[str]) -> ActualState:
        """The tracked keys plus every mailbox and alias that exists in DMS, also unmanaged ones."""
        base = self.read(tracked)
        values = dict(base.values)
        discovered, complete = self._discover()
        for key, value in discovered.items():
            # A successful inventory reading may fill an Unknown; it never replaces another observation.
            current = values.get(key)
            if current is None or current.state is ObservationState.UNKNOWN:
                values[key] = Observed(ObservationState.KNOWN, value, SOURCE_INVENTORY)
        return ActualState(base.read_at, values, base.simulated, base.complete and complete)

    def _channel(self, key: str) -> str | None:
        try:
            definition, _ = self._registry.lookup(key)
        except UnknownSettingError:
            return None
        if definition.sensitive:
            return SOURCE_NONE
        if definition.readable_actual:
            return SOURCE_STATE
        return SOURCE_RUNNING if definition.apply_class is ApplyClass.CONTAINER_RECREATE else None

    def _read_state(self, keys: list[str], values: dict[str, Observed]) -> bool:
        if not keys:
            return True
        try:
            answers = self._adapter.read_state(keys)
        except Exception:
            logger.warning("reading the actual state failed", exc_info=True)
            values.update({key: Observed(ObservationState.UNKNOWN, source=SOURCE_NONE) for key in keys})
            return False
        for key in keys:
            answer = answers.get(key)
            if answer is None or answer.state is not ObservationState.KNOWN:
                state = ObservationState.UNKNOWN if answer is None else answer.state
                values[key] = Observed(state, source=SOURCE_STATE)
            else:
                values[key] = Observed(ObservationState.KNOWN, answer.value, SOURCE_STATE)
        return True

    def _read_running(self, keys: list[str], values: dict[str, Observed]) -> bool:
        if not keys:
            return True
        result = self._adapter.run_operation(OperationCall(operation="read-deployment-state", role=Role.READ_ONLY))
        if result.status is OperationStatus.UNSUPPORTED:
            # No proven observation path: the values stay Not_Observable, which is no failed reading.
            values.update({key: Observed(ObservationState.NOT_OBSERVABLE, source=SOURCE_NONE) for key in keys})
            return True
        if result.status is not OperationStatus.SUCCEEDED:
            values.update({key: Observed(ObservationState.UNKNOWN, source=SOURCE_NONE) for key in keys})
            return False
        running = {answer.key: answer for answer in result.data}
        for key in keys:
            answer = running.get(key)
            if answer is not None and answer.state is ObservationState.KNOWN:
                values[key] = Observed(ObservationState.KNOWN, answer.value, SOURCE_RUNNING)
            else:
                state = ObservationState.UNKNOWN if answer is None else answer.state
                values[key] = Observed(state, source=SOURCE_RUNNING)
        return True

    def _discover(self) -> tuple[dict[str, Any], bool]:
        mailboxes = self._list("list-mailboxes")
        aliases = self._list("list-aliases")
        if mailboxes is None or aliases is None:
            return {}, False
        found: dict[str, Any] = {}
        for box in mailboxes:
            found[mailbox_key(box.address, "exists")] = True
            # A mailbox without a limit has quota 0 by contract (Quota.limit_bytes None means no limit).
            found[mailbox_key(box.address, "quota")] = box.quota.limit_bytes or 0
        for alias in aliases:
            found[alias_key(alias.kind, alias.source)] = list(alias.targets)
        return found, True

    def _list(self, name: str) -> list[Any] | None:
        result = self._adapter.run_operation(OperationCall(operation=name, role=Role.READ_ONLY))
        return list(result.data) if result.status is OperationStatus.SUCCEEDED else None


def payload_from_actual(actual: ActualState, registry: SettingsRegistry) -> dict[str, Any]:
    """The Desired_State payload of a baseline taken from the Actual_State; unknown values stay marked."""
    values: dict[str, Any] = {}
    for key, value in actual.known().items():
        try:
            definition, _ = registry.lookup(key)
        except UnknownSettingError:
            continue
        if not definition.sensitive:
            values[key] = value
    return {"values": dict(sorted(values.items())), "unknown": actual.unknown_keys()}


def overlay_applied(
    previous: Mapping[str, Any], applied: Iterable[Record], registry: SettingsRegistry
) -> dict[str, Any]:
    """The values after an applied Change_Set; a removed object leaves the values (no tombstones)."""
    values = dict(previous)
    for item in sorted(applied, key=lambda record: record["logical_key"]):
        key, new = item["logical_key"], item["new_value"]
        definition, placeholders = registry.lookup(key)
        if definition.sensitive:
            continue
        if item["kind"] == ChangeItemKind.RESET or (definition.key == KEY_DOMAIN_EXISTS and new is False):
            values.pop(key, None)
        elif definition.key == KEY_MAILBOX_EXISTS and new is False:
            values.pop(key, None)
            values.pop(mailbox_key(placeholders["address"], "quota"), None)
        elif definition.key in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS} and not new:
            values.pop(key, None)
        else:
            values[key] = new
    return dict(sorted(values.items()))
