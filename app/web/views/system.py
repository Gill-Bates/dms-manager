#!/usr/bin/env python3
#
# app/web/views/system.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""System page: the Overview and Services tabs, plus the backup actions of the Administration page (Requirement 11)."""

from __future__ import annotations

import io
from collections import Counter
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from app.adapters.contract import ServiceObservation
from app.api.v1.deps import get_mail_server
from app.container import APP_VERSION
from app.middleware.route_limit import RATE_LIMIT_CRITICAL, RATE_LIMIT_DEFAULT, RATE_LIMIT_HEAVY, rate_limit
from app.services.dms_backup import coverage as backup_coverage
from app.services.dms_views import ServiceRuntime
from app.services.read_state import BADGE_KEY_PENDING, REFRESH_LIMIT, exhausted
from app.services.readiness import ConnectionState
from app.services.service_profile import SRS_KEY, ServiceAccess
from app.services.staging import CONFLICT_OVERLAP
from app.web.multipart import read_upload
from app.web.setting_labels import service_name
from app.web.settings_area import AreaTile, stage_area
from app.web.support import (
    Ctx,
    FormValues,
    Notice,
    as_toast,
    attempt,
    connected_read_error,
    first,
    fragment,
    page,
    raw_value,
    read_view,
)
from app.web.views.administration import context
from app.web.views.changes import CONFLICT_KIND_LABEL
from app.web.views.mailboxes import require_connected

router = APIRouter()
BODY = "web/system_body.html"
ADMIN_BODY = "web/administration_body.html"
RESOURCE_REASON = "Resource usage is not supported by the current DMS Manager adapter."
GUI_RESTORE_UPLOAD_PATH = "/ui/system/backup/restore-upload"
# Tab id, label and icon; the first is the default for a missing or unknown ``tab`` value.
TABS = (("overview", "Overview", "dashboard"), ("services", "Services", "dns"))


def _pending_services(ctx: Ctx, states: Any, attempt: int) -> frozenset[str]:
    """Services whose first background check is still running; none once the bounded refresh is used up."""
    if states is None or exhausted(attempt) or not ctx.services.dashboard.service_status_pending():
        return frozenset()
    return frozenset(item.service for item in states.data if item.observation is ServiceObservation.UNAVAILABLE)


def _overview_context(ctx: Ctx, attempt: int = 0) -> dict[str, Any]:
    services = ctx.services
    connection = services.dms_connection()
    detection = None
    if ctx.access.view:
        detection = services.detector.current()
    states, problem = None, None
    if connection.connected:
        states, problem = read_view(lambda: services.views.service_status(ctx.actor), services.dms_connection)
        problem = connected_read_error(problem)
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
        "backup_coverage": backup_coverage(),
        "resource_reason": RESOURCE_REASON,
    }


# SMTP and Submission have no switch; the probe reports them, so the page lists them ahead of the switches.
_PROBED_ONLY = ("smtp", "submission")
_COUNTED_BADGES = ("active", "inactive", "unknown")
_SWITCH_LABELS = {SRS_KEY: "SRS (sender rewriting)"}


def _switch_label(key: str) -> str:
    return _SWITCH_LABELS.get(key) or service_name(key) or key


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
        profile_problem = connected_read_error(profile_problem)
    if runtime is None:
        runtime = ServiceRuntime({}, None if runtime_problem is None else runtime_problem.reason)
    entries = [] if profile is None else profile.entries
    rows = [{"name": name, "entry": None, "runtime": runtime.row(name)} for name in _PROBED_ONLY]
    for item in entries:
        access = mail_server.service_profile.access(item.key)
        rows.append(
            {
                "name": item.name,
                "label": _switch_label(item.key),
                "entry": item,
                "runtime": runtime.row(item.name),
                "switch_reason": access[2] if access else None,
            }
        )
    counts = Counter(row["runtime"].badge for row in rows)
    return {
        "connection": connection,
        "entries": entries,
        "service_rows": rows,
        "service_counts": {badge: counts[badge] for badge in (*_COUNTED_BADGES, BADGE_KEY_PENDING)},
        "profile_problem": profile_problem,
        "conflict_label": CONFLICT_KIND_LABEL[CONFLICT_OVERLAP],
    }


def _require_changeable_service(ctx: Ctx, key: str) -> str:
    """The display name of a service switch that may be staged here; any other key is refused."""
    known = get_mail_server(ctx.request, ctx.services).service_profile.access(key)
    if known is None:
        message = "Unknown service."
        raise ValueError(message)
    _, access, reason = known
    name = _switch_label(key)
    if access is not ServiceAccess.CHANGEABLE:
        message = f"{name} cannot be changed here: {reason}"
        raise ValueError(message)
    return name


def _switch_tiles(ctx: Ctx) -> list[AreaTile]:
    """One tile per changeable service switch as the Services table rendered it."""
    mail_server = get_mail_server(ctx.request, ctx.services)
    profile = mail_server.service_profile.profile(ctx.actor)
    tiles = []
    for entry in profile.entries:
        if entry.access is not ServiceAccess.CHANGEABLE:
            continue
        selected = entry.staged if entry.staged is not None else entry.control_value
        tiles.append(
            AreaTile(
                key=entry.key,
                label=_switch_label(entry.key),
                current=selected is True,
                check=lambda key=entry.key: _require_changeable_service(ctx, key),
            )
        )
    return tiles


def _tab_id(value: str) -> str:
    return value if value in {tab for tab, _label, _icon in TABS} else TABS[0][0]


