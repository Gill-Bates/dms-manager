#!/usr/bin/env python3
#
# tests/services/test_mail_queue_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsViewService.queue_status: explicit states, measurement time, staleness, Unknown instead of 0."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from app.adapters.base import Availability, OperationResult
from app.adapters.capability_matrix import load_matrix
from app.adapters.contract import (
    NoParams,
    OperationStatus,
    QueueReading,
    QueueReadingState,
    QueueUnknownReason,
    Role,
    ServiceObservation,
    ServiceState,
)
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17.definitions import SERVICE_ENV
from app.schemas.capabilities import Capability
from app.services.dms_views import QUEUE_STALE_AFTER_SECONDS, DmsViewService, QueueStatus
from app.services.ports import Actor, PermissionDeniedError
from app.services.service_condition import SERVICE_STATUS_MAX_AGE
from tests.services.doubles import ADMIN, ScriptedPermissions

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
SECOND_READ = 2
THIRD_BACKLOG = 3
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
    adapter = SimulatedDmsAdapter()
    adapter.state.service_checked_at = NOW  # one fixed measurement: re-reading it is no new check
    return adapter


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


def test_a_reset_forgets_the_last_complete_measurement_but_a_cache_drop_keeps_it(
    adapter: SimulatedDmsAdapter, clock: Clock
) -> None:
    service = _service(adapter, clock)
    assert service.queue_status(ADMIN).measured_at is not None
    adapter.state.queue = None
    service.forget_queue_reading()
    assert service.queue_status(ADMIN).measured_at is not None
    service.reset_queue_reading()
    status = service.queue_status(ADMIN)
    assert status.state is QueueReadingState.UNKNOWN
    assert status.measured_at is None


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


