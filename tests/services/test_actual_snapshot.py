#!/usr/bin/env python3
#
# tests/services/test_actual_snapshot.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""ActualSnapshotStore: a failed reading keeps the last good data but is reported as stale."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.adapters.base import OperationCall, OperationResult
from app.adapters.contract import OperationStatus, Role
from app.schemas.domain import Domain
from app.services.actual_snapshot import ActualSnapshotStore, SnapshotAdapter
from app.services.actual_state import ActualState

START = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


class FlakyAdapter:
    simulated = True

    def __init__(self) -> None:
        self.mode = "ok"

    def run_operation(self, call: OperationCall) -> OperationResult:
        if self.mode == "raise":
            raise TimeoutError
        ok = self.mode == "ok"
        data: Any = [] if ok else None
        return OperationResult(
            operation=call.operation,
            status=OperationStatus.SUCCEEDED if ok else OperationStatus.FAILED,
            duration_ms=0,
            technical_error=None if ok else "timeout",
            data=data,
            simulated=True,
        )

    def detect_capabilities(self) -> list:
        return []


class DomainAdapter:
    simulated = True

    def __init__(self, names: list[str]) -> None:
        self.names = names

    def run_operation(self, call: OperationCall) -> OperationResult:
        data: Any = [Domain(name=name) for name in self.names] if call.operation == "list-domains" else []
        return OperationResult(
            operation=call.operation,
            status=OperationStatus.SUCCEEDED,
            duration_ms=0,
            data=data,
            simulated=True,
        )

    def detect_capabilities(self) -> list:
        return []


def _refresh(store: ActualSnapshotStore, adapter: Any, at: datetime) -> None:
    store.refresh(adapter, ActualState(at, {}, simulated=True), lambda: at)


@pytest.mark.parametrize("failure", ["fail", "raise"])
def test_a_failed_reading_is_stale_until_a_new_success(failure: str) -> None:
    adapter, store = FlakyAdapter(), ActualSnapshotStore()
    snapshot_adapter = SnapshotAdapter(adapter, store)
    call = OperationCall(operation="list-domains", parameters={}, role=Role.READ_ONLY)
    _refresh(store, adapter, START)
    assert snapshot_adapter.stale_since(call) is None
    adapter.mode = failure
    _refresh(store, adapter, START + timedelta(minutes=1))
    assert snapshot_adapter.run_operation(call).status is OperationStatus.SUCCEEDED
    assert snapshot_adapter.stale_since(call) == START
    _refresh(store, adapter, START + timedelta(minutes=2))
    assert snapshot_adapter.stale_since(call) == START
    adapter.mode = "ok"
    _refresh(store, adapter, START + timedelta(minutes=3))
    assert snapshot_adapter.stale_since(call) is None


def test_the_service_status_is_never_served_from_the_snapshot() -> None:
    adapter, store = DomainAdapter([]), ActualSnapshotStore()
    adapter.unsupported_capabilities = frozenset
    snapshot_adapter = SnapshotAdapter(adapter, store)
    call = OperationCall(operation="read-service-status", parameters={}, role=Role.READ_ONLY)
    assert ("read-service-status", "") not in _refresh_and_keys(store, adapter)
    assert snapshot_adapter.run_operation(call).status is OperationStatus.SUCCEEDED
    assert snapshot_adapter.stale_since(call) is None
    assert snapshot_adapter.unsupported_capabilities() == frozenset()


def _refresh_and_keys(store: ActualSnapshotStore, adapter: Any) -> set:
    _refresh(store, adapter, START)
    return set(store.current().results)


def test_removed_domains_are_removed_from_the_dkim_snapshot() -> None:
    adapter, store = DomainAdapter(["example.org"]), ActualSnapshotStore()
    _refresh(store, adapter, START)
    assert ("read-dkim-status", "example.org") in store.current().results

    adapter.names.clear()
    _refresh(store, adapter, START + timedelta(minutes=1))

    snapshot = store.current()
    assert ("read-dkim-status", "example.org") not in snapshot.results
    assert ("read-dkim-status", "example.org") not in snapshot.reads


def test_dkim_snapshot_tracks_only_the_current_first_hundred_domains() -> None:
    adapter = DomainAdapter([f"d{index:03d}.org" for index in range(101)])
    store = ActualSnapshotStore()
    _refresh(store, adapter, START)
    assert ("read-dkim-status", "d000.org") in store.current().results
    assert ("read-dkim-status", "d100.org") not in store.current().results

    adapter.names.pop(0)
    _refresh(store, adapter, START + timedelta(minutes=1))

    snapshot = store.current()
    assert ("read-dkim-status", "d000.org") not in snapshot.results
    assert ("read-dkim-status", "d100.org") in snapshot.results
