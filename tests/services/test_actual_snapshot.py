#!/usr/bin/env python3
#
# tests/services/test_actual_snapshot.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""ActualSnapshotStore: a failed reading keeps the last good data but is reported as stale."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.adapters.base import Availability, CapabilityObservation, OperationCall, OperationResult
from app.adapters.contract import OperationStatus, Role
from app.schemas.capabilities import Capability
from app.schemas.domain import Domain
from app.services.actual_snapshot import ActualSnapshotStore, SnapshotAdapter
from app.services.actual_state import ActualState
from app.services.metrics_sampler import available_capabilities

START = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


class FlakyAdapter:
    simulated = True

    def __init__(self) -> None:
        self.mode = "ok"
        self.capabilities_fail = False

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
        if self.capabilities_fail:
            raise TimeoutError
        return [CapabilityObservation(capability=next(iter(Capability)), state=Availability.AVAILABLE)]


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


def test_failed_capability_reading_keeps_old_values_but_reports_them_stale() -> None:
    adapter, store = FlakyAdapter(), ActualSnapshotStore()
    snapshot_adapter = SnapshotAdapter(adapter, store)
    call = OperationCall(operation="detect-capabilities", parameters={}, role=Role.READ_ONLY)
    _refresh(store, adapter, START)
    assert snapshot_adapter.stale_since(call) is None
    adapter.capabilities_fail = True
    _refresh(store, adapter, START + timedelta(minutes=1))
    assert store.current().capabilities
    assert snapshot_adapter.stale_since(call) == START
    adapter.capabilities_fail = False
    _refresh(store, adapter, START + timedelta(minutes=2))
    assert snapshot_adapter.stale_since(call) is None


def test_stale_capabilities_are_not_evidenced_until_a_reading_succeeds() -> None:
    adapter, store = FlakyAdapter(), ActualSnapshotStore()
    snapshot_adapter = SnapshotAdapter(adapter, store)
    _refresh(store, adapter, START)
    assert available_capabilities(snapshot_adapter.detect_capabilities())
    adapter.capabilities_fail = True
    _refresh(store, adapter, START + timedelta(minutes=1))
    stale = snapshot_adapter.detect_capabilities()
    assert stale
    assert {item.state for item in stale} == {Availability.UNKNOWN}
    assert not available_capabilities(stale)
    adapter.capabilities_fail = False
    _refresh(store, adapter, START + timedelta(minutes=2))
    assert available_capabilities(snapshot_adapter.detect_capabilities())


class GatedAdapter(DomainAdapter):
    def __init__(self) -> None:
        super().__init__([])
        self.entered = threading.Event()
        self.release = threading.Event()

    def run_operation(self, call: OperationCall) -> OperationResult:
        self.entered.set()
        assert self.release.wait(5)
        return super().run_operation(call)


def _slow_refresh(store: ActualSnapshotStore, adapter: GatedAdapter, at: datetime) -> threading.Thread:
    thread = threading.Thread(target=_refresh, args=(store, adapter, at))
    thread.start()
    assert adapter.entered.wait(5)
    return thread


def test_an_older_refresh_finishing_later_does_not_overwrite_a_newer_one() -> None:
    store, slow = ActualSnapshotStore(), GatedAdapter()
    thread = _slow_refresh(store, slow, START)
    _refresh(store, DomainAdapter([]), START + timedelta(minutes=1))
    slow.release.set()
    thread.join(5)
    assert store.current().read_at == START + timedelta(minutes=1)


def test_reset_invalidates_a_running_refresh() -> None:
    store, slow = ActualSnapshotStore(), GatedAdapter()
    thread = _slow_refresh(store, slow, START)
    store.reset()
    slow.release.set()
    thread.join(5)
    assert not store.ready
