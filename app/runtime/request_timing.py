#!/usr/bin/env python3
#
# app/runtime/request_timing.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Per-request time spent in executor calls and in the failure probe, for Server-Timing and the slow-request log.

The middleware binds one `RequestTiming` to a context variable. Handlers that run in the thread pool inherit a
copy of the context that points at the same object, so their executor calls are counted on the request.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from contextvars import ContextVar, Token
from dataclasses import dataclass, field


@dataclass
class RequestTiming:
    executor_seconds: float = 0.0
    executor_calls: int = 0
    probe_seconds: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_executor_call(self, seconds: float) -> None:
        with self._lock:
            self.executor_seconds += seconds
            self.executor_calls += 1

    def add_probe(self, seconds: float) -> None:
        with self._lock:
            self.probe_seconds += seconds


_CURRENT: ContextVar[RequestTiming | None] = ContextVar("request_timing", default=None)


def bind(timing: RequestTiming) -> Token[RequestTiming | None]:
    return _CURRENT.set(timing)


def unbind(token: Token[RequestTiming | None]) -> None:
    _CURRENT.reset(token)


def record_executor_call(seconds: float) -> None:
    """Count one executor request on the current web request; outside a request nothing is recorded."""
    if (timing := _CURRENT.get()) is not None:
        timing.add_executor_call(seconds)


def record_probe(seconds: float) -> None:
    if (timing := _CURRENT.get()) is not None:
        timing.add_probe(seconds)


@contextlib.contextmanager
def tracked(timing: RequestTiming) -> Iterator[RequestTiming]:
    token = bind(timing)
    try:
        yield timing
    finally:
        unbind(token)
