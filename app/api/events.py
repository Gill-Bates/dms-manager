#!/usr/bin/env python3
#
# app/api/events.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Authenticated Server-Sent Events channel of the Web_GUI (``/ui/events``, Requirement 22.3 to 22.5).

The stream carries invalidation hints only; the browser reloads through the existing HTMX and API
endpoints. It authenticates with the session cookie, re-checks the session on a schedule without
renewing it, and ends when the application shuts down.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app.api.v1.deps import NOT_AUTHENTICATED, client_ip
from app.auth.cookies import SESSION_COOKIE
from app.middleware.route_limit import rate_limit

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/ui/events", tags=["events"], include_in_schema=False)

HEARTBEAT_SECONDS = 15.0
SESSION_RECHECK_SECONDS = 10.0
RECONNECT_HINT_MS = 3000
QUEUE_LIMIT = 100
# Process-wide cap of open streams; a stream start is also budgeted per client (fetchly routes/events.py).
MAX_OPEN_STREAMS = 200
STREAM_START_LIMIT = "30/minute"
REFUSAL_LOG_INTERVAL_SECONDS = 60.0
# Hints that only sessions with an extra permission may receive; the frame itself carries no content.
RESTRICTED_EVENTS = frozenset({"logs.changed", "onboarding.activation"})
_HEADERS = {
    "Cache-Control": "no-store",
    # Reverse proxies must not buffer the stream, otherwise heartbeats never arrive.
    "X-Accel-Buffering": "no",
}


@dataclass(frozen=True)
class LiveEvent:
    """An invalidation hint; publishers must put identifiers only into ``data``, never content (not enforced here)."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)


class Subscription:
    """One open stream; a full queue is replaced by a single resync hint instead of growing."""

    def __init__(self, bus: EventBus, loop: asyncio.AbstractEventLoop) -> None:
        self._bus = bus
        self._loop = loop
        self._items: deque[LiveEvent] = deque()
        self._wakeup = asyncio.Event()
        self._closed = False

    def deliver(self, event: LiveEvent) -> None:
        """Queue an event from any thread."""
        with contextlib.suppress(RuntimeError):  # the loop of this stream is already gone
            self._loop.call_soon_threadsafe(self._push, event)

    def end(self) -> None:
        """Finish the stream from any thread."""
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._end)

    def _push(self, event: LiveEvent) -> None:
        if self._closed:
            return
        if len(self._items) >= QUEUE_LIMIT:
            _log.debug("event queue full; replaced by a resync hint dropped=%d", len(self._items))
            self._items.clear()
            event = LiveEvent("system.resync")
        self._items.append(event)
        self._wakeup.set()

    def _end(self) -> None:
        self._closed = True
        self._wakeup.set()

    async def next(self, seconds: float) -> LiveEvent | None:
        """The next event, ``None`` after ``seconds``; ``StopAsyncIteration`` once the bus closed."""
        if not self._items and not self._closed:
            self._wakeup.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wakeup.wait(), seconds)
        if self._items:
            return self._items.popleft()
        if self._closed:
            raise StopAsyncIteration
        return None

    def close(self) -> None:
        self._closed = True
        self._bus.discard(self)


class EventBus:
    """In-process fan-out; ``publish`` may be called from any thread."""

    def __init__(self, max_streams: int = MAX_OPEN_STREAMS) -> None:
        self._subscriptions: set[Subscription] = set()
        self._max_streams = max_streams
        self._closed = False
        self._lock = threading.Lock()
        self._last_full_log = -REFUSAL_LOG_INTERVAL_SECONDS

    def subscribe(self) -> Subscription | None:
        """A subscription bound to the running loop; ``None`` after ``close`` or at the open-stream cap."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._closed:
                return None
            full = len(self._subscriptions) >= self._max_streams
            now = time.monotonic()
            announce = full and now - self._last_full_log >= REFUSAL_LOG_INTERVAL_SECONDS
            if announce:
                self._last_full_log = now
            if not full:
                subscription = Subscription(self, loop)
                self._subscriptions.add(subscription)
                count = len(self._subscriptions)
        if full:
            if announce:
                _log.warning("event stream refused; open stream cap reached cap=%d", self._max_streams)
            return None
        _log.debug("event stream subscribed subscribers=%d", count)
        return subscription

    def __len__(self) -> int:
        with self._lock:
            return len(self._subscriptions)

    def discard(self, subscription: Subscription) -> None:
        with self._lock:
            present = subscription in self._subscriptions
            self._subscriptions.discard(subscription)
            count = len(self._subscriptions)
        if present:
            _log.debug("event stream unsubscribed subscribers=%d", count)

    def publish(self, event: LiveEvent) -> None:
        with self._lock:
            subscriptions = tuple(self._subscriptions)
        _log.debug("event published type=%s subscribers=%d", event.type, len(subscriptions))
        for subscription in subscriptions:
            subscription.deliver(event)

    def close(self) -> None:
        """End every open stream so the server can shut down."""
        with self._lock:
            self._closed = True
            subscriptions = tuple(self._subscriptions)
            self._subscriptions.clear()
        _log.info("event channel closed; ending %d open streams", len(subscriptions))
        for subscription in subscriptions:
            subscription.end()


