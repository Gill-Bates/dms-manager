#!/usr/bin/env python3
#
# tests/services/test_live_watch.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""run_live_watch: one observation loop announces changes and survives a failing observation."""

from __future__ import annotations

import asyncio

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
