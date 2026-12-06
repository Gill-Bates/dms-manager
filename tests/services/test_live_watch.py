#!/usr/bin/env python3
#
# tests/services/test_live_watch.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""run_live_watch: one observation loop announces changes and survives a failing observation."""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.services.live_watch import run_live_watch


def test_changes_are_emitted_and_a_failing_observation_does_not_end_the_loop() -> None:
    stop_holder: list[asyncio.Event] = []
    emitted: list[tuple[str, ...]] = []
    answers = iter([RuntimeError("boom"), ("queue.changed", "dashboard.changed"), ()])

    def observe() -> tuple[str, ...]:
        answer = next(answers, ())
        if isinstance(answer, Exception):
            raise answer
        return answer

    def emit(*names: str) -> None:
        emitted.append(names)
        stop_holder[0].set()

    async def run() -> None:
        stop = asyncio.Event()
        stop_holder.append(stop)
        await asyncio.wait_for(run_live_watch(observe, emit, stop, interval=0.01), timeout=5)

    asyncio.run(run())

    assert emitted == [("queue.changed", "dashboard.changed")]


def test_start_changes_and_stop_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    stop_holder: list[asyncio.Event] = []

    def observe() -> tuple[str, ...]:
        return ("queue.changed", "dashboard.changed")

    def emit(*_names: str) -> None:
        stop_holder[0].set()

    async def run() -> None:
        stop = asyncio.Event()
        stop_holder.append(stop)
        await asyncio.wait_for(run_live_watch(observe, emit, stop, interval=0.01), timeout=5)

    with caplog.at_level(logging.DEBUG, logger="app.services.live_watch"):
        asyncio.run(run())
    lines = [record.getMessage() for record in caplog.records]
    assert lines[0].startswith("live watch start source=") and lines[0].endswith("interval=0.01s")
    assert lines[1].endswith("names=queue.changed,dashboard.changed")
    assert lines[-1].startswith("live watch stop source=")