class _BlockingQueueAdapter(SimulatedDmsAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.block = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def _list_queue(self, params: NoParams) -> QueueReading:
        if self.block:
            self.entered.set()
            self.release.wait(timeout=10)
        return super()._list_queue(params)


def test_a_slow_adapter_read_does_not_block_serving_the_stored_reading(clock: Clock) -> None:
    adapter = _BlockingQueueAdapter()
    service = _service(adapter, clock)
    stored = service.queue_status(ADMIN)
    clock.advance(30)
    adapter.block = True
    refresher = threading.Thread(target=service.queue_status, args=(ADMIN,))
    refresher.start()
    try:
        assert adapter.entered.wait(timeout=10)
        served: list[QueueStatus] = []
        reader = threading.Thread(target=lambda: served.append(service.queue_status(ADMIN)))
        reader.start()
        reader.join(timeout=5)
        assert not reader.is_alive()
        assert served[0] == stored
    finally:
        adapter.release.set()
        refresher.join(timeout=10)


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


def test_the_live_observation_names_a_queue_or_service_change_once(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    service = _service(adapter, clock)
    assert service.observe_live() == ()  # the first call only takes the baseline
    clock.advance(10)
    assert service.observe_live() == ()  # the same measurement read again is no change
    adapter.state.queue = (7, 4, 2, 1)
    assert service.observe_live() == ("queue.changed", "dashboard.changed")
    assert service.observe_live() == ()
    adapter.state.operational = dict.fromkeys(SERVICE_ENV, "active")
    assert service.observe_live() == ("dashboard.changed", "services.updated")


class _DetailAdapter(SimulatedDmsAdapter):
    detail = "first detail"

    def _read_service_status(self, params: NoParams) -> list[ServiceState]:
        return [item.model_copy(update={"detail": self.detail}) for item in super()._read_service_status(params)]


def test_a_changed_service_detail_alone_is_a_dashboard_change(clock: Clock) -> None:
    adapter = _DetailAdapter()
    adapter.state.service_checked_at = NOW
    service = _service(adapter, clock)
    assert service.observe_live() == ()
    clock.advance(10)
    assert service.observe_live() == ()
    adapter.detail = "second detail"
    assert service.observe_live() == ("dashboard.changed", "services.updated")
    assert service.observe_live() == ()


def test_the_live_observation_refreshes_the_cached_queue_reading(adapter: SimulatedDmsAdapter, clock: Clock) -> None:
    service = _service(adapter, clock)
    service.observe_live()
    adapter.state.queue = (3, 3, 0, 0)
    service.observe_live()
    assert service.queue_status(ADMIN).total == THIRD_BACKLOG


def test_a_change_back_to_an_older_value_is_announced_after_a_request_served_the_other(
    adapter: SimulatedDmsAdapter, clock: Clock
) -> None:
    service = _service(adapter, clock)
    adapter.state.queue = (7, 4, 2, 1)
    service.observe_live()
    adapter.state.queue = (0, 0, 0, 0)
    service.forget_queue_reading()
    service.queue_status(ADMIN)  # a page shows the empty queue
    adapter.state.queue = (7, 4, 2, 1)
    assert service.observe_live() == ("queue.changed", "dashboard.changed")


@pytest.mark.parametrize(
    ("state", "counts"),
    [
        (QueueReadingState.KNOWN, {"total": 5, "deferred": None, "active": None, "hold": 0}),
        (QueueReadingState.KNOWN, {"total": 5, "deferred": 5, "active": None, "hold": None}),
        (QueueReadingState.ZERO, {"total": 0, "deferred": 0, "active": 0, "hold": 5}),
    ],
)
def test_a_counted_reading_with_missing_or_contradicting_counts_is_a_protocol_unknown(
    clock: Clock, state: QueueReadingState, counts: dict[str, int | None]
) -> None:
    class Inconsistent(SimulatedDmsAdapter):
        def run_operation(self, call):  # type: ignore[no-untyped-def]
            reading = QueueReading(state=state, reason=None, measured_at=NOW, **counts)
            return OperationResult(
                operation=call.operation, status=OperationStatus.SUCCEEDED, duration_ms=1, data=reading, simulated=True
            )

    status = _service(Inconsistent(), clock).queue_status(ADMIN)
    assert status.state is QueueReadingState.UNKNOWN
    assert status.reason is QueueUnknownReason.PROTOCOL
    assert (status.total, status.deferred, status.active, status.hold) == (None, None, None, None)


class _ProbeAdapter(SimulatedDmsAdapter):
    """Reports exactly the scripted service states, as the probe of the real adapter would."""

    def __init__(self) -> None:
        super().__init__()
        self.states: list[ServiceState] | None = []
        self.pending = False

    def _read_service_status(self, _params: NoParams) -> list[ServiceState]:
        if self.states is None:
            message = "the probe is not reachable"
            raise RuntimeError(message)
        return list(self.states)

    def service_status_pending(self) -> bool:
        return self.pending


def _checked(state: str, at: datetime | None, service: str = "smtp") -> ServiceState:
    return ServiceState(service=service, state=state, observation=ServiceObservation.CHECKED, checked_at=at)


def test_services_updated_follows_the_four_triggers_and_never_a_re_read_of_the_same_measurement(clock: Clock) -> None:
    adapter = _ProbeAdapter()
    adapter.pending = True
    adapter.states = [ServiceState(service="smtp", state="unknown", observation=ServiceObservation.UNAVAILABLE)]
    service = _service(adapter, clock)
    assert service.observe_live() == ()  # baseline: the first check is still running
    adapter.pending, adapter.states = False, [_checked("active", NOW)]
    assert "services.updated" in service.observe_live()  # the first real measurement
    clock.advance(10)
    assert service.observe_live() == ()  # served again from the probe cache
    adapter.states = [_checked("active", NOW + timedelta(seconds=30))]
    clock.advance(20)
    assert service.observe_live() == ("services.updated",)  # a new real measurement, same state
    adapter.states = [_checked("inactive", NOW + timedelta(seconds=30))]
    assert service.observe_live() == ("dashboard.changed", "services.updated")  # the state changed
    adapter.states = [
        ServiceState(
            service="smtp",
            state="unknown",
            observation=ServiceObservation.UNAVAILABLE,
            checked_at=NOW + timedelta(seconds=30),
            detail="The probe failed",
        )
    ]
    assert service.observe_live() == ("dashboard.changed", "services.updated")  # observation and reason changed


def test_services_updated_is_sent_once_when_a_measurement_crosses_the_staleness_limit(clock: Clock) -> None:
    adapter = _ProbeAdapter()
    adapter.states = [_checked("active", NOW)]
    service = _service(adapter, clock)
    service.observe_live()
    clock.advance(SERVICE_STATUS_MAX_AGE.total_seconds())
    assert service.observe_live() == ()  # exactly at the limit the check still counts
    clock.advance(1)
    assert service.observe_live() == ("services.updated",)
    clock.advance(10)
    assert service.observe_live() == ()


def test_services_updated_follows_a_read_that_fails_and_recovers(clock: Clock) -> None:
    adapter = _ProbeAdapter()
    adapter.states = [_checked("active", NOW)]
    service = _service(adapter, clock)
    service.observe_live()
    adapter.states = None
    assert "services.updated" in service.observe_live()
    adapter.states = [_checked("active", NOW)]
    assert "services.updated" in service.observe_live()


def test_a_stale_active_check_reads_unknown_with_a_cause_and_a_failed_one_never_the_old_value(clock: Clock) -> None:
    adapter = _ProbeAdapter()
    adapter.states = [
        _checked("active", NOW, "smtp"),
        _checked("inactive", NOW, "submission"),
        ServiceState(service="imap", state="unknown", observation=ServiceObservation.UNAVAILABLE, detail="No answer"),
        ServiceState(service="rspamd", state="unknown", observation=ServiceObservation.NOT_OBSERVABLE),
    ]
    service = _service(adapter, clock)
    current = service.service_runtime(ADMIN)
    assert [current.row(name).badge for name in ("smtp", "submission", "imap", "rspamd")] == [
        "active",
        "inactive",
        "unknown",
        "unknown",
    ]
    assert current.row("imap").cause == "Unavailable. No answer."
    assert current.row("rspamd").cause == "Not observable."
    clock.advance(SERVICE_STATUS_MAX_AGE.total_seconds() + 1)
    outdated = service.service_runtime(ADMIN)
    for name in ("smtp", "submission"):
        assert outdated.row(name).badge == "unknown"
        assert "older than 2 minutes" in (outdated.row(name).cause or "")


def test_the_first_service_check_reads_analyzing_and_a_failed_read_reads_unknown_with_its_reason(clock: Clock) -> None:
    adapter = _ProbeAdapter()
    adapter.pending = True
    adapter.states = [ServiceState(service="smtp", state="unknown", observation=ServiceObservation.UNAVAILABLE)]
    service = _service(adapter, clock)
    assert service.service_runtime(ADMIN).row("smtp").badge == "analyzing"
    adapter.pending, adapter.states = False, None
    failed = service.service_runtime(ADMIN)
    assert failed.row("smtp").badge == "unknown" and failed.reason
    assert failed.row("smtp").cause == failed.reason
