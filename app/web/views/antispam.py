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

from app.web.setting_labels import ANTISPAM_SETTINGS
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
            }
        )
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

    def work() -> str:
        if key not in allowed:
            message = "Unknown setting."
            raise ValueError(message)
        stage_value(ctx, key, first(values, "value") == "true")
        return f"Setting {key} is staged; DMS remains unchanged until apply."

    notice = attempt(work, "Staged")
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=True, **_context(ctx))
