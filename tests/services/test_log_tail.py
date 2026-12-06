#!/usr/bin/env python3
#
# tests/services/test_log_tail.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""LogTailService: one shared tail with a cursor, masking before the buffer, filters, bounds and source states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from app.adapters.base import ExecutionNotPermittedError, OperationCall, OperationResult
from app.adapters.contract import OperationStatus, Role
from app.adapters.simulated import SimulatedDmsAdapter
from app.services.dms_views import CapabilityStatus, mask_secrets
from app.services.log_events import LogFilter
from app.services.log_tail import BUFFER_ENTRIES, FETCH_LIMIT, READ_LINES, LogTailService, TailState
from app.services.ports import Actor
from tests.api.support import ApiWorld, build_world

NOW = datetime(2026, 12, 2, 18, 30, tzinfo=UTC)
EVERYTHING = LogFilter()
STAMP = "2026-12-02T18:29:00.000000+00:00 host dovecot: imap-login:"


@dataclass
class Rig:
    world: ApiWorld
    service: LogTailService
    admin: Actor

    def append(self, *lines: str, category: str = "imap") -> None:
        for line in lines:
            self.world.adapter.append_log(category, line)


class Flaky(SimulatedDmsAdapter):
    """A simulated adapter whose read-log-tail answers with ``status`` once that is not succeeded."""

    status = OperationStatus.SUCCEEDED

    def run_operation(self, call: OperationCall) -> OperationResult:
        if self.status is OperationStatus.SUCCEEDED:
            return super().run_operation(call)
        return OperationResult(
            operation=call.operation,
            status=self.status,
            duration_ms=0,
            message="down",
            technical_error=None if self.status is OperationStatus.UNSUPPORTED else "interface_unreachable",
            simulated=True,
        )


@pytest.fixture
def rig() -> Rig:
    world = build_world(users={"viewer": Role.READ_ONLY})
    service = LogTailService(world.adapter, world.services.views, lambda: NOW)
    service.observe()
    return Rig(world, service, Actor("root"))


def test_a_burst_gives_one_hint_and_a_quiet_tick_gives_none(rig: Rig) -> None:
    assert rig.service.observe() == ()
    rig.append(*(f"{STAMP} Login: user=<u{number}@example.org>, method=PLAIN" for number in range(20)))
    assert rig.service.observe() == ("logs.changed",)
    assert rig.service.observe() == ()


def test_history_is_not_replayed_and_new_lines_arrive_exactly_once(rig: Rig) -> None:
    cursor = rig.service.cursor(rig.admin, "imap")
    rig.append("one", "two", "three")
    rig.service.observe()
    first = rig.service.since(rig.admin, "imap", cursor, EVERYTHING)
    assert [event.raw for event in first.entries] == ["one", "two", "three"]
    rig.append("four", "five")
    rig.service.observe()
    second = rig.service.since(rig.admin, "imap", first.cursor, EVERYTHING)
    assert [event.raw for event in second.entries] == ["four", "five"]
    assert rig.service.since(rig.admin, "imap", second.cursor, EVERYTHING).entries == ()


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("imap AUTH PLAIN dGVzdAB0ZXN0AHRvcHNlY3JldA== end", "dGVzdAB0ZXN0AHRvcHNlY3JldA=="),
        ("login password=hunter2 ok", "hunter2"),
        ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
        ('{"api_key": "k-123456"}', "k-123456"),
        ("hash $6$salt$verysecrethashvalue", "verysecrethashvalue"),
    ],
)
def test_secrets_are_masked_before_a_line_reaches_the_buffer(rig: Rig, line: str, secret: str) -> None:
    cursor = rig.service.cursor(rig.admin, "imap")
    rig.append(line)
    rig.service.observe()
    event = rig.service.since(rig.admin, "imap", cursor, EVERYTHING).entries[0]
    assert secret not in event.raw and secret not in event.title and secret not in event.detail
    assert event.raw == mask_secrets(line)


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        ("password='top secret' next", "password='[masked]' next"),
        ('password="top secret" next', 'password="[masked]" next'),
        (r"password='it\'s a secret' next", "password='[masked]' next"),
        (r'password="say \"hi\" now" next', 'password="[masked]" next'),
        ("password=hunter2 next", "password=[masked] next"),
        ("password='abc def", "password=[masked]"),
        ('password="abc def', "password=[masked]"),
        ("password='a b\" c", "password=[masked]"),
        ("password=`a b` next", "password=`[masked]` next"),
        ("password=`a b", "password=[masked]"),
        ("dsn smtp://user:secret@host/x", "dsn smtp://user:[masked]@host/x"),
    ],
)
def test_quoted_secret_values_are_masked_completely(line: str, masked: str) -> None:
    assert mask_secrets(line) == masked


