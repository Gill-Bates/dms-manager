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

from app.adapters.base import TechnicalError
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
