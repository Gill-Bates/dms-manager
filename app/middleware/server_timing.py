#!/usr/bin/env python3
#
# app/middleware/server_timing.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`Server-Timing` header and slow-request log line for UI pages.

Pure ASGI. The times are taken when the response starts, so they cover the handler and the inner middleware.
The SSE stream and static files are not measured.
"""

from __future__ import annotations

import contextlib
import logging
import time

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.runtime import request_memo, request_timing
from app.runtime.request_timing import RequestTiming

log = logging.getLogger("dms-request-timing")

UI_PREFIX = "/ui"
EXCLUDED_PREFIXES = ("/ui/events",)
SLOW_REQUEST_ENV = "DMS_MANAGER_SLOW_REQUEST_SECONDS"
DEFAULT_SLOW_REQUEST_SECONDS = 2.0


def slow_threshold_from_environment(raw: str | None) -> float:
    """Seconds above which a request is logged; 0 turns the log off. Raises ValueError for anything else."""
    if raw is None or not raw.strip():
        return DEFAULT_SLOW_REQUEST_SECONDS
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not value >= 0 or value == float("inf"):
        message = f"{SLOW_REQUEST_ENV} must be a number of seconds, 0 or greater"
        raise ValueError(message)
    return value


def _milliseconds(seconds: float) -> str:
    return f"{seconds * 1000:.1f}"


def header_value(total: float, timing: RequestTiming) -> str:
    return (
        f"total;dur={_milliseconds(total)}, "
        f'executor;dur={_milliseconds(timing.executor_seconds)};desc="{timing.executor_calls} calls", '
        f"probe;dur={_milliseconds(timing.probe_seconds)}"
    )


class ServerTimingMiddleware:
    def __init__(self, app: ASGIApp, *, slow_seconds: float = DEFAULT_SLOW_REQUEST_SECONDS) -> None:
        self._app = app
        self._slow_seconds = slow_seconds

    @staticmethod
    def _measured(path: str) -> bool:
        return (path == UI_PREFIX or path.startswith(f"{UI_PREFIX}/")) and not path.startswith(EXCLUDED_PREFIXES)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._measured(scope["path"]):
            await self._app(scope, receive, send)
            return
        started = time.perf_counter()
        timing = RequestTiming()

        async def timed_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                total = time.perf_counter() - started
                MutableHeaders(scope=message).append("Server-Timing", header_value(total, timing))
                self._log_if_slow(scope, total, timing)
            await send(message)

        # Only a read-only request may reuse values; a write can change them before the response is rendered.
        memo = request_memo.RequestMemo() if scope["method"] in {"GET", "HEAD"} else None
        with request_timing.tracked(timing), contextlib.ExitStack() as stack:
            if memo is not None:
                stack.enter_context(request_memo.bound(memo))
            await self._app(scope, receive, timed_send)

    def _log_if_slow(self, scope: Scope, total: float, timing: RequestTiming) -> None:
        if self._slow_seconds > 0 and total >= self._slow_seconds:
            log.warning(
                "slow request %s %s: %.2f s total, %.2f s in %d executor calls, %.2f s in the failure probe",
                scope["method"],
                scope["path"],
                total,
                timing.executor_seconds,
                timing.executor_calls,
                timing.probe_seconds,
            )
