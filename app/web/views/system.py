#!/usr/bin/env python3
#
# app/web/views/system.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""System view and "System → Services": the service switches, their states and their staging (Requirement 11, 32.8)."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse

from app.adapters.contract import ServiceObservation
from app.api.v1.deps import get_mail_server
from app.container import APP_VERSION
from app.middleware.route_limit import RATE_LIMIT_CRITICAL, RATE_LIMIT_HEAVY, rate_limit
from app.services.dms_backup import coverage as backup_coverage
from app.services.dms_views import ServiceRuntime
from app.services.read_state import BADGE_KEY_PENDING, REFRESH_LIMIT, exhausted
from app.services.staging import CONFLICT_OVERLAP
from app.web.support import (
    Ctx,
    FormValues,
    Notice,
    Problem,
    as_toast,
    attempt,
    first,
    fragment,
    page,
    raw_value,
    read_view,
)
from app.web.views.changes import CONFLICT_KIND_LABEL

router = APIRouter()
BODY = "web/system_body.html"
SERVICES_BODY = "web/services_body.html"
RESOURCE_REASON = "Resource usage is not supported by the current DMS Manager adapter."


def _read_error(problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is this page's *Unknown*, never *Unavailable* (DMS-STATUS-002)."""
    if problem is None or problem.state != "unavailable":
        return problem
    return Problem("unknown", problem.reason, problem.status)


def _pending_services(ctx: Ctx, states: Any, attempt: int) -> frozenset[str]:
    """Services whose first background check is still running; none once the bounded refresh is used up."""
    if states is None or exhausted(attempt) or not ctx.services.dashboard.service_status_pending():
        return frozenset()
    return frozenset(item.service for item in states.data if item.observation is ServiceObservation.UNAVAILABLE)


def _context(ctx: Ctx, attempt: int = 0) -> dict[str, Any]:
    services = ctx.services
    connection = services.dms_connection()
    detection = None
    if ctx.access.view:
        detection = services.detector.current()
    states, problem = None, None
    if connection.connected:
        states, problem = read_view(lambda: services.views.service_status(ctx.actor), services.dms_connection)
        problem = _read_error(problem)
    return {
        "connection": connection,
        "app_version": APP_VERSION,
        "detection": detection,
        "detection_pending": detection is not None and services.detector.pending,
        "service_states": {} if states is None else {item.service: item.state for item in states.data},
        "services_pending": _pending_services(ctx, states, attempt),
        "services_attempt": attempt,
        "services_status": None if states is None else states.status,
        "problem": problem,
        "backup_configured": services.backup.configured,
        "backup_coverage": backup_coverage(),
        "resource_reason": RESOURCE_REASON,
    }


@router.get("/system")
def show(ctx: Ctx, pending: Annotated[int, Query(ge=0, le=REFRESH_LIMIT)] = 0) -> HTMLResponse:
    """``pending`` counts the bounded refreshes while the first service check runs."""
    return page(ctx, BODY, title="System", active="system", **_context(ctx, pending))


# SMTP and Submission have no switch; the probe reports them, so the page lists them ahead of the switches.
_PROBED_ONLY = (
    ("smtp", "Mail delivery from other servers on port 25."),
    ("submission", "Mail submission from clients on port 587."),
)
_COUNTED_BADGES = ("active", "inactive", "unknown")


def _services_context(ctx: Ctx) -> dict[str, Any]:
    """The service table from one runtime read and the switch profile; every part that cannot be read stays unknown."""
    connection = ctx.services.dms_connection()
    profile = None
    profile_problem = None
    runtime, runtime_problem = (None, None)
    if ctx.access.view and connection.connected:
        mail_server = get_mail_server(ctx.request, ctx.services)
        profile, profile_problem = read_view(
            lambda: mail_server.service_profile.profile(ctx.actor), ctx.services.dms_connection
        )
        runtime, runtime_problem = read_view(
            lambda: ctx.services.views.service_runtime(ctx.actor), ctx.services.dms_connection
        )
        profile_problem = _read_error(profile_problem)
    if runtime is None:
        runtime = ServiceRuntime({}, None if runtime_problem is None else runtime_problem.reason)
    entries = [] if profile is None else profile.entries
    rows = [
        {"name": name, "description": text, "entry": None, "runtime": runtime.row(name)} for name, text in _PROBED_ONLY
    ]
    rows += [
        {"name": item.name, "description": item.description, "entry": item, "runtime": runtime.row(item.name)}
        for item in entries
    ]
    counts = Counter(row["runtime"].badge for row in rows)
    return {
        "connection": connection,
        "entries": entries,
        "service_rows": rows,
        "service_counts": {badge: counts[badge] for badge in (*_COUNTED_BADGES, BADGE_KEY_PENDING)},
        "profile_problem": profile_problem,
        "conflict_label": CONFLICT_KIND_LABEL[CONFLICT_OVERLAP],
    }


@router.get("/system/services")
def show_services(ctx: Ctx) -> HTMLResponse:
    return page(ctx, SERVICES_BODY, title="System → Services", active="services", **_services_context(ctx))


@router.post("/system/backup", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def create_backup(ctx: Ctx) -> HTMLResponse:
    """The encrypted, verified Management_Backup; it holds no DMS data."""

    def work() -> str:
        result = ctx.services.backup.create(ctx.actor)
        return f"Management backup {result.path.name} created and verified (SHA-256 {result.sha256[:12]}…)."

    notice = attempt(work, "Backup")
    return fragment(ctx, BODY, notice, toast=as_toast(notice), **_context(ctx))


@router.post("/system/backup/restore", dependencies=[Depends(rate_limit(RATE_LIMIT_CRITICAL))])
def restore_backup(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Restores the named Management_Backup after the explicit confirmation; a safety backup is taken first."""
    file = first(values, "file")
    reauth_password = raw_value(values, "reauth_password") or None
    partial_result: list[str] = []

    def work() -> str:
        protocol = ctx.services.backup.restore(ctx.principal, file, confirmed=True, reauth_password=reauth_password)
        if protocol.result != "restored":
            message = "Management data was restored, but the metrics data was not. All sessions ended; sign in again."
            partial_result.append(message)
            return message
        return (
            f"Management backup {protocol.backup} restored "
            f"(result {protocol.result}, safety backup {protocol.safety_backup}); all sessions ended, sign in again."
        )

    notice = attempt(work, "Restore")
    if partial_result and notice.kind == "success":
        notice = Notice("warning", "Restore incomplete", partial_result[0])
    return fragment(ctx, BODY, notice, toast=as_toast(notice), **_context(ctx))
