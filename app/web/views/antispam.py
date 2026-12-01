#!/usr/bin/env python3
#
# app/web/views/antispam.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Antispam view: Rspamd statistics, staged spam settings, training and filter rules (Requirement 32.5, 19)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.schemas.capabilities import Capability
from app.web.support import Ctx, FormValues, attempt, first, fragment, open_items, page, read_view, stage_value

router = APIRouter()
BODY = "web/antispam_body.html"
RSPAMD = "rspamd"
SETTINGS = (
    ("spam.greylisting.enabled", "Greylisting", "Rspamd temporarily defers unknown senders."),
    (
        "spam.learning.auto.enabled",
        "Automatic learning",
        "Training any mailbox affects the shared learning database. Enable this only after testing.",
    ),
)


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
    for key, label, hint in SETTINGS:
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
    context: dict[str, Any] = {"rspamd_state": state, "settings": settings, "statistics": None, "stats_problem": None}
    if state == "inactive":
        return context
    stats, problem = read_view(lambda: ctx.services.views.spam_statistics(ctx.actor))
    context["statistics"] = stats
    context["stats_problem"] = problem
    context["filter_problem"] = read_view(lambda: ctx.services.views.filter_rules(ctx.actor))[1]
    context["training"] = ctx.services.views.capability_status(Capability.SPAM_TRAINING) if ctx.access.view else None
    return context


@router.get("/antispam")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Antispam", active="antispam", **_context(ctx))


@router.post("/antispam/settings")
def stage_setting(ctx: Ctx, values: FormValues) -> HTMLResponse:
    key = first(values, "key")
    allowed = {item[0] for item in SETTINGS}

    def work() -> str:
        if key not in allowed:
            message = "Unknown setting."
            raise ValueError(message)
        stage_value(ctx, key, first(values, "value") == "true")
        return f"Setting {key} is staged; DMS remains unchanged until apply."

    notice = attempt(work, "Staged")
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", **_context(ctx))
