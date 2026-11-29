#!/usr/bin/env python3
#
# app/middleware/rate_limit.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Request rate limit per client and endpoint group with HTTP 429 (Requirement 25.5).

A sliding window of request times per (client, group), kept in memory: the Management_App runs as
one process, a restart resets the counters, which is acceptable for an abuse limit. The client is the
address of the TCP peer; forwarded headers are not trusted here, a reverse proxy deployment sets the
peer address through DMS_MANAGER_TRUSTED_PROXIES in app.main. Limits are configurable per group through
`DMS_MANAGER_RATE_LIMIT_<GROUP>=<requests>/<seconds>` (group name upper case, `-` as `_`).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus

from starlette.types import ASGIApp, Receive, Scope, Send

from app.middleware.responses import error_response
from app.middleware.security_headers import CSP_REPORT_PATH

ENV_PREFIX = "DMS_MANAGER_RATE_LIMIT_"
MAX_TRACKED_KEYS = 10_000

GROUP_LOGIN = "login"
GROUP_API = "api"
GROUP_UI = "ui"
GROUP_STATIC = "static"
GROUP_HEALTH = "health"
GROUP_CSP_REPORT = "csp-report"

_LOGIN_PATHS = frozenset({"/login", "/api/v1/auth/login"})
# Showing the form is an ordinary page view; only submitting it is a login attempt.
_LOGIN_FORM_PATH = "/ui/login"


class RateLimitConfigError(ValueError):
    """A rate limit setting is not `<requests>/<seconds>` with positive, finite numbers."""


@dataclass(frozen=True)
class RateRule:
    limit: int
    window_seconds: float

    def __post_init__(self) -> None:
        if self.limit < 1 or not math.isfinite(self.window_seconds) or self.window_seconds <= 0:
            message = "a rate rule needs at least one request and a positive, finite window"
            raise RateLimitConfigError(message)


DEFAULT_RULES: dict[str, RateRule] = {
    GROUP_LOGIN: RateRule(10, 60),
    GROUP_API: RateRule(300, 60),
    GROUP_UI: RateRule(600, 60),
    GROUP_STATIC: RateRule(1200, 60),
    GROUP_HEALTH: RateRule(120, 60),
    GROUP_CSP_REPORT: RateRule(30, 60),
}


def group_of(path: str, method: str = "GET") -> str:
    if path in _LOGIN_PATHS or (path == _LOGIN_FORM_PATH and method == "POST"):
        return GROUP_LOGIN
    if path == "/health":
        return GROUP_HEALTH
    if path == CSP_REPORT_PATH:
        return GROUP_CSP_REPORT
    if path.startswith("/static/"):
        return GROUP_STATIC
    if path.startswith("/api/"):
        return GROUP_API
    return GROUP_UI


def rules_from_environment(environ: Mapping[str, str]) -> dict[str, RateRule]:
    """The defaults with every `DMS_MANAGER_RATE_LIMIT_<GROUP>` override applied."""
    rules = dict(DEFAULT_RULES)
    for group in DEFAULT_RULES:
        name = ENV_PREFIX + group.upper().replace("-", "_")
        value = environ.get(name)
        if value is None:
            continue
        rules[group] = _parse_rule(name, value)
    return rules


def _parse_rule(name: str, value: str) -> RateRule:
    count, _, seconds = value.partition("/")
    try:
        return RateRule(int(count), float(seconds))
    except ValueError, RateLimitConfigError:
        message = f"{name} must be <requests>/<seconds> with positive, finite numbers"
        raise RateLimitConfigError(message) from None


class SlidingWindowLimiter:
    def __init__(self, rules: Mapping[str, RateRule], clock: Callable[[], float] = time.monotonic) -> None:
        self._rules = dict(rules)
        self._clock = clock
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, client: str, group: str) -> float | None:
        """None when the request may pass (and is counted), else the seconds until it may."""
        rule = self._rules.get(group)
        if rule is None:
            return None
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault((client, group), deque())
            while hits and hits[0] <= now - rule.window_seconds:
                hits.popleft()
            if len(hits) >= rule.limit:
                return max(hits[0] + rule.window_seconds - now, 0.0)
            hits.append(now)
            if len(self._hits) > MAX_TRACKED_KEYS:
                self._shrink(now)
            return None

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._hits)

    def _shrink(self, now: float) -> None:
        idle = [
            key for key, hits in self._hits.items() if not hits or hits[-1] <= now - self._rules[key[1]].window_seconds
        ]
        for key in idle:
            del self._hits[key]
        # Still too many live keys: drop the longest-tracked ones instead of growing without bound.
        excess = len(self._hits) - MAX_TRACKED_KEYS
        if excess > 0:
            for key in list(self._hits)[: excess + MAX_TRACKED_KEYS // 10]:
                del self._hits[key]


class RateLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        rules: Mapping[str, RateRule] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._limiter = SlidingWindowLimiter(DEFAULT_RULES if rules is None else rules, clock)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        client = scope["client"][0] if scope.get("client") else "unknown"
        wait = self._limiter.check(client, group_of(scope["path"], scope["method"]))
        if wait is not None:
            response = error_response(
                HTTPStatus.TOO_MANY_REQUESTS,
                "rate_limited",
                "too many requests",
                {"Retry-After": str(max(1, math.ceil(wait)))},
            )
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)
