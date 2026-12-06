#!/usr/bin/env python3
#
# app/web/views/about.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""About: the running version and the update check of the manager and, for information only, of DMS. Read-only."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from app.adapters.version_declaration import SHIPPED_RELEASE
from app.container import APP_VERSION
from app.services.read_state import REASON_REFRESH_EXHAUSTED, REFRESH_LIMIT, exhausted
from app.services.update_check import Subject, UpdateResult, UpdateState
from app.web.support import Ctx, page

router = APIRouter()
BODY = "web/about_body.html"
REASON_NOT_CONFIGURED = "The update check is not running in this deployment."
REPOSITORY_URL = "https://github.com/Gill-Bates/dms-manager"


def _results(ctx: Ctx, attempt: int) -> dict[Subject, UpdateResult]:
    """Both results; a check still pending after the bounded refreshes is Unknown, never up to date."""
    service = ctx.services.update_check
    versions = {Subject.MANAGER: APP_VERSION, Subject.DMS: SHIPPED_RELEASE.version}
    found: dict[Subject, UpdateResult] = {}
    for subject in Subject:
        if service is None:
            found[subject] = UpdateResult(subject, UpdateState.UNKNOWN, versions[subject], reason=REASON_NOT_CONFIGURED)
            continue
        result = service.result(subject)
        if result.state is UpdateState.ANALYZING and exhausted(attempt):
            result = replace(result, state=UpdateState.UNKNOWN, reason=REASON_REFRESH_EXHAUSTED)
        found[subject] = result
    return found


def _checked(result: UpdateResult) -> str | None:
    if result.checked_at is None:
        return None
    return datetime.fromtimestamp(result.checked_at, UTC).strftime("%Y-%m-%d %H:%M UTC")


def _context(ctx: Ctx, attempt: int) -> dict[str, Any]:
    results = _results(ctx, attempt)
    return {
        "manager_update": results[Subject.MANAGER],
        "dms_update": results[Subject.DMS],
        "update_checked": {subject: _checked(result) for subject, result in results.items()},
        "update_pending": any(result.state is UpdateState.ANALYZING for result in results.values()),
        "update_attempt": attempt,
        "repository_url": REPOSITORY_URL,
    }


@router.get("/about")
def show(ctx: Ctx, pending: Annotated[int, Query(ge=0, le=REFRESH_LIMIT)] = 0) -> HTMLResponse:
    """``pending`` counts the bounded refreshes while the first update check runs."""
    return page(ctx, BODY, title="About", active="about", **_context(ctx, pending))
