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

from app.services.dms_views import QUEUE_REFRESH_SECONDS
from app.web.support import Ctx, page, read_view

router = APIRouter()
BODY = "web/queue_body.html"
PAGE_STYLES = ["/static/css/tiles.css", "/static/css/queue.css"]
PAGE_SCRIPTS = ["/static/js/queue.js"]


def _context(ctx: Ctx) -> dict[str, Any]:
    queue, problem = read_view(lambda: ctx.services.views.queue_status(ctx.actor))
    return {
        "queue": queue,
        "problem": problem,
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
