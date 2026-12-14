#!/usr/bin/env python3
#
# tests/services/test_actual_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""ActualStateReader.read_all: inventory merge priority and the quota mapping."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.adapters.contract import OperationStatus, StartSettingReading
from app.schemas.domain import AliasKind, ObservationState, ValueSource
from app.services.actual_state import (
    SOURCE_INVENTORY,
    SOURCE_NONE,
    SOURCE_RUNNING,
    SOURCE_WRITTEN,
    ActualState,
    ActualStateReader,
    Observed,
    alias_key,
    mailbox_key,
)
from app.settings.registry import default_registry

NOW = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
BOX = "a@example.test"


class _Adapter:
    simulated = True

    def __init__(self, limits: dict[str, int | None]) -> None:
        self._limits = limits

    def run_operation(self, call: object) -> SimpleNamespace:
        if call.operation == "list-mailboxes":
            boxes = [SimpleNamespace(address=a, quota=SimpleNamespace(limit_bytes=v)) for a, v in self._limits.items()]
            return SimpleNamespace(status=OperationStatus.SUCCEEDED, data=boxes)
        return SimpleNamespace(status=OperationStatus.SUCCEEDED, data=[])


class _Reader(ActualStateReader):
    def __init__(self, adapter: _Adapter, tracked: dict[str, Observed]) -> None:
        super().__init__(adapter, default_registry(), clock=lambda: NOW)
        self._tracked_values = tracked

    def read(self, _keys: object) -> ActualState:
        return ActualState(NOW, dict(self._tracked_values), simulated=True)


def _reader(limits: dict[str, int | None], tracked: dict[str, Observed] | None = None) -> ActualStateReader:
    return _Reader(_Adapter(limits), tracked or {})


@pytest.mark.parametrize(("limit", "expected"), [(None, 0), (0, 0), (1024, 1024)])
def test_the_inventory_quota_maps_no_limit_to_zero_and_keeps_a_limit(limit: int | None, expected: int) -> None:
    values = _reader({BOX: limit}).read_all([]).values
    assert values[mailbox_key(BOX, "quota")] == Observed(ObservationState.KNOWN, expected, SOURCE_INVENTORY)


@pytest.mark.parametrize(
    ("prior", "replaced"),
    [
        (Observed(ObservationState.UNKNOWN), True),
        (Observed(ObservationState.NOT_OBSERVABLE), False),
        (Observed(ObservationState.KNOWN, 7, SOURCE_RUNNING), False),
    ],
)
def test_an_inventory_reading_fills_an_unknown_but_never_replaces_another_observation(
    prior: Observed, replaced: bool
) -> None:
    key = mailbox_key(BOX, "quota")
    value = _reader({BOX: 1024}, {key: prior}).read_all([key]).values[key]
    assert value == (Observed(ObservationState.KNOWN, 1024, SOURCE_INVENTORY) if replaced else prior)


def test_persisted_keys_keep_their_spelling() -> None:
    assert mailbox_key(BOX, "exists") == f"mailbox.{BOX}.exists"
    assert alias_key(AliasKind.REGEX, "^x$") == "regex-alias.^x$.targets"
    assert alias_key(AliasKind.ADDRESS, "x@example.test") == "alias.x@example.test.targets"


def test_inventory_exception_stays_incomplete_without_fabricating_an_empty_inventory() -> None:
    class RaisingAdapter(_Adapter):
        def run_operation(self, call: object) -> SimpleNamespace:
            if call.operation == "list-mailboxes":
                raise RuntimeError
            return super().run_operation(call)

    state = ActualStateReader(RaisingAdapter({BOX: 1024}), default_registry(), clock=lambda: NOW).read_all([])

    assert state.complete is False
    assert mailbox_key(BOX, "quota") not in state.values
    assert state.unknown_keys() == []


GREYLISTING = "spam.greylisting.enabled"


def test_running_read_exception_stays_unknown_and_incomplete() -> None:
    class RaisingAdapter(_Adapter):
        def run_operation(self, _call: object) -> SimpleNamespace:
            raise RuntimeError

    state = ActualStateReader(RaisingAdapter({}), default_registry(), clock=lambda: NOW).read_running([GREYLISTING])

    assert state.complete is False
    assert state.values[GREYLISTING] == Observed(ObservationState.UNKNOWN, source=SOURCE_NONE)
    assert state.unknown_keys() == [GREYLISTING]


class _StartAdapter:
    simulated = True

    def __init__(self, readings: list[StartSettingReading] | None, status: OperationStatus) -> None:
        self._result = SimpleNamespace(status=status, data=readings)
        self.calls: list[object] = []

    def run_operation(self, call: object) -> SimpleNamespace:
        self.calls.append(call)
        return self._result


def _written(
    readings: list[StartSettingReading] | None, status: OperationStatus = OperationStatus.SUCCEEDED
) -> ActualState:
    reader = ActualStateReader(_StartAdapter(readings, status), default_registry(), clock=lambda: NOW)
    return reader.read([GREYLISTING])


def test_a_missing_start_value_file_is_a_known_absence_not_a_value_and_not_unknown() -> None:
    missing = StartSettingReading(key=GREYLISTING, state="known", value_source=ValueSource.NEVER_SET)

    state = _written([missing])

    observed = state.values[GREYLISTING]
    assert (observed.state, observed.value, observed.source, observed.present) == (
        ObservationState.KNOWN,
        None,
        SOURCE_WRITTEN,
        False,
    )
    assert state.known() == {}
    assert state.absent_keys() == [GREYLISTING]
    assert state.unknown_keys() == []
    assert state.complete


def test_a_stored_start_value_is_present_and_the_digest_tells_absence_from_it() -> None:
    stored = StartSettingReading(key=GREYLISTING, state="known", value=True, value_source=ValueSource.USER_OVERRIDE)
    missing = StartSettingReading(key=GREYLISTING, state="known", value_source=ValueSource.NEVER_SET)

    state = _written([stored])

    assert state.values[GREYLISTING] == Observed(ObservationState.KNOWN, True, SOURCE_WRITTEN)
    assert state.known() == {GREYLISTING: True}
    assert state.digest() != _written([missing]).digest()


def test_an_invalid_start_value_file_stays_unknown() -> None:
    invalid = StartSettingReading(key=GREYLISTING, state="unknown", error="invalid_value_file")

    state = _written([invalid])

    assert state.values[GREYLISTING] == Observed(ObservationState.UNKNOWN, source=SOURCE_WRITTEN)
    assert state.unknown_keys() == [GREYLISTING]


@pytest.mark.parametrize(
    ("status", "state", "complete"),
    [
        (OperationStatus.UNSUPPORTED, ObservationState.NOT_OBSERVABLE, True),
        (OperationStatus.FAILED, ObservationState.UNKNOWN, False),
    ],
)
def test_an_unreadable_written_channel_never_becomes_an_absence(
    status: OperationStatus, state: ObservationState, complete: bool
) -> None:
    result = _written(None, status)

    assert result.values[GREYLISTING] == Observed(state, source=SOURCE_NONE)
    assert result.complete is complete
