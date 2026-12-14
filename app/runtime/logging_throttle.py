#!/usr/bin/env python3
#
# app/runtime/logging_throttle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Escalating log for transient events such as a failed probe, a timeout or an incomplete read.

Per key (component, failure kind and target) an isolated failure is logged at DEBUG only. The key
escalates to one WARNING when it failed ``threshold`` times in a row, or when it fails again within
``window`` seconds after a recovery (flapping). While it persists, at most one WARNING per
``interval`` seconds follows with the running count; the occurrences between stay at DEBUG. A
success resets the key and, after an escalation, logs one INFO line. During the start-up phase
(``app.runtime.startup_phase``) failures stay at DEBUG and are not counted.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.runtime.startup_phase import STARTUP

DEFAULT_THRESHOLD = 3
DEFAULT_WINDOW_SECONDS = 300.0
DEFAULT_INTERVAL_SECONDS = 60.0
MAX_KEYS = 256


@dataclass(frozen=True)
class Verdict:
    """The level of one failure line and the text to append: empty, or the escalation count."""

    level: int
    suffix: str


@dataclass
class _Entry:
    failures: int = 0
    first_seen: float = 0.0
    last_warned: float | None = None
    recovered_at: float | None = None


class EscalatingLog:
    """One instance per logger; thread-safe, the key table is bounded and evicts the oldest key."""

    def __init__(
        self,
        logger: logging.Logger,
        *,
        threshold: int = DEFAULT_THRESHOLD,
        window: float = DEFAULT_WINDOW_SECONDS,
        interval: float = DEFAULT_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._logger = logger
        self._threshold = threshold
        self._window = window
        self._interval = interval
        self._clock = clock
        self._guard = threading.Lock()
        self._entries: dict[str, _Entry] = {}

    def verdict(self, key: str) -> Verdict:
        """Record a failure of ``key``; the verdict names the level to log at and the escalation suffix."""
        if STARTUP.active():
            return Verdict(logging.DEBUG, "")
        now = self._clock()
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                if len(self._entries) >= MAX_KEYS:
                    self._entries.pop(next(iter(self._entries)))
                entry = self._entries[key] = _Entry()
            if entry.failures == 0:
                entry.first_seen = now
            entry.failures += 1
            flapping = entry.recovered_at is not None and now - entry.recovered_at <= self._window
            if entry.last_warned is None:
                escalate = entry.failures >= self._threshold or flapping
            else:
                escalate = now - entry.last_warned >= self._interval
            if escalate:
                entry.last_warned = now
            count, age = entry.failures, now - entry.first_seen
        if escalate:
            return Verdict(logging.WARNING, f" repeated={count} first_seen_ago={age:.0f}s")
        return Verdict(logging.DEBUG, "")

    def failure(self, key: str, message: str, *args: object, exc_info: bool = False) -> int:
        """Record and log a failure of ``key``; returns the level used, 0 when that level is disabled."""
        verdict = self.verdict(key)
        if not self._logger.isEnabledFor(verdict.level):
            return 0
        text = message % args if args else message
        self._logger.log(verdict.level, "%s%s", text, verdict.suffix, exc_info=exc_info, stacklevel=2)
        return verdict.level

    def clear(self) -> None:
        """Forget every key, for example between tests that share a module-level instance."""
        with self._guard:
            self._entries.clear()

    def success(self, key: str, message: str, *args: object) -> bool:
        """Reset ``key``; after an escalation log one INFO line and return True."""
        with self._guard:
            entry = self._entries.get(key)
            if entry is None or entry.failures == 0:
                return False
            now = self._clock()
            count, age, escalated = entry.failures, now - entry.first_seen, entry.last_warned is not None
            entry.failures, entry.last_warned, entry.recovered_at = 0, None, now
        if escalated and self._logger.isEnabledFor(logging.INFO):
            text = message % args if args else message
            self._logger.info("%s recovered after %d failures in %ds", text, count, age, stacklevel=2)
        return escalated
