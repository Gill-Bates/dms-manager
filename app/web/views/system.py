#!/usr/bin/env python3
#
# app/web/views/system.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""System view and "System → Services": the service switches, their states and their staging (Requirement 11, 32.8)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.api.v1.deps import get_mail_server
from app.container import APP_VERSION
from app.services.dms_backup import coverage as backup_coverage
from app.services.staging import CONFLICT_OVERLAP
from app.web.support import (
    Ctx,
    FormValues,
    Notice,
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


def _context(ctx: Ctx) -> dict[str, Any]:
    services = ctx.services
    detection = None
    if ctx.access.view:
        detection = services.detector.current()
    states, problem = read_view(lambda: services.views.service_status(ctx.actor))
    return {
        "app_version": APP_VERSION,
        "detection": detection,
        "service_states": {} if states is None else {item.service: item.state for item in states.data},
        "services_status": None if states is None else states.status,
        "problem": problem,
        "backup_configured": services.backup.configured,
        "backup_coverage": backup_coverage(),
        "resource_reason": RESOURCE_REASON,
    }


@router.get("/system")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="System", active="system", **_context(ctx))


def _services_context(ctx: Ctx) -> dict[str, Any]:
    """The service profile with the running state of the probe; every part that cannot be read stays unknown."""
    context = _context(ctx)
    profile = None
    profile_problem = None
    if ctx.access.view:
        mail_server = get_mail_server(ctx.request, ctx.services)
        profile, profile_problem = read_view(lambda: mail_server.service_profile.profile(ctx.actor))
    return {
        **context,
        "entries": [] if profile is None else profile.entries,
        "profile_problem": profile_problem,
        "conflict_label": CONFLICT_KIND_LABEL[CONFLICT_OVERLAP],
    }


@router.get("/system/services")
def show_services(ctx: Ctx) -> HTMLResponse:
    return page(ctx, SERVICES_BODY, title="System → Services", active="services", **_services_context(ctx))


@router.post("/system/backup")
def create_backup(ctx: Ctx) -> HTMLResponse:
    """The encrypted, verified Management_Backup; it holds no DMS data."""

    def work() -> str:
        result = ctx.services.backup.create(ctx.actor)
        return f"Management backup {result.path.name} created and verified (SHA-256 {result.sha256[:12]}…)."

    notice = attempt(work, "Backup")
    return fragment(ctx, BODY, notice, toast=as_toast(notice), **_context(ctx))


@router.post("/system/backup/restore")
def restore_backup(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Restores the named Management_Backup after the explicit confirmation; a safety backup is taken first."""
    file = first(values, "file")
    reauth_password = raw_value(values, "reauth_password") or None
    partial_result: list[str] = []

    def work() -> str:
        protocol = ctx.services.backup.restore(ctx.principal, file, confirmed=True, reauth_password=reauth_password)
        if protocol.result != "restored":
            message = (
                f"Management backup {protocol.backup} restored only in part (result {protocol.result}, "
                f"safety backup {protocol.safety_backup}): {'; '.join(protocol.notes)}. "
                "All sessions ended, sign in again."
            )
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
