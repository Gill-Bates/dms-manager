#!/usr/bin/env python3
#
# app/services/log_tail.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One shared tail of the mail logs for all browser tabs: bounded buffers of masked, parsed events with a cursor."""

from __future__ import annotations

import re
import secrets
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import LogSourceState, LogTail, OperationStatus, Role
from app.schemas.capabilities import Capability
from app.services.dms_views import LOG_CATEGORIES, DmsViewService
from app.services.log_events import LogEvent, LogFilter, parse, prepare, skipped_marker
from app.services.ports import Actor

LOG_TAIL_SECONDS = 2.0
BUFFER_ENTRIES = 1000
READ_LINES = 500
FETCH_LIMIT = 200
EVENT_NAME = "logs.changed"
CURSOR_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9]{1,15}$")


class TailState(StrEnum):
    UNKNOWN = "unknown"
    READABLE = "readable"
    UNAVAILABLE = "unavailable"
    UNREADABLE = "unreadable"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class TailBatch:
    """New events oldest first; ``cursor`` is where the next request continues."""

    entries: tuple[LogEvent, ...]
    cursor: str
    reset: bool
    more: bool
    state: TailState
    count: int


@dataclass
class _Category:
    entries: deque[tuple[int, LogEvent]]
    seq: int = 0
    position: str | None = None
    state: TailState = TailState.UNKNOWN


class LogTailService:
    """Reads appended log bytes once per tick for every tab; requests only read the in-memory buffers."""

    def __init__(
        self,
        adapter: DmsAdapter,
        views: DmsViewService,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._adapter = adapter
        self._views = views
        self._clock = clock
        self._epoch = secrets.token_hex(4)
        self._lock = threading.Lock()
        self._categories = {name: _Category(deque(maxlen=BUFFER_ENTRIES)) for name in LOG_CATEGORIES}

    def observe(self) -> tuple[str, ...]:
        """One tick for all tabs: read what was appended; one hint when entries or states changed."""
        unavailable = self._views.capability_status(Capability.LOG_ACCESS).availability == "unavailable"
        changed = False
        for name in LOG_CATEGORIES:
            changed |= self._observe_category(name, unavailable)
        return (EVENT_NAME,) if changed else ()

    def can_read(self, actor: Actor) -> bool:
        """Whether the actor may see log events; the same check as the Logs page."""
        try:
            self._views.require_log_reader(actor)
        except PermissionError:
            return False
        return True

    def cursor(self, actor: Actor, category: str) -> str:
        self._views.require_log_reader(actor)
        with self._lock:
            return self._cursor(self._categories[category].seq)

    def state(self, actor: Actor, category: str) -> TailState:
        self._views.require_log_reader(actor)
        with self._lock:
            return self._categories[category].state

    def since(
        self, actor: Actor, category: str, cursor: str, log_filter: LogFilter, *, peek: bool = False
    ) -> TailBatch:
        """Matching events after ``cursor``; a cursor the buffer cannot continue gets a reset instead of a gap."""
        self._views.require_log_reader(actor)
        now = self._clock()
        with self._lock:
            current = self._categories[category]
            seq = self._parse_cursor(cursor, current)
            if seq is None:
                return TailBatch((), self._cursor(current.seq), True, False, current.state, 0)
            fresh = [(number, event) for number, event in current.entries if number > seq]
            matching = [(number, event) for number, event in fresh if log_filter.matches(event, now)]
            if peek:
                return TailBatch((), self._cursor(seq), False, False, current.state, len(matching))
            taken = matching[:FETCH_LIMIT]
            more = len(matching) > FETCH_LIMIT
            last = taken[-1][0] if more else current.seq
            return TailBatch(
                tuple(event for _n, event in taken), self._cursor(last), False, more, current.state, len(taken)
            )

    def _cursor(self, seq: int) -> str:
        return f"{self._epoch}-{seq}"

    def _parse_cursor(self, cursor: str, current: _Category) -> int | None:
        if not CURSOR_PATTERN.fullmatch(cursor):
            return None
        epoch, _, number = cursor.partition("-")
        seq = int(number)
        oldest = current.entries[0][0] if current.entries else current.seq + 1
        if epoch != self._epoch or seq > current.seq or seq < oldest - 1:
            return None
        return seq

    def _observe_category(self, category: str, unavailable: bool) -> bool:
        with self._lock:
            position = self._categories[category].position
        if unavailable:
            return self._store(category, TailState.UNAVAILABLE, None)
        parameters: dict[str, object] = {"category": category, "max_lines": READ_LINES}
        if position is not None:
            parameters["position"] = position
        result = self._adapter.run_operation(
            OperationCall(operation="read-log-tail", parameters=parameters, role=Role.OPERATOR)
        )
        if result.status is OperationStatus.UNSUPPORTED:
            return self._store(category, TailState.UNSUPPORTED, None)
        if result.status is not OperationStatus.SUCCEEDED or not isinstance(result.data, LogTail):
            return self._store(category, TailState.UNREADABLE, None)
        return self._store(category, _SOURCE_STATES[result.data.source], result.data)

    def _store(self, category: str, state: TailState, tail: LogTail | None) -> bool:
        now = self._clock()
        events = [] if tail is None else [parse(category, prepare(line)) for line in tail.lines]
        with self._lock:
            current = self._categories[category]
            changed = current.state is not state
            current.state = state
            if tail is None:
                return changed
            if tail.position is not None:
                had_position, current.position = current.position is not None, tail.position
            else:
                had_position = current.position is not None
            if tail.gap and had_position:
                events.insert(0, skipped_marker(category, current.seq + 1, now))
            for event in events:
                current.seq += 1
                current.entries.append((current.seq, event))
            return changed or bool(events)


_SOURCE_STATES = {
    LogSourceState.READABLE: TailState.READABLE,
    LogSourceState.MISSING: TailState.UNAVAILABLE,
    LogSourceState.UNREADABLE: TailState.UNREADABLE,
}
