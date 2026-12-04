#!/usr/bin/env python3
#
# tests/test_logging_throttle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Rate-limited logging: first line at once, then one line per interval with a repetition count."""

from __future__ import annotations

import logging

import pytest

from app.logging_throttle import MAX_KEYS, RateLimitedLog

LOGGER = logging.getLogger("tests.logging_throttle")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == LOGGER.name]


def test_first_occurrence_is_logged_and_repeats_within_the_interval_are_held_back(
    caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    limited = RateLimitedLog(LOGGER, clock=clock)
    written = []
    for _ in range(4):
        written.append(limited.log(logging.WARNING, "probe", "probe failed host=%s", "dms"))
        clock.now += 10
    assert written == [True, False, False, False]
    assert messages(caplog) == ["probe failed host=dms"]


def test_next_line_after_the_interval_carries_the_repetition_count(
    caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    limited = RateLimitedLog(LOGGER, clock=clock)
    for _ in range(3):
        limited.log(logging.WARNING, "probe", "probe failed host=%s", "dms")
        clock.now += 20
    clock.now += 1
    assert limited.log(logging.WARNING, "probe", "probe failed host=%s", "dms")
    assert messages(caplog) == ["probe failed host=dms", "probe failed host=dms repeats=3"]
    assert not limited.log(logging.WARNING, "probe", "probe failed host=%s", "dms")


def test_keys_are_limited_independently_and_reset_logs_at_once(caplog: pytest.LogCaptureFixture, clock: Clock) -> None:
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    limited = RateLimitedLog(LOGGER, clock=clock)
    limited.log(logging.INFO, "imap", "imap down")
    limited.log(logging.INFO, "smtp", "smtp down")
    assert not limited.log(logging.INFO, "imap", "imap down")
    limited.reset("imap")
    assert limited.log(logging.INFO, "imap", "imap down")
    assert messages(caplog) == ["imap down", "smtp down", "imap down"]


def test_disabled_level_neither_logs_nor_counts(caplog: pytest.LogCaptureFixture, clock: Clock) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER.name)
    limited = RateLimitedLog(LOGGER, clock=clock)
    assert not limited.log(logging.DEBUG, "probe", "probe failed")
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    assert limited.log(logging.DEBUG, "probe", "probe failed")
    assert messages(caplog) == ["probe failed"]


def test_key_table_stays_bounded_and_forgets_the_oldest_key(caplog: pytest.LogCaptureFixture, clock: Clock) -> None:
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    limited = RateLimitedLog(LOGGER, clock=clock)
    for number in range(MAX_KEYS + 1):
        limited.log(logging.DEBUG, f"key-{number}", "x")
    assert limited.log(logging.DEBUG, "key-0", "x")
    assert not limited.log(logging.DEBUG, f"key-{MAX_KEYS}", "x")
