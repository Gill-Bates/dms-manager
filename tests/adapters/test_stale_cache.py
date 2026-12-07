#!/usr/bin/env python3
#
# tests/adapters/test_stale_cache.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Stale-while-revalidate cache: a read never waits for the source, a refresh reads it once."""

from __future__ import annotations

import threading
import time

import pytest

from app.adapters.base import DETAIL_LOADING, TechnicalError
from app.adapters.contract import SpamStatistics
from app.adapters.stale_cache import CachedRspamd, CachedServiceProbe, StaleCache

SEVEN, TWO, THREE = 7, 2, 3


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _wait(condition, seconds: float = 2.0) -> None:
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.005)
    assert condition()


def test_get_answers_pending_at_once_and_reads_the_source_in_the_background() -> None:
    release, calls = threading.Event(), []

    def load() -> int:
        calls.append(1)
        release.wait(2)
        return SEVEN

    cache = StaleCache(load, ttl=10, pending=lambda: -1)
    assert cache.get() == -1
    assert cache.get() == -1
    release.set()
    _wait(lambda: cache.loaded_at is not None)
    assert cache.get() == SEVEN
    assert len(calls) == 1


def test_a_stale_value_is_served_while_one_refresh_runs() -> None:
    clock, release, calls = _Clock(), threading.Event(), []

    def load() -> int:
        calls.append(1)
        if len(calls) > 1:
            release.wait(2)
        return len(calls)

    cache = StaleCache(load, ttl=5, pending=lambda: 0, monotonic=clock)
    assert cache.refresh() == 1
    clock.now = 6
    assert [cache.get(), cache.get(), cache.get()] == [1, 1, 1]
    release.set()
    _wait(lambda: cache.get() == TWO)
    assert len(calls) == TWO


def test_a_value_inside_the_ttl_is_not_read_again() -> None:
    clock, calls = _Clock(), []
    cache = StaleCache(lambda: calls.append(1) or 1, ttl=5, pending=lambda: 0, monotonic=clock)
    cache.refresh()
    clock.now = 4.9
    assert cache.get() == 1
    assert len(calls) == 1


def test_a_failed_read_is_stored_and_raised_to_the_caller() -> None:
    def load() -> int:
        message = "down"
        raise TechnicalError("interface_unreachable", message)

    cache = StaleCache(load, ttl=5, pending=lambda: 0)
    with pytest.raises(TechnicalError):
        cache.refresh()
    with pytest.raises(TechnicalError):
        cache.get()


def test_an_older_background_read_never_overwrites_the_result_of_a_later_refresh() -> None:
    older_started, second_started, release_older = threading.Event(), threading.Event(), threading.Event()
    calls: list[int] = []

    def load() -> str:
        calls.append(1)
        number = len(calls)
        if number == 1:
            older_started.set()
            release_older.wait(2)
        else:
            second_started.set()
        return f"read-{number}"

    cache = StaleCache(load, ttl=1000, pending=lambda: "pending")
    cache.get()
    assert older_started.wait(2)
    refresher = threading.Thread(target=cache.refresh)
    refresher.start()
    # A serialized cache holds the refresh back until the older read ends, so this wait times out there.
    second_started.wait(0.2)
    release_older.set()
    refresher.join(2)
    assert not refresher.is_alive()
    for worker in threading.enumerate():
        if worker.name == "stale-cache-refresh":
            worker.join(2)
    assert len(calls) == TWO
    assert cache.get() == "read-2"


def test_the_service_probe_and_the_rspamd_wrapper_call_the_source_only_in_the_background() -> None:
    probe_calls, stat_calls = [], []

    class Controller:
        def statistics(self) -> SpamStatistics:
            stat_calls.append(1)
            return SpamStatistics(scanned=THREE, actions={})

    probe = CachedServiceProbe(lambda: probe_calls.append(1) or {"imap": "active"})
    rspamd = CachedRspamd(Controller())
    assert probe() == {}
    with pytest.raises(TechnicalError):
        rspamd.statistics()
    _wait(lambda: probe_calls and stat_calls)
    _wait(lambda: probe() == {"imap": "active"})
    assert rspamd.statistics().scanned == THREE
    assert rspamd.refresh().scanned == THREE
    assert len(stat_calls) == TWO


def test_the_first_rspamd_read_is_typed_as_loading_and_a_failed_first_read_is_settled() -> None:
    class Controller:
        def statistics(self) -> SpamStatistics:
            raise TechnicalError("timeout", "no answer")

    rspamd = CachedRspamd(Controller())
    assert rspamd.pending
    with pytest.raises(TechnicalError) as loading:
        rspamd.statistics()
    assert loading.value.detail == DETAIL_LOADING
    _wait(lambda: not rspamd.pending)
    with pytest.raises(TechnicalError) as failed:
        rspamd.statistics()
    assert (failed.value.code, failed.value.detail) == ("timeout", None)


def test_a_failing_service_probe_is_read_again_after_ten_then_twenty_then_thirty_seconds() -> None:
    clock, results = _Clock(), []
    states = iter(["down", "down", "down", "up", "up"])

    def probe() -> dict[str, str]:
        results.append(clock.now)
        return {"smtp": next(states)}

    cache = CachedServiceProbe(
        probe,
        ttl=30.0,
        retry_steps=(10.0, 20.0),
        is_failed=lambda checks: checks["smtp"] != "up",
        monotonic=clock,
    )
    for moment in (0.0, 5.0, 10.0, 25.0, 30.0, 59.0, 60.0, 89.0, 90.0):
        clock.now = moment
        cache()
        _wait(lambda: not any(t.name == "stale-cache-refresh" for t in threading.enumerate()))
    assert results == [0.0, 10.0, 30.0, 60.0, 90.0]


def test_refresh_returns_its_own_result_despite_a_following_failed_background_read() -> None:
    first_done, second_started = threading.Event(), threading.Event()
    outcomes: list[object] = ["fresh", TechnicalError("interface_unreachable", "down")]
    cache = StaleCache(lambda: _next(outcomes), pending=lambda: "pending", ttl=0.0)
    original = cache._read  # noqa: SLF001

    def read_then_let_another_finish(*, background: bool = False):
        result = original(background=background)
        if not background:
            first_done.set()
            second_started.wait(2.0)
        return result

    cache._read = read_then_let_another_finish  # noqa: SLF001
    result: list[str] = []
    worker = threading.Thread(target=lambda: result.append(cache.refresh()))
    worker.start()
    assert first_done.wait(2.0)
    assert isinstance(original()[1], TechnicalError)
    second_started.set()
    worker.join(2.0)
    assert result == ["fresh"]


def _next(outcomes: list[object]) -> str:
    outcome = outcomes.pop(0)
    if isinstance(outcome, Exception):
        raise outcome
    return str(outcome)


class ProbeDownError(Exception):
    pass


def test_the_service_probe_is_pending_until_its_first_read_finished_even_when_that_read_fails() -> None:
    release = threading.Event()

    def failing() -> dict[str, str]:
        release.wait(2)
        raise ProbeDownError

    probe = CachedServiceProbe(failing)
    assert probe.pending
    assert probe() == {}
    assert probe.pending
    release.set()
    _wait(lambda: not probe.pending)
    with pytest.raises(ProbeDownError):
        probe()
    ok = CachedServiceProbe(lambda: {"imap": "active"})
    ok()
    _wait(lambda: not ok.pending)
