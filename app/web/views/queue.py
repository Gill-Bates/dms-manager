#!/usr/bin/env python3
#
# app/web/views/queue.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail-queue monitoring: read-only counts of the combined queue, no entry data and no write routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.adapters.contract import QueueReadingState, QueueUnknownReason
from app.services.dms_views import QUEUE_REFRESH_SECONDS
from app.web.support import Ctx, Problem, page, read_view

router = APIRouter()
BODY = "web/queue_body.html"
PAGE_STYLES = ["/static/css/tiles.css", "/static/css/queue.css"]
PAGE_SCRIPTS = ["/static/js/queue.js"]


_UNKNOWN_REASON = "The queue could not be read."
_UNKNOWN_REASONS = {
    QueueUnknownReason.PERMISSION: "The manager is not allowed to read the mail queue.",
    QueueUnknownReason.MISSING: "The mail queue socket was not found.",
    QueueUnknownReason.UNREACHABLE: "The mail queue socket could not be reached.",
    QueueUnknownReason.TIMEOUT: "The mail queue read timed out.",
    QueueUnknownReason.PROTOCOL: "The mail queue answered in an unexpected format.",
    QueueUnknownReason.TRUNCATED: "The mail queue answer was incomplete.",
}


def _read_error(problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is this page's *Unknown*, never *Unavailable* (DMS-STATUS-002)."""
    if problem is None or problem.state != "unavailable":
        return problem
    return Problem("unknown", problem.reason, problem.status)


def _context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    queue, problem = (None, None)
    if connection.connected:
        queue, problem = read_view(lambda: ctx.services.views.queue_status(ctx.actor))
    unknown = queue is not None and queue.state is QueueReadingState.UNKNOWN
    return {
        "connection": connection,
        "queue": queue,
        "problem": _read_error(problem),
        "unknown_reason": _UNKNOWN_REASONS.get(queue.reason, _UNKNOWN_REASON) if unknown and queue else "",
        "status": None if queue is None else queue.capability,
        "queue_refresh_seconds": QUEUE_REFRESH_SECONDS,
    }


@router.get("/queue")
def show(ctx: Ctx) -> HTMLResponse:
    return page(
        ctx,
        BODY,
        title="Mail queue",
        active="queue",
        page_styles=PAGE_STYLES,
        page_scripts=PAGE_SCRIPTS,
        **_context(ctx),
    )
