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

from app.web.support import Ctx, page, read_view

router = APIRouter()
BODY = "web/queue_body.html"
PAGE_STYLES = ["/static/css/queue.css"]


def _context(ctx: Ctx) -> dict[str, Any]:
    queue, problem = read_view(lambda: ctx.services.views.queue_status(ctx.actor))
    return {"queue": queue, "problem": problem, "status": None if queue is None else queue.capability}


@router.get("/queue")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Mail queue", active="queue", page_styles=PAGE_STYLES, **_context(ctx))
