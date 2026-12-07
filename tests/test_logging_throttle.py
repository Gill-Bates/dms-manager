#!/usr/bin/env python3
#
# tests/test_logging_throttle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Escalating log: DEBUG first, one WARNING on repetition, one WARNING per minute, INFO on recovery."""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.runtime.logging_throttle import MAX_KEYS, EscalatingLog
from app.runtime.startup_phase import StartupPhase, when_setup_completes

LOGGER = logging.getLogger("tests.logging_throttle")
SECOND_WARNING = 2


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def escalating(caplog: pytest.LogCaptureFixture, clock: Clock) -> EscalatingLog:
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    return EscalatingLog(LOGGER, clock=clock)


def levels(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.levelname for record in caplog.records if record.name == LOGGER.name]


def test_first_and_second_failure_log_only_debug(escalating: EscalatingLog, caplog: pytest.LogCaptureFixture) -> None:
    escalating.failure("probe", "probe failed host=%s", "dms")
    escalating.failure("probe", "probe failed host=%s", "dms")
    assert levels(caplog) == ["DEBUG", "DEBUG"]


def test_consecutive_failures_log_exactly_one_warning_with_count(
    escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    for _ in range(3):
        escalating.failure("probe", "probe failed host=%s", "dms")
        clock.now += 10
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == ["probe failed host=dms repeated=3 first_seen_ago=20s"]


def test_further_failures_within_the_minute_stay_debug_then_one_warning_per_minute(
    escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    for _ in range(3):
        escalating.failure("probe", "probe failed")
    for _ in range(5):
        clock.now += 10
        escalating.failure("probe", "probe failed")
    assert levels(caplog).count("WARNING") == 1
    clock.now += 20
    escalating.failure("probe", "probe failed")
    assert levels(caplog).count("WARNING") == SECOND_WARNING
    assert caplog.records[-1].getMessage().startswith("probe failed repeated=9 ")


def test_success_resets_the_counter(escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock) -> None:
    escalating.failure("probe", "probe failed")
    escalating.failure("probe", "probe failed")
    assert not escalating.success("probe", "probe ok")
    clock.now += 600
    escalating.failure("probe", "probe failed")
    escalating.failure("probe", "probe failed")
    assert "WARNING" not in levels(caplog)
    assert "INFO" not in levels(caplog)


def test_recovery_after_escalation_logs_one_info(
    escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    for _ in range(3):
        escalating.failure("probe", "probe failed host=%s", "dms")
        clock.now += 5
    assert escalating.success("probe", "probe ok host=%s", "dms")
    assert not escalating.success("probe", "probe ok host=%s", "dms")
    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert infos == ["probe ok host=dms recovered after 3 failures in 15s"]


def test_failure_right_after_a_recovery_escalates_as_flapping(
    escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    for _ in range(3):
        escalating.failure("probe", "probe failed")
    escalating.success("probe", "probe ok")
    clock.now += 30
    escalating.failure("probe", "probe failed")
    assert levels(caplog)[-1] == "WARNING"


def test_keys_are_independent(escalating: EscalatingLog, caplog: pytest.LogCaptureFixture) -> None:
    for key in ("imap", "smtp", "imap", "smtp"):
        escalating.failure(key, "failed")
    assert "WARNING" not in levels(caplog)


def test_key_table_stays_bounded_and_forgets_the_oldest_key(escalating: EscalatingLog) -> None:
    escalating.failure("key-0", "failed")
    escalating.failure("key-0", "failed")
    for number in range(1, MAX_KEYS + 1):
        escalating.failure(f"key-{number}", "failed")
    assert escalating.failure("key-0", "failed") == logging.DEBUG
    assert escalating.failure("key-0", "failed") == logging.DEBUG
    assert escalating.failure("key-0", "failed") == logging.WARNING


def test_failures_during_the_startup_phase_stay_debug_and_are_not_counted(
    escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    phase = StartupPhase(180.0, clock)
    monkeypatch.setattr("app.runtime.logging_throttle.STARTUP", phase)
    phase.begin()
    for _ in range(5):
        escalating.failure("probe", "probe failed host=%s", "dms")
        clock.now += 10
    assert set(levels(caplog)) == {"DEBUG"}
    clock.now += 200
    escalating.failure("probe", "probe failed host=%s", "dms")
    assert levels(caplog)[-1] == "DEBUG"


def test_the_setup_gate_waits_for_completion_and_restarts_the_phase(monkeypatch: pytest.MonkeyPatch) -> None:
    phase = StartupPhase()
    monkeypatch.setattr("app.runtime.startup_phase.STARTUP", phase)
    answers = iter([False, False, True])

    async def complete() -> bool:
        return next(answers)

    async def scenario() -> tuple[bool, bool]:
        opened = await when_setup_completes(asyncio.Event(), complete, poll=0.001)
        stopped = asyncio.Event()
        stopped.set()
        return opened, await when_setup_completes(stopped, complete, poll=0.001)

    assert asyncio.run(scenario()) == (True, False)
    assert phase.active()


def test_the_setup_gate_stays_closed_when_stop_arrives_during_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    phase = StartupPhase()
    monkeypatch.setattr("app.runtime.startup_phase.STARTUP", phase)

    async def scenario() -> bool:
        stop = asyncio.Event()

        async def complete() -> bool:
            stop.set()
            return True

        return await when_setup_completes(stop, complete, poll=0.001)

    assert asyncio.run(scenario()) is False
    assert not phase.active()


def test_a_literal_percent_without_arguments_is_logged_unformatted(
    escalating: EscalatingLog, caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    for _ in range(3):
        escalating.failure("probe", "quota at 100% of limit")
        clock.now += 10
    assert escalating.success("probe", "quota 100% ok")
    messages = [record.getMessage() for record in caplog.records]
    assert messages[0] == "quota at 100% of limit"
    assert messages[2] == "quota at 100% of limit repeated=3 first_seen_ago=20s"
    assert messages[3] == "quota 100% ok recovered after 3 failures in 30s"


def test_placeholders_are_formatted_and_a_disabled_level_logs_nothing(
    caplog: pytest.LogCaptureFixture, clock: Clock
) -> None:
    caplog.set_level(logging.ERROR, logger=LOGGER.name)
    quiet = EscalatingLog(LOGGER, clock=clock)
    assert quiet.failure("probe", "probe failed host=%s", "dms") == 0
    assert not caplog.records
    caplog.set_level(logging.DEBUG, logger=LOGGER.name)
    assert quiet.failure("probe", "probe failed host=%s", "dms") == logging.DEBUG
    assert caplog.records[-1].getMessage() == "probe failed host=dms"