def test_filters_pass_over_other_events_without_refetching_them(rig: Rig) -> None:
    cursor = rig.service.cursor(rig.admin, "imap")
    rig.append(f"{STAMP} Login: user=<a@example.org>, method=PLAIN", "plain info line")
    rig.service.observe()
    wanted = LogFilter.of(kind="success")
    batch = rig.service.since(rig.admin, "imap", cursor, wanted)
    assert len(batch.entries) == 1 and batch.entries[0].kind == "success"
    assert rig.service.since(rig.admin, "imap", batch.cursor, wanted).entries == ()
    assert rig.service.since(rig.admin, "imap", cursor, wanted, peek=True).count == 1
    assert rig.service.since(rig.admin, "imap", cursor, LogFilter.of(q="info line")).entries[0].raw == "plain info line"


def test_a_large_backlog_is_delivered_in_bounded_chunks(rig: Rig) -> None:
    cursor = rig.service.cursor(rig.admin, "imap")
    rig.append(*(f"line {number}" for number in range(READ_LINES - 50)))
    rig.service.observe()
    seen: list[str] = []
    while True:
        batch = rig.service.since(rig.admin, "imap", cursor, EVERYTHING)
        assert len(batch.entries) <= FETCH_LIMIT
        seen.extend(event.raw for event in batch.entries)
        cursor = batch.cursor
        if not batch.more:
            break
    assert seen == [f"line {number}" for number in range(READ_LINES - 50)]


def test_a_burst_over_the_read_limit_leaves_a_visible_marker_that_passes_every_filter(rig: Rig) -> None:
    cursor = rig.service.cursor(rig.admin, "imap")
    rig.append(*(f"line {number}" for number in range(READ_LINES + 20)))
    rig.service.observe()
    batch = rig.service.since(rig.admin, "imap", cursor, LogFilter.of(kind="warning"))
    assert [event.title for event in batch.entries] == ["Some events were skipped"]
    assert batch.entries[0].marker


@pytest.mark.parametrize("cursor", ["ffffffff-0", "ffffffff-99999"])
def test_a_cursor_the_buffer_cannot_continue_is_reset(rig: Rig, cursor: str) -> None:
    batch = rig.service.since(rig.admin, "imap", cursor, EVERYTHING)
    assert batch.reset and batch.entries == ()
    assert rig.service.since(rig.admin, "imap", batch.cursor, EVERYTHING).reset is False


def test_a_cursor_older_than_the_buffer_is_reset(rig: Rig) -> None:
    start = rig.service.cursor(rig.admin, "imap")
    for _tick in range(-(-(BUFFER_ENTRIES + 50) // READ_LINES)):
        rig.append(*(f"line {number}" for number in range(READ_LINES)))
        rig.service.observe()
    assert rig.service.since(rig.admin, "imap", start, EVERYTHING).reset
    assert not rig.service.since(rig.admin, "imap", rig.service.cursor(rig.admin, "imap"), EVERYTHING).reset


def test_source_state_changes_give_one_hint_each(rig: Rig) -> None:
    flaky = Flaky()
    service = LogTailService(flaky, rig.world.services.views, lambda: NOW)
    assert service.observe() == ("logs.changed",)
    flaky.status = OperationStatus.FAILED
    assert service.observe() == ("logs.changed",)
    assert service.state(rig.admin, "imap") is TailState.UNREADABLE
    assert service.observe() == ()
    flaky.status = OperationStatus.UNSUPPORTED
    service.observe()
    assert service.state(rig.admin, "imap") is TailState.UNSUPPORTED
    flaky.status = OperationStatus.SUCCEEDED
    assert service.observe() == ("logs.changed",)
    assert service.state(rig.admin, "imap") is TailState.READABLE


def test_an_unavailable_log_capability_is_a_state_and_nothing_is_read(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    unavailable = CapabilityStatus(
        capability="log_access", evidence="unverified", availability="unavailable", simulated=True
    )
    monkeypatch.setattr(rig.world.services.views, "capability_status", lambda _capability: unavailable)
    executed = len(rig.world.adapter.executed)
    assert rig.service.observe() == ("logs.changed",)
    assert rig.service.state(rig.admin, "imap") is TailState.UNAVAILABLE
    assert len(rig.world.adapter.executed) == executed


def test_only_the_logs_page_audience_may_read(rig: Rig) -> None:
    assert rig.service.can_read(rig.admin) is True
    assert rig.service.can_read(Actor("viewer")) is False


def test_a_read_only_user_gets_neither_cursor_nor_events(rig: Rig) -> None:
    viewer = Actor("viewer")
    with pytest.raises(ExecutionNotPermittedError):
        rig.service.cursor(viewer, "imap")
    with pytest.raises(ExecutionNotPermittedError):
        rig.service.since(viewer, "imap", "aaaaaaaa-0", EVERYTHING)
