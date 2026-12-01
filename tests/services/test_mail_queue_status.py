#!/usr/bin/env python3
#
# tests/services/test_mail_queue_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsViewService.queue_status: explicit states, measurement time, staleness, Unknown instead of 0."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.adapters.base import Availability, OperationResult
from app.adapters.capability_matrix import load_matrix
from app.adapters.contract import OperationStatus, QueueReading, QueueReadingState, QueueUnknownReason, Role
from app.adapters.simulated import SimulatedDmsAdapter
from app.schemas.capabilities import Capability
from app.services.dms_views import QUEUE_STALE_AFTER_SECONDS, DmsViewService
from app.services.ports import Actor, PermissionDeniedError
from tests.services.doubles import ADMIN, ScriptedPermissions

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
SECOND_READ = 2
STRANGER = Actor("stranger", "10.0.0.2")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _service(adapter: SimulatedDmsAdapter, clock: Clock) -> DmsViewService:
    return DmsViewService(adapter, load_matrix(), ScriptedPermissions(), lambda _actor: Role.ADMINISTRATOR, clock)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def adapter() -> SimulatedDmsAdapter:
    return SimulatedDmsAdapter()


def test_an_empty_queue_is_zero_with_counts_and_a_measurement_time(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    status = _service(adapter, clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.ZERO
    assert (status.total, status.deferred, status.active, status.hold) == (0, 0, 0, 0)
    assert status.measured_at is not None
    assert status.stale is False
    assert status.scope == "combined"


def test_a_backlog_is_known_with_the_counts(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    adapter.state.queue = (7, 4, 2, 1)
    status = _service(adapter, clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.KNOWN
    assert (status.total, status.deferred, status.active, status.hold) == (7, 4, 2, 1)


def test_an_unreadable_source_is_unknown_with_no_counts_never_zero(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    adapter.state.queue = None
    status = _service(adapter, clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.UNKNOWN
    assert status.reason is not None
    assert (status.total, status.deferred, status.active, status.hold) == (None, None, None, None)
    assert status.stale is False


def test_an_unknown_read_keeps_the_time_of_the_last_complete_measurement(
    adapter: SimulatedDmsAdapter, clock: Clock
) -> None:
    service = _service(adapter, clock)
    first = service.queue_status(ADMIN)
    assert first.measured_at is not None
    adapter.state.queue = None
    clock.advance(30)
    status = service.queue_status(ADMIN)
    assert status.state is QueueReadingState.UNKNOWN
    assert status.measured_at == first.measured_at
    assert status.age_seconds is not None
    assert status.total is None


def test_a_failing_operation_is_unknown_not_an_error_and_not_zero(clock: Clock) -> None:
    class Failing(SimulatedDmsAdapter):
        def run_operation(self, call):  # type: ignore[no-untyped-def]
            return OperationResult(
                operation=call.operation,
                status=OperationStatus.TIMED_OUT,
                duration_ms=1,
                technical_error="timeout",
                simulated=True,
            )

    status = _service(Failing(), clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.UNKNOWN
    assert status.reason is QueueUnknownReason.TIMEOUT
    assert status.total is None


def test_a_measurement_older_than_the_limit_is_stale_not_current(clock: Clock) -> None:
    old = NOW - timedelta(seconds=QUEUE_STALE_AFTER_SECONDS + 5)

    class Cached(SimulatedDmsAdapter):
        def run_operation(self, call):  # type: ignore[no-untyped-def]
            reading = QueueReading(
                state=QueueReadingState.KNOWN, reason=None, measured_at=old, total=3, deferred=3, active=0, hold=0
            )
            return OperationResult(
                operation=call.operation, status=OperationStatus.SUCCEEDED, duration_ms=1, data=reading, simulated=True
            )

    status = _service(Cached(), clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.KNOWN
    assert status.stale is True
    assert status.age_seconds == QUEUE_STALE_AFTER_SECONDS + 5
    assert status.measured_at == old


def test_an_unsupported_read_is_its_own_state_without_counts(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
    status = _service(adapter, clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.UNSUPPORTED
    assert status.reason is None
    assert (status.total, status.deferred, status.active, status.hold) == (None, None, None, None)
    assert status.capability.capability == "mail_queue_read"


def test_the_adapter_is_asked_at_most_every_few_seconds(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    service = _service(adapter, clock)
    service.queue_status(ADMIN)
    service.queue_status(ADMIN)
    assert adapter.executed.count("list-queue") == 1
    clock.advance(30)
    service.queue_status(ADMIN)
    assert adapter.executed.count("list-queue") == SECOND_READ


def test_reading_needs_the_view_permission(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    with pytest.raises(PermissionDeniedError):
        _service(adapter, clock).queue_status(STRANGER)


def test_the_status_carries_no_entry_data(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    adapter.state.queue = (1, 1, 0, 0)
    fields = set(vars(_service(adapter, clock).queue_status(ADMIN)))
    assert fields == {
        "state",
        "reason",
        "stale",
        "measured_at",
        "age_seconds",
        "refresh_interval_seconds",
        "stale_after_seconds",
        "total",
        "deferred",
        "active",
        "hold",
        "capability",
        "simulated",
        "scope",
    }
