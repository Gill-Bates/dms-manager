#!/usr/bin/env python3
#
# app/runtime/startup_phase.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The start-up phase and the setup gate of the background readers (Requirement 56).

While DMS is still starting, a probe failure is expected and not a finding: during the phase
``EscalatingLog`` keeps every failure at DEBUG. ``STARTUP`` is shared by the process; ``begin()`` starts
the clock when the application lifespan starts and again when the setup completes, because DMS is then created anew.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable

STARTUP_PHASE_SECONDS = 180.0
GATE_POLL_SECONDS = 2.0


class StartupPhase:
    """A restartable monotonic window; it is inactive until ``begin`` was called."""

    def __init__(self, duration: float = STARTUP_PHASE_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._duration = duration
        self._clock = clock
        self._began: float | None = None

    def begin(self) -> None:
        self._began = self._clock()

    def end(self) -> None:
        self._began = None

    def active(self) -> bool:
        began = self._began
        return began is not None and self._clock() - began < self._duration


STARTUP = StartupPhase()


async def when_setup_completes(
    stop: asyncio.Event,
    is_complete: Callable[[], Awaitable[bool]],
    *,
    poll: float = GATE_POLL_SECONDS,
) -> bool:
    """Wait until ``is_complete`` is true; False when ``stop`` came first. Opening the gate restarts the phase."""
    while not stop.is_set():
        complete = await is_complete()
        # A stop that arrived while the check ran must not open the gate: nothing may start after it.
        if stop.is_set():
            return False
        if complete:
            STARTUP.begin()
            return True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=poll)
    return False
