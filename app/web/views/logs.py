#!/usr/bin/env python3
#
# app/web/views/logs.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Log view: SMTP, IMAP, spam and security logs with search, paging and detail (Requirement 32.7, 21)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from app.services.dms_views import LOG_CATEGORIES
from app.web.support import Ctx, page, read_view

router = APIRouter()
BODY = "web/logs_body.html"
PAGE_SIZE = 100
CATEGORY_LABELS = {"smtp": "SMTP", "imap": "IMAP", "spam": "Spam", "security": "Security"}


@router.get("/logs")
def show(
    ctx: Ctx,
    category: Annotated[str, Query(max_length=16)] = "smtp",
    q: Annotated[str, Query(max_length=200)] = "",
    page_number: Annotated[int, Query(alias="page", ge=1, le=10000)] = 1,
) -> HTMLResponse:
    chosen = category if category in LOG_CATEGORIES else "smtp"
    result, problem = read_view(
        lambda: ctx.services.views.logs(ctx.actor, chosen, page=page_number, page_size=PAGE_SIZE, contains=q or None)
    )
    status, _ = read_view(lambda: ctx.services.views.logs_status(ctx.actor))
    pages = 1 if result is None else max(1, -(-result.total // PAGE_SIZE))
    return page(
        ctx,
        BODY,
        title="Logs",
        active="logs",
        category=chosen,
        categories=[(name, CATEGORY_LABELS[name]) for name in LOG_CATEGORIES],
        query=q,
        page_number=page_number,
        first_line=(page_number - 1) * PAGE_SIZE,
        pages=pages,
        result=result,
        problem=problem,
        status=status,
    )
