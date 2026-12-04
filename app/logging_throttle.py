#!/usr/bin/env python3
#
# app/logging_throttle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Rate-limited logging for failures that repeat on every probe or poll round.

The first occurrence of a key is logged at once. Later occurrences within ``interval`` seconds are
only counted; the next one after the interval is logged with ``repeats=<n>``, the number of
occurrences since the previous line, so a failing probe cannot flood the DEBUG log.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

DEFAULT_INTERVAL_SECONDS = 60.0
MAX_KEYS = 256


@dataclass
class _Entry:
    last_logged: float
    suppressed: int = 0


class RateLimitedLog:
    """One instance per logger; ``key`` names the failure whose repetitions are limited together."""

    def __init__(
        self,
        logger: logging.Logger,
        *,
        interval: float = DEFAULT_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._logger = logger
        self._interval = interval
        self._clock = clock
        self._guard = threading.Lock()
        self._entries: dict[str, _Entry] = {}

    def log(self, level: int, key: str, message: str, *args: object, exc_info: bool = False) -> bool:
        """Log ``message % args`` unless ``key`` was logged within the interval; True when a line was written."""
        if not self._logger.isEnabledFor(level):
            return False
        repeats = self._admit(key)
        if repeats is None:
            return False
        if repeats:
            message, args = f"{message} repeats=%d", (*args, repeats + 1)
        self._logger.log(level, message, *args, exc_info=exc_info, stacklevel=2)
        return True

    def reset(self, key: str) -> None:
        """Forget ``key`` so its next occurrence is logged at once, for example after a recovery."""
        with self._guard:
            self._entries.pop(key, None)

    def _admit(self, key: str) -> int | None:
        """None while the key is suppressed, else the number of occurrences held back since the last line."""
        now = self._clock()
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                if len(self._entries) >= MAX_KEYS:
                    self._entries.pop(next(iter(self._entries)))
                self._entries[key] = _Entry(now)
                return 0
            if now - entry.last_logged < self._interval:
                entry.suppressed += 1
                return None
            held_back = entry.suppressed
            entry.last_logged, entry.suppressed = now, 0
            return held_back
