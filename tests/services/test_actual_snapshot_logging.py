#!/usr/bin/env python3
#
# tests/services/test_actual_snapshot_logging.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Snapshot store logging: what was replaced, which reads failed and no values in the log."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from app.adapters.base import OperationCall, OperationResult
from app.adapters.contract import OperationStatus, Role
from app.services import actual_snapshot
from app.services.actual_snapshot import ActualSnapshotStore
from app.services.actual_state import ActualState

LEAK_MARKER = "fake-password-hash-$6$abc"


@pytest.fixture(autouse=True)
def _fresh_log_state() -> None:
    actual_snapshot.flaky_log.clear()


class _Adapter:
    simulated = False

    def __init__(self) -> None:
        self.fail = True

    def run_operation(self, call: OperationCall) -> OperationResult:
        if self.fail:
            message = "broken"
            raise OSError(message)
        return OperationResult(
            operation=call.operation, status=OperationStatus.SUCCEEDED, duration_ms=1, data=[], simulated=False
        )

    def detect_capabilities(self) -> list:
        return []


def _refresh(store: ActualSnapshotStore, adapter: _Adapter) -> None:
    state = ActualState(datetime.now(UTC), {}, simulated=False, complete=True)
    store.refresh(adapter, state)  # type: ignore[arg-type]


def test_failing_reads_log_debug_then_one_warning_then_recovery_and_never_the_error_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, adapter = ActualSnapshotStore(), _Adapter()
    with caplog.at_level(logging.DEBUG, logger="app.services.actual_snapshot"):
        _refresh(store, adapter)
        assert not [r for r in caplog.records if r.levelname == "WARNING"]
        _refresh(store, adapter)
        _refresh(store, adapter)
        adapter.fail = False
        _refresh(store, adapter)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("background reading of list-domains failed repeated=3" in m for m in warnings)
    assert "snapshot replaced" in caplog.text
    assert "failed_reads=list-aliases,list-domains,list-mailboxes" in caplog.text
    assert any(r.levelname == "INFO" and "recovered after 3 failures" in r.getMessage() for r in caplog.records)
    assert LEAK_MARKER not in caplog.text


def test_serving_from_one_snapshot_logs_once_and_again_after_a_new_snapshot(caplog: pytest.LogCaptureFixture) -> None:
    store, adapter = ActualSnapshotStore(), _Adapter()
    adapter.fail = False
    served = actual_snapshot.SnapshotAdapter(adapter, store)
    call = OperationCall(operation="list-domains", parameters={}, role=Role.READ_ONLY)
    _refresh(store, adapter)
    with caplog.at_level(logging.DEBUG, logger="app.services.actual_snapshot"):
        for _ in range(3):
            served.run_operation(call)
        assert caplog.text.count("snapshot served") == 1
        _refresh(store, adapter)
        served.run_operation(call)
        assert caplog.text.count("snapshot served") == 1 + 1