def _page_context(ctx: Ctx, tab: str, attempt: int = 0) -> dict[str, Any]:
    """Only the selected tab is read; the server renders its panel, so the page works without JavaScript."""
    data = _services_context(ctx) if tab == "services" else _overview_context(ctx, attempt)
    connection = ctx.services.dms_connection()
    return {
        "tab": tab,
        "system_tabs": TABS,
        "connection": connection,
        "connection_refresh": connection.state is ConnectionState.PENDING and not exhausted(attempt),
        "connection_attempt": attempt,
        **data,
    }


_TAB_LABEL = {tab: label for tab, label, _icon in TABS}


def _title(tab: str) -> str:
    return "System" if tab == TABS[0][0] else f"System → {_TAB_LABEL[tab]}"


@router.get("/system")
def show(ctx: Ctx, tab: str = TABS[0][0], pending: Annotated[int, Query(ge=0, le=REFRESH_LIMIT)] = 0) -> HTMLResponse:
    """``tab`` names the panel; ``pending`` counts the bounded refreshes while the first service check runs."""
    selected = _tab_id(tab)
    active = "services" if selected == "services" else "system"
    return page(ctx, BODY, title=_title(selected), active=active, **_page_context(ctx, selected, pending))


@router.post("/system/services", dependencies=[Depends(rate_limit(RATE_LIMIT_DEFAULT))])
def stage_services(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Stages the posted service switches; a key the profile does not mark changeable is not offered a tile."""
    tiles: list[AreaTile] = []

    def prepare() -> str:
        require_connected(ctx)
        tiles.extend(_switch_tiles(ctx))
        return ""

    refused = attempt(prepare, "Staged", "", ctx.services.dms_connection)
    if refused.kind != "success":
        return fragment(ctx, BODY, refused, toast=True, **_page_context(ctx, "services"))
    result = stage_area(ctx, values, tiles)
    return fragment(
        ctx, BODY, result.notice, stage_changed=result.staged > 0, toast=True, **_page_context(ctx, "services")
    )


@router.get("/system/backup/download", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))], response_model=None)
def download_backup(ctx: Ctx, file: str = "") -> Response:
    """The encrypted backup file as an attachment; a refusal shows the Administration page with the reason."""
    found: list[Any] = []
    notice = attempt(lambda: str(found.append(ctx.services.backup.download(ctx.actor, file)) or ""), "Download")
    if notice.kind != "success":
        refused = page(ctx, ADMIN_BODY, title="Administration", active="administration", notice=notice, **context(ctx))
        refused.status_code = notice.status
        return refused
    download = found[0]
    return FileResponse(
        download.path,
        media_type="application/octet-stream",
        filename=download.name,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/system/backup", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def create_backup(ctx: Ctx) -> HTMLResponse:
    """The encrypted, verified Management_Backup; it holds no DMS data."""

    def work() -> str:
        result = ctx.services.backup.create(ctx.actor)
        return f"Management backup {result.path.name} created and verified (SHA-256 {result.sha256[:12]}…)."

    notice = attempt(work, "Backup")
    return fragment(ctx, ADMIN_BODY, notice, toast=as_toast(notice), **context(ctx))


def _restored(protocol: Any) -> tuple[str, bool]:
    """The notice text of a finished restore and whether it is complete (the metric part is restored too)."""
    if protocol.result != "restored":
        return "Management data was restored, but the metrics data was not. All sessions ended; sign in again.", False
    text = (
        f"Management backup {protocol.backup} restored "
        f"(result {protocol.result}, safety backup {protocol.safety_backup}); all sessions ended, sign in again."
    )
    return text, True


def _restore_notice(restore: Any) -> Notice:
    incomplete: list[str] = []

    def work() -> str:
        text, complete = _restored(restore())
        if not complete:
            incomplete.append(text)
        return text

    notice = attempt(work, "Restore")
    if incomplete and notice.kind == "success":
        return Notice("warning", "Restore incomplete", incomplete[0])
    return notice


@router.post("/system/backup/restore", dependencies=[Depends(rate_limit(RATE_LIMIT_CRITICAL))])
def restore_backup(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Restores the named Management_Backup after the explicit confirmation; a safety backup is taken first."""
    file = first(values, "file")
    reauth_password = raw_value(values, "reauth_password") or None
    confirmed = first(values, "confirmed") == "1"
    notice = _restore_notice(
        lambda: ctx.services.backup.restore(ctx.principal, file, confirmed=confirmed, reauth_password=reauth_password)
    )
    return fragment(ctx, ADMIN_BODY, notice, toast=as_toast(notice), **context(ctx))


@router.post(GUI_RESTORE_UPLOAD_PATH.removeprefix("/ui"), dependencies=[Depends(rate_limit(RATE_LIMIT_CRITICAL))])
async def restore_uploaded_backup(ctx: Ctx, request: Request) -> HTMLResponse:
    """Restores an uploaded backup file through the same checks as a listed one; the upload is not kept."""
    form = await read_upload(request, file_field="file")
    data = form.file or b""
    reauth_password = form.fields.get("reauth_password") or None
    confirmed = form.fields.get("confirmed", "").strip() == "1"

    def work() -> HTMLResponse:
        notice = _restore_notice(
            lambda: ctx.services.backup.restore_upload(
                ctx.principal,
                io.BytesIO(data),
                declared_size=len(data),
                confirmed=confirmed,
                reauth_password=reauth_password,
            )
        )
        return fragment(ctx, ADMIN_BODY, notice, toast=as_toast(notice), **context(ctx))

    return await run_in_threadpool(work)
