#!/usr/bin/env python3
#
# app/web/views/antispam.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Anti-spam view: Rspamd statistics, staged spam settings, training and filter rules (Requirement 32.5, 19)."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from app.adapters.contract import ServiceObservation
from app.api.v1.deps import get_mail_server
from app.services.service_profile import ServiceAccess
from app.web.setting_labels import ANTISPAM_SERVICE_SWITCHES, ANTISPAM_SETTINGS, service_name
from app.web.settings_area import AreaTile, stage_area
from app.web.support import Ctx, FormValues, attempt, first, fragment, open_items, page, read_view, stage_value
from app.web.views.mailboxes import require_connected

router = APIRouter()
BODY = "web/antispam_body.html"
RSPAMD = "rspamd"
AREAS = {
    "filtering": ("spam.greylisting.enabled", "services.postgrey.enabled", "services.clamav.enabled"),
    "learning": ("spam.learning.auto.enabled",),
}
_SERVICE_KEYS = frozenset(item[0] for item in ANTISPAM_SERVICE_SWITCHES)
PAGE_STYLES = ("/static/css/tiles.css",)
PAGE_SCRIPTS = ("/static/vendor/chartjs/chart.umd.js", "/static/js/dashboard-charts.js")


def _rspamd_read(ctx: Ctx) -> tuple[str, bool]:
    """The Rspamd state and whether it is unknown only because the first service check is still running."""
    if not ctx.services.dms_connection().connected:
        return "unknown", False
    services, _ = read_view(lambda: ctx.services.views.service_status(ctx.actor))
    if services is None:
        return "unknown", False
    item = next((item for item in services.data if item.service == RSPAMD), None)
    if item is None:
        return "unknown", False
    pending = item.observation is ServiceObservation.UNAVAILABLE and ctx.services.dashboard.service_status_pending()
    return item.state, pending


def _rspamd_state(ctx: Ctx) -> str:
    return _rspamd_read(ctx)[0]


def _service_tiles(ctx: Ctx, availability: dict[str, Any]) -> list[dict[str, Any]]:
    """The switch tiles of the changeable services; a profile that cannot be read stays visible as a problem."""
    profile, problem = (None, None)
    if ctx.access.view and ctx.services.dms_connection().connected:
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


def _tiles(ctx: Ctx, state: str) -> list[dict[str, Any]]:
    staged = open_items(ctx)
    connected = ctx.services.dms_connection().connected
    availability = {s.key: s for s in ctx.services.setting_statuses(ctx.actor)} if ctx.access.view and connected else {}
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
    for tile in settings:
        status = tile["availability"]
        tile["blocked"] = status is not None and status.status.value == "unsupported"
        if not connected:
            # Without a connection nothing can be staged: keep the tile, disable its control.
            tile["editable"] = tile["editable"] or tile["key"] in _SERVICE_KEYS
            tile["blocked"] = True
    return settings


def _context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    state, pending = _rspamd_read(ctx)
    settings = _tiles(ctx, state)
    areas = {area: [tile for tile in settings if tile["key"] in keys] for area, keys in AREAS.items()}
    # Without the metric store the time-series API serves only 24 h, so the chart asks for no longer range.
    history = "30d" if ctx.services.metric_store is not None else "24h"
    context: dict[str, Any] = {
        "connection": connection,
        "rspamd_state": state,
        "rspamd_pending": pending and state == "unknown",
        "areas": areas,
        "history_range": history,
    }
    if state == "inactive" or not connection.connected:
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
        require_connected(ctx)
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

    notice = attempt(work, "Staged", "", ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=True, **_context(ctx))


def _area_tiles(ctx: Ctx, area: str) -> list[AreaTile]:
    keys = AREAS[area]
    tiles = []
    for tile in _tiles(ctx, _rspamd_state(ctx)):
        key = tile["key"]
        if key not in keys:
            continue
        selected = tile["staged"] if tile["staged"] is not None else tile["approved"]
        is_service = key in {item[0] for item in ANTISPAM_SERVICE_SWITCHES}
        tiles.append(
            AreaTile(
                key=key,
                label=tile["label"],
                current=selected is True,
                stageable=tile["editable"] and not tile["blocked"],
                check=(lambda key=key: _require_changeable_service(ctx, key)) if is_service else None,
            )
        )
    return tiles


@router.post("/antispam/{area}")
def stage_area_settings(area: str, ctx: Ctx, values: FormValues) -> HTMLResponse:
    if area not in AREAS:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    refused = attempt(lambda: require_connected(ctx), "Staged", "", ctx.services.dms_connection)
    if refused.kind != "success":
        return fragment(ctx, BODY, refused, toast=True, **_context(ctx))
    result = stage_area(ctx, values, _area_tiles(ctx, area))
    return fragment(ctx, BODY, result.notice, stage_changed=result.staged > 0, toast=True, **_context(ctx))
