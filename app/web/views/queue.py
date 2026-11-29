#!/usr/bin/env python3
#
# app/web/views/queue.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail-queue view; deleting entries asks for a confirmation that names the number of messages (Requirement 20.4)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.web.support import Ctx, attempt, form_values, fragment, page, read_view

router = APIRouter()
BODY = "web/queue_body.html"
_ENTRY_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")
MAX_SELECTION = 100


def _context(ctx: Ctx) -> dict[str, Any]:
    view, problem = read_view(lambda: ctx.services.views.queue(ctx.actor))
    return {
        "entries": [] if view is None else list(view.data),
        "problem": problem,
        "status": None if view is None else view.status,
    }


def _selection(values: dict[str, list[str]]) -> list[str]:
    chosen = list(dict.fromkeys(values.get("entry", [])))
    if not chosen or len(chosen) > MAX_SELECTION or not all(_ENTRY_ID.match(entry) for entry in chosen):
        message = f"Select between 1 and {MAX_SELECTION} valid queue IDs."
        raise ValueError(message)
    return chosen


@router.get("/queue")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Mail queue", active="queue", **_context(ctx))


@router.post("/queue/confirm-delete")
async def confirm_delete(request: Request, ctx: Ctx) -> HTMLResponse:
    """Step one: the dialog names how many messages will be deleted; nothing is executed yet."""
    values = await form_values(request)
    chosen: list[str] = []

    def work() -> str:
        chosen.extend(_selection(values))
        return ""

    notice = attempt(work, "Auswahl")
    if notice.kind == "error":
        return fragment(ctx, BODY, notice, **_context(ctx))
    return fragment(ctx, BODY, None, delete_entries=chosen, **_context(ctx))


@router.post("/queue/delete")
async def delete(request: Request, ctx: Ctx) -> HTMLResponse:
    values = await form_values(request)

    def work() -> str:
        chosen = _selection(values)
        ctx.services.views.delete_queue_entries(ctx.actor, chosen)
        return f"{len(chosen)} messages were deleted."

    return fragment(ctx, BODY, attempt(work, "Queue"), **_context(ctx))
