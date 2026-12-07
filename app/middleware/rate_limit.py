#!/usr/bin/env python3
#
# app/middleware/rate_limit.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Request rate limit per client and endpoint group with HTTP 429 (Requirement 25.5).

A sliding window of request times per (client, group), kept in memory: the Management_App runs as
one process, a restart resets the counters, which is acceptable for an abuse limit. The client is the
address the ProxyHeadersMiddleware resolved (DMS_MANAGER_TRUSTED_PROXIES in app.main), bucketed per IPv4
address or IPv6 /64. A full client table refuses new clients with 429 instead of dropping live counters.
Limits are configurable per group through
`DMS_MANAGER_RATE_LIMIT_<GROUP>=<requests>/<seconds>` (group name upper case, `-` as `_`).
"""

from __future__ import annotations

import logging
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
from app.security.client_address import PEER_SCOPE_KEY, client_bucket, is_private_ipv4

ENV_PREFIX = "DMS_MANAGER_RATE_LIMIT_"
MAX_TRACKED_KEYS = 10_000
MAX_RETRY_AFTER_SECONDS = 60.0
SWEEP_INTERVAL_SECONDS = 1.0
ERROR_LOG_INTERVAL_SECONDS = 60.0
PROXY_HEADERS = (b"x-forwarded-for", b"forwarded")

LOG = logging.getLogger(__name__)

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


class CapacityExhaustedError(RuntimeError):
    """The client table is full of live counters; `retry_after` is seconds until a slot may free up."""

    def __init__(self, retry_after: float) -> None:
        super().__init__("rate limit client table is full")
        self.retry_after = retry_after


class SlidingWindowLimiter:
    def __init__(self, rules: Mapping[str, RateRule], clock: Callable[[], float] = time.monotonic) -> None:
        self._rules = dict(rules)
        self._clock = clock
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()
        self._last_sweep = -math.inf
        self._retry_hint = 1.0

    def check(self, client: str, group: str) -> float | None:
        """None when the request may pass (and is counted), else the seconds until it may.

        Raises:
            CapacityExhaustedError: the table holds `MAX_TRACKED_KEYS` live counters and `client` is new.
        """
        rule = self._rules.get(group)
        if rule is None:
            return None
        now = self._clock()
        with self._lock:
            hits = self._hits.get((client, group))
            if hits is None:
                if len(self._hits) >= MAX_TRACKED_KEYS:
                    self._sweep(now)
                    if len(self._hits) >= MAX_TRACKED_KEYS:
                        raise CapacityExhaustedError(self._retry_hint)
                hits = self._hits[client, group] = deque()
            while hits and hits[0] <= now - rule.window_seconds:
                hits.popleft()
            if len(hits) >= rule.limit:
                return max(hits[0] + rule.window_seconds - now, 0.0)
            hits.append(now)
            return None

    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._hits)

    def _sweep(self, now: float) -> None:
        """Drop expired counters, at most once per second; remember when the next one expires."""
        if now - self._last_sweep < SWEEP_INTERVAL_SECONDS:
            return
        self._last_sweep = now
        soonest = MAX_RETRY_AFTER_SECONDS
        for key, hits in list(self._hits.items()):
            expires = hits[-1] + self._rules[key[1]].window_seconds - now if hits else 0.0
            if expires <= 0:
                del self._hits[key]
            else:
                soonest = min(soonest, expires)
        self._retry_hint = max(soonest, 1.0)


class RateLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        rules: Mapping[str, RateRule] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._clock = clock
        self._limiter = SlidingWindowLimiter(DEFAULT_RULES if rules is None else rules, clock)
        self._last_error_log = -math.inf
        self._proxy_header_warned = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        host = scope["client"][0] if scope.get("client") else None
        self._warn_about_unlisted_proxy(scope, host)
        wait = self._wait_for(client_bucket(host), group_of(scope["path"], scope["method"]))
        if wait is not None:
            response = error_response(
                HTTPStatus.TOO_MANY_REQUESTS,
                "rate_limited",
                "too many requests",
                {"Retry-After": str(min(max(1, math.ceil(wait)), int(MAX_RETRY_AFTER_SECONDS)))},
            )
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _wait_for(self, client: str, group: str) -> float | None:
        """Seconds to wait, or None; a full table and an internal error both refuse (fail closed)."""
        try:
            return self._limiter.check(client, group)
        except CapacityExhaustedError as error:
            return error.retry_after
        except Exception:
            now = self._clock()
            if now - self._last_error_log >= ERROR_LOG_INTERVAL_SECONDS:
                self._last_error_log = now
                LOG.exception("rate limiter failed; answering 429")
            return 1.0

    def _warn_about_unlisted_proxy(self, scope: Scope, host: str | None) -> None:
        """Once per process: a private peer sends proxy headers that are not trusted, so every user shares it."""
        if self._proxy_header_warned:
            return
        peer = scope.get(PEER_SCOPE_KEY)
        if peer is None or peer != host or not is_private_ipv4(peer):
            return
        if not any(name in PROXY_HEADERS for name, _ in scope.get("headers", ())):
            return
        self._proxy_header_warned = True
        LOG.warning(
            "request from private peer %s carries X-Forwarded-For or Forwarded, but the peer is not trusted; "
            "all clients behind it share one rate limit. Add the proxy to DMS_MANAGER_TRUSTED_PROXIES",
            peer,
        )
