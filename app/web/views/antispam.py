#!/usr/bin/env python3
#
# app/web/views/antispam.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Anti-spam view: Rspamd statistics, staged spam settings, training and filter rules (Requirement 32.5, 19)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.api.v1.deps import get_mail_server
from app.services.service_profile import ServiceAccess
from app.web.setting_labels import ANTISPAM_SERVICE_SWITCHES, ANTISPAM_SETTINGS, service_name
from app.web.support import Ctx, FormValues, attempt, first, fragment, open_items, page, read_view, stage_value

router = APIRouter()
BODY = "web/antispam_body.html"
RSPAMD = "rspamd"
PAGE_STYLES = ("/static/css/tiles.css",)
PAGE_SCRIPTS = ("/static/vendor/chartjs/chart.umd.js", "/static/js/dashboard-charts.js")


def _rspamd_state(ctx: Ctx) -> str:
    services, _ = read_view(lambda: ctx.services.views.service_status(ctx.actor))
    if services is None:
        return "unknown"
    return next((item.state for item in services.data if item.service == RSPAMD), "unknown")


def _service_tiles(ctx: Ctx, availability: dict[str, Any]) -> list[dict[str, Any]]:
    """The switch tiles of the changeable services; a profile that cannot be read stays visible as a problem."""
    profile, problem = (None, None)
    if ctx.access.view:
        mail_server = get_mail_server(ctx.request, ctx.services)
        profile, problem = read_view(lambda: mail_server.service_profile.profile(ctx.actor))
    entries = {} if profile is None else {entry.key: entry for entry in profile.entries}
    tiles = []
    for key, label, switch_label, hint in ANTISPAM_SERVICE_SWITCHES:
        entry = entries.get(key)
        tiles.append(
            {
                "key": key,
                "label": label,
                "switch_label": switch_label,
                "hint": hint,
                "approved": None if entry is None else entry.control_value,
                "staged": None if entry is None else entry.staged,
                "availability": availability.get(key),
                "editable": entry is not None and entry.access is ServiceAccess.CHANGEABLE,
                "problem": problem,
            }
        )
    return tiles


def _require_changeable_service(ctx: Ctx, key: str) -> str:
    """The display name of a service switch that may be staged here; any other key is refused."""
    known = get_mail_server(ctx.request, ctx.services).service_profile.access(key)
    if known is None:
        message = "Unknown service."
        raise ValueError(message)
    _, access, reason = known
    name = service_name(key) or key
    if access is not ServiceAccess.CHANGEABLE:
        message = f"{name} cannot be changed here: {reason}"
        raise ValueError(message)
    return name


def _context(ctx: Ctx) -> dict[str, Any]:
    state = _rspamd_state(ctx)
    staged = open_items(ctx)
    availability = {s.key: s for s in ctx.services.setting_statuses(ctx.actor)} if ctx.access.view else {}
    settings = []
    for key, label, hint in ANTISPAM_SETTINGS:
        states = ctx.services.staging.setting_states(ctx.actor, key) if ctx.access.view else []
        item = staged.get(key)
        settings.append(
            {
                "key": key,
                "label": label,
                "hint": hint,
                "approved": next((s.value for s in states if s.change_set_id is None), None),
                "staged": None if item is None else item.new_value,
                "availability": availability.get(key),
                "editable": state != "inactive",
            }
        )
    settings.extend(_service_tiles(ctx, availability))
    # Without the metric store the time-series API serves only 24 h, so the chart asks for no longer range.
    history = "30d" if ctx.services.metric_store is not None else "24h"
    context: dict[str, Any] = {"rspamd_state": state, "settings": settings, "history_range": history}
    if state == "inactive":
        return context
    context["filter_problem"] = read_view(lambda: ctx.services.views.filter_rules(ctx.actor))[1]
    return context


@router.get("/antispam")
def show(ctx: Ctx) -> HTMLResponse:
    return page(
        ctx,
        BODY,
        title="Anti-Spam",
        active="antispam",
        page_styles=PAGE_STYLES,
        page_scripts=PAGE_SCRIPTS,
        **_context(ctx),
    )


@router.post("/antispam/settings")
def stage_setting(ctx: Ctx, values: FormValues) -> HTMLResponse:
    key = first(values, "key")
    allowed = {item[0] for item in ANTISPAM_SETTINGS}
    services = {item[0] for item in ANTISPAM_SERVICE_SWITCHES}
    value = first(values, "value")

    def work() -> str:
        if key not in allowed | services:
            message = "Unknown setting."
            raise ValueError(message)
        if key in services:
            if value not in {"true", "false"}:
                message = "The value must be true or false."
                raise ValueError(message)
            name = _require_changeable_service(ctx, key)
            stage_value(ctx, key, value == "true")
            return f"Service {name} change staged."
        stage_value(ctx, key, value == "true")
        return f"Setting {key} change staged."

    notice = attempt(work, "Staged")
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=True, **_context(ctx))
