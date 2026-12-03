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

from app.adapters.contract import OperationStatus
from app.schemas.domain import AliasKind, ObservationState
from app.services.actual_state import (
    SOURCE_INVENTORY,
    SOURCE_RUNNING,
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
