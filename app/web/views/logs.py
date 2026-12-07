#!/usr/bin/env python3
#
# app/web/views/logs.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Log view: structured SMTP, IMAP, spam and security events with filters, paging and the incremental tail."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.services.dms_views import LOG_CATEGORIES, DmsUnavailableError
from app.services.log_events import KIND_OPTIONS, RANGE_OPTIONS, LogEvent, LogFilter, bound, parse
from app.services.log_tail import CURSOR_PATTERN, TailState
from app.web.support import Ctx, Problem, page, read_view, render

router = APIRouter()
BODY = "web/logs_body.html"
RESULTS = "web/logs_results.html"
TAIL_BODY = "web/logs_tail.html"
PAGE_STYLES = ["/static/css/logs.css"]
PAGE_SCRIPTS = ["/static/js/logs.js"]
PAGE_SIZE = 100
CATEGORY_LABELS = {"smtp": "SMTP", "imap": "IMAP", "spam": "Spam", "security": "Security"}
UNAVAILABLE_TEXT = "The log source is not available: no log directory is configured or the log file does not exist."
UNREADABLE_TEXT = "The log file exists but the manager cannot read it."


@dataclass(frozen=True)
class _History:
    events: list[LogEvent]
    total: int
    truncated: bool
    cursor: str
    tail_state: TailState


@dataclass(frozen=True)
class _Failed:
    reason: str


def _history(ctx: Ctx, category: str, log_filter: LogFilter) -> _History | _Failed:
    tail = ctx.services.log_tail
    # The cursor comes first, so a line appended during the history read is delivered again, never lost.
    cursor = tail.cursor(ctx.actor, category)
    state = tail.state(ctx.actor, category)
    try:
        lines, truncated = ctx.services.views.log_lines(ctx.actor, category)
    except DmsUnavailableError as error:
        return _Failed(UNAVAILABLE_TEXT if state is TailState.UNAVAILABLE else error.message or UNREADABLE_TEXT)
    now = datetime.now(UTC)
    events = [parse(category, bound(line)) for line in reversed(lines)]
    shown = [event for event in events if log_filter.matches(event, now)]
    return _History(shown, len(shown), truncated, cursor, state)


def _read_error(problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is this page's *Unknown*, never *Unavailable* (DMS-STATUS-002)."""
    if problem is None or problem.state != "unavailable":
        return problem
    return Problem("unknown", problem.reason, problem.status)


def _read(ctx: Ctx, category: str, log_filter: LogFilter) -> tuple[_History | None, Problem | None]:
    result, problem = read_view(lambda: _history(ctx, category, log_filter), ctx.services.dms_connection)
    if isinstance(result, _Failed):
        return None, Problem("unknown", result.reason, None)
    if problem is not None and problem.status is not None and problem.status.availability == "unavailable":
        if problem.status.evidence == "not_feasible":
            return None, problem
        return None, Problem("unknown", UNAVAILABLE_TEXT, problem.status)
    problem = _read_error(problem)
    if result is not None and result.tail_state in (TailState.UNAVAILABLE, TailState.UNREADABLE):
        # The history read just succeeded, so the last tick's failed state is stale; the tail reports its own.
        result = replace(result, tail_state=TailState.READABLE)
    return result, problem


class LogsQuery(BaseModel):
    category: str = Field(default="smtp", max_length=16)
    q: str = Field(default="", max_length=200)
    page: int = Field(default=1, ge=1, le=10000)
    event: str = Field(default="all", max_length=16)
    time_range: str = Field(default="all", alias="range", max_length=16)


@router.get("/logs")
def show(ctx: Ctx, query: Annotated[LogsQuery, Query()]) -> Response:
    category, page_number = query.category, query.page
    log_filter = LogFilter.of(query.q, query.event, query.time_range)
    q = log_filter.q
    chosen = category if category in LOG_CATEGORIES else "smtp"
    connection = ctx.services.dms_connection()
    history, problem = _read(ctx, chosen, log_filter) if connection.connected else (None, None)
    pages = 1 if history is None else max(1, -(-history.total // PAGE_SIZE))
    if page_number > pages:
        # A page beyond the last one would render "0 lines" next to a page count that disagrees.
        target = {"category": chosen, "q": q, "page": pages}
        target.update({"event": log_filter.kind} if log_filter.kind != "all" else {})
        target.update({"range": log_filter.range} if log_filter.range != "all" else {})
        return RedirectResponse(f"/ui/logs?{urlencode(target)}", status_code=HTTPStatus.SEE_OTHER)
    selection = {"category": chosen, "q": q, "event": log_filter.kind, "range": log_filter.range}
    start = (page_number - 1) * PAGE_SIZE
    shown = None if history is None else history.events[start : start + PAGE_SIZE]
    return page(
        ctx,
        BODY,
        title="Logs",
        active="logs",
        page_styles=PAGE_STYLES,
        page_scripts=PAGE_SCRIPTS,
        partials={"log-results": RESULTS},
        category=chosen,
        results_url=f"/ui/logs?{urlencode(selection)}",
        categories=[(name, CATEGORY_LABELS[name]) for name in LOG_CATEGORIES],
        query=q,
        event_kind=log_filter.kind,
        time_range=log_filter.range,
        event_options=KIND_OPTIONS,
        range_options=RANGE_OPTIONS,
        page_number=page_number,
        pages=pages,
        result=None if history is None else _Shown(shown or [], history.total, history.truncated),
        cursor="" if history is None else history.cursor,
        tail_state="unknown" if history is None else history.tail_state.value,
        live=history is not None and page_number == 1 and history.tail_state is TailState.READABLE,
        problem=problem,
        connection=connection,
    )


@dataclass(frozen=True)
class _Shown:
    events: list[LogEvent]
    total: int
    truncated: bool


class TailQuery(BaseModel):
    category: Literal["smtp", "imap", "spam", "security"]
    after: str = Field(pattern=CURSOR_PATTERN.pattern, max_length=40)
    q: str = Field(default="", max_length=200)
    event: str = Field(default="all", max_length=16)
    time_range: str = Field(default="all", alias="range", max_length=16)
    peek: bool = False


@router.get("/logs/tail")
def tail(ctx: Ctx, query: Annotated[TailQuery, Query()]) -> HTMLResponse:
    """Events after a cursor for the live tail; the same masked, parsed and filtered events as the page."""
    log_filter = LogFilter.of(query.q, query.event, query.time_range)
    batch = ctx.services.log_tail.since(ctx.actor, query.category, query.after, log_filter, peek=query.peek)
    return render(
        ctx,
        TAIL_BODY,
        {
            "events": () if query.peek else tuple(reversed(batch.entries)),
            "cursor": batch.cursor,
            "reset": batch.reset,
            "more": batch.more,
            "state": batch.state.value,
            "count": batch.count,
        },
    )