def format_frame(event_type: str, data: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


@dataclass(frozen=True)
class StreamTiming:
    heartbeat_seconds: float = HEARTBEAT_SECONDS
    recheck_seconds: float = SESSION_RECHECK_SECONDS
    clock: Callable[[], float] = time.monotonic


async def stream_frames(
    subscription: Subscription,
    session_valid: Callable[[], Awaitable[bool]],
    *,
    version: str,
    timing: StreamTiming | None = None,
    audiences: Mapping[str, Callable[[], Awaitable[bool]]] | None = None,
) -> AsyncIterator[str]:
    """Yield frames until the bus closes, the client leaves or the session is no longer valid.

    Each ``audiences`` predicate says whether the session may receive that event type; predicates run at the
    start and at every session re-check, and missing or failing predicates withhold their hints.
    """
    timing = timing or StreamTiming()
    clock = timing.clock
    heartbeat_seconds = timing.heartbeat_seconds
    recheck_seconds = timing.recheck_seconds

    def heartbeat() -> str:
        return format_frame("system.heartbeat", {"ts": int(time.time()), "version": version})

    async def restricted_allowed() -> dict[str, bool]:
        allowed: dict[str, bool] = {}
        for event_type, audience in (audiences or {}).items():
            try:
                allowed[event_type] = await audience()
            except OSError, RuntimeError, sqlite3.Error:
                _log.warning("SSE audience check failed; withholding %s", event_type, exc_info=True)
                allowed[event_type] = False
        return allowed

    reason = "client left"
    _log.debug("event stream started")
    try:
        yield f"retry: {RECONNECT_HINT_MS}\n\n" + heartbeat()
        last_sent = last_check = clock()
        restricted = await restricted_allowed()
        while True:
            wait = min(last_sent + heartbeat_seconds, last_check + recheck_seconds) - clock()
            try:
                event = await subscription.next(max(wait, 0.0))
            except StopAsyncIteration:
                reason = "event channel closed"
                return
            now = clock()
            if now - last_check >= recheck_seconds:
                last_check = now
                try:
                    valid = await session_valid()
                except OSError, RuntimeError, sqlite3.Error:
                    _log.warning("SSE session re-check failed; closing stream", exc_info=True)
                    valid = False
                if not valid:
                    reason = "session no longer valid"
                    yield format_frame("system.auth-lost", {})
                    return
                restricted = await restricted_allowed()
            if event is not None and event.type in RESTRICTED_EVENTS and not restricted.get(event.type, False):
                continue
            if event is not None:
                last_sent = now
                yield format_frame(event.type, event.data)
            elif now - last_sent >= heartbeat_seconds:
                last_sent = now
                yield heartbeat()
    finally:
        _log.debug("event stream ended reason=%s", reason)
        subscription.close()


def _answer(status: HTTPStatus, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail}, headers=_HEADERS)


def _identity(request: Request) -> tuple[int, str] | None:
    """(user id, role) of the session cookie; the check does not renew the session."""
    services = request.app.state.services
    principal = services.auth.authenticate_session(request.cookies.get(SESSION_COOKIE), source_ip=client_ip(request))
    if principal is None or principal.user_id is None or principal.must_change_password:
        return None
    return principal.user_id, principal.role.value


def _may_read_logs(request: Request) -> bool:
    """The permission of the Logs page for the session of this stream."""
    services = request.app.state.services
    principal = services.auth.authenticate_session(request.cookies.get(SESSION_COOKIE), source_ip=client_ip(request))
    return principal is not None and services.log_tail.can_read(principal.actor)


def _may_follow_activation(request: Request) -> bool:
    """The setup-progress permissions for this session; the activation service owns the rule."""
    services = request.app.state.services
    principal = services.auth.authenticate_session(request.cookies.get(SESSION_COOKIE), source_ip=client_ip(request))
    activation = services.activation
    return principal is not None and activation is not None and activation.may_follow(principal.actor)


class _SubscribedStream(StreamingResponse):
    """Closes the subscription however the response ends, even when the frame generator never started."""

    def __init__(self, subscription: Subscription, content: AsyncIterator[str], **kwargs: Any) -> None:
        super().__init__(content, **kwargs)
        self._subscription = subscription

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._subscription.close()


@router.get("", response_model=None, dependencies=[Depends(rate_limit(STREAM_START_LIMIT))])
async def events(request: Request) -> StreamingResponse | JSONResponse:
    """Open the event stream for the signed-in session."""
    identity = await run_in_threadpool(_identity, request)
    if identity is None:
        _log.debug("event stream refused reason=not authenticated")
        return _answer(HTTPStatus.UNAUTHORIZED, NOT_AUTHENTICATED)
    bus: EventBus | None = getattr(request.app.state, "event_bus", None)
    subscription = bus.subscribe() if bus is not None else None
    if subscription is None:
        _log.debug("event stream refused reason=event channel unavailable")
        response = _answer(HTTPStatus.SERVICE_UNAVAILABLE, "The event channel is unavailable.")
        response.headers["Retry-After"] = "10"
        return response

    async def session_valid() -> bool:
        return await run_in_threadpool(_identity, request) == identity

    async def logs_audience() -> bool:
        return await run_in_threadpool(_may_read_logs, request)

    async def activation_audience() -> bool:
        return await run_in_threadpool(_may_follow_activation, request)

    return _SubscribedStream(
        subscription,
        stream_frames(
            subscription,
            session_valid,
            version=request.app.version,
            audiences={"logs.changed": logs_audience, "onboarding.activation": activation_audience},
        ),
        media_type="text/event-stream",
        headers=_HEADERS,
    )


@router.get("/session")
async def session_state(request: Request) -> JSONResponse:
    """Cheap probe for the client after the stream dropped: 401 means sign in again."""
    if await run_in_threadpool(_identity, request) is None:
        return _answer(HTTPStatus.UNAUTHORIZED, NOT_AUTHENTICATED)
    return JSONResponse(content={"ok": True}, headers=_HEADERS)
