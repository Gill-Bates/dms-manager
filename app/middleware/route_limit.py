#!/usr/bin/env python3
#
# app/middleware/route_limit.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Per-route request budgets as a FastAPI dependency; the middleware stays the global floor.

Usage: `@router.post("/x", dependencies=[Depends(rate_limit("5/minute"))])`. Every `rate_limit(...)`
call owns one sliding window per application, so two routes with the same limit count apart. The
client is the bucket of the address the ProxyHeadersMiddleware resolved against
DMS_MANAGER_TRUSTED_PROXIES. Route dependencies run before authentication and body validation, so an
unauthenticated flood cannot bypass a budget. A full table or an internal error refuses (fail closed).
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from http import HTTPStatus

from fastapi import FastAPI, Request

from app.middleware.rate_limit import (
    ERROR_LOG_INTERVAL_SECONDS,
    MAX_RETRY_AFTER_SECONDS,
    CapacityExhaustedError,
    RateRule,
    SlidingWindowLimiter,
)
from app.security.client_address import client_bucket

LOG = logging.getLogger(__name__)

RATE_LIMIT_CRITICAL = "3/minute"  # restore and import: replace live data
RATE_LIMIT_OUTBOUND = "5/minute"  # CPU-heavy work and logins against DMS
RATE_LIMIT_HEAVY = "10/minute"  # backups, exports, outbound checks, apply and drift decisions
RATE_LIMIT_DEFAULT = "60/minute"  # other authenticated lookups

SPEC_ATTRIBUTE = "rate_limit_spec"
_STATE_ATTRIBUTE = "route_limiters"
_UNITS = {"second": 1, "minute": 60, "hour": 3600}
_SPEC = re.compile(r"([1-9][0-9]{0,5})/(second|minute|hour)")
_GROUP = "route"
_ERROR_LOG = [-math.inf]


class RouteRateLimitedError(Exception):
    """A route budget is used up (or the limiter refused closed); `retry_after` is in whole seconds."""

    def __init__(self, retry_after: int, limit: str) -> None:
        super().__init__(f"route rate limit exceeded ({limit})")
        self.retry_after = max(1, min(int(retry_after), int(MAX_RETRY_AFTER_SECONDS)))
        self.limit = limit
        self.status = HTTPStatus.TOO_MANY_REQUESTS


def parse_limit(spec: str) -> RateRule:
    """`N/second|minute|hour` as a rule; anything else raises ValueError at route registration."""
    match = _SPEC.fullmatch(spec)
    if match is None:
        message = f"invalid rate limit {spec!r}; expected 'N/second|minute|hour'"
        raise ValueError(message)
    return RateRule(int(match.group(1)), float(_UNITS[match.group(2)]))


def reset_route_limits(app: FastAPI) -> None:
    """Forget every route window of `app` (test isolation for a test that exceeds a budget on purpose)."""
    getattr(app.state, _STATE_ATTRIBUTE, {}).clear()


def rate_limit(spec: str, *, clock: Callable[[], float] = time.monotonic) -> Callable[[Request], Awaitable[None]]:
    """A dependency that admits `spec` requests per client bucket and window, else raises RouteRateLimitedError."""
    rule = parse_limit(spec)
    # Counters live on the application, so a new application (a test) starts with empty windows.
    slot = object()

    async def enforce(request: Request) -> None:
        limiters: dict[object, SlidingWindowLimiter] | None = getattr(request.app.state, _STATE_ATTRIBUTE, None)
        if limiters is None:
            limiters = {}
            setattr(request.app.state, _STATE_ATTRIBUTE, limiters)
        limiter = limiters.get(slot)
        if limiter is None:
            limiter = limiters[slot] = SlidingWindowLimiter({_GROUP: rule}, clock)
        host = request.client.host if request.client else None
        try:
            wait = limiter.check(client_bucket(host), _GROUP)
        except CapacityExhaustedError as error:
            raise RouteRateLimitedError(math.ceil(error.retry_after), spec) from None
        except Exception:
            now = clock()
            if now - _ERROR_LOG[0] >= ERROR_LOG_INTERVAL_SECONDS:
                _ERROR_LOG[0] = now
                LOG.exception("route rate limiter failed; answering 429")
            raise RouteRateLimitedError(1, spec) from None
        if wait is not None:
            raise RouteRateLimitedError(math.ceil(wait), spec)

    setattr(enforce, SPEC_ATTRIBUTE, spec)
    return enforce
