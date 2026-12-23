#!/usr/bin/env python3
#
# app/web/views/antispam.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Anti-spam view: Rspamd statistics, staged spam settings, training and filter rules (Requirement 32.5, 19)."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

from app.adapters.base import Availability
from app.adapters.contract import ServiceObservation
from app.api.v1.deps import get_mail_server
from app.middleware.route_limit import RATE_LIMIT_HEAVY, rate_limit
from app.schemas.capabilities import Capability
from app.services.spam_rules import KINDS, LISTS, SCORE_LIMIT, normalize_entry, normalize_rules, rule_rows
from app.services.start_adoption import StateKind
from app.settings.registry import (
    KEY_HFILTER,
    KEY_HFILTER_SCORE,
    KEY_MARK_SPAM_AS_READ,
    KEY_REJECT_UNKNOWN_HOSTNAME,
    SettingType,
)
from app.web.setting_labels import ANTISPAM_SETTINGS, POSTSCREEN_SETTINGS
from app.web.settings_area import AreaTile, parse_switch, stage_area
from app.web.support import (
    Ctx,
    FieldError,
    FormValues,
    as_toast,
    attempt,
    first,
    fragment,
    open_items,
    page,
    raw_value,
    read_view,
    service_runtime_row,
    stage_value,
)
from app.web.views.mailboxes import require_connected

router = APIRouter()
BODY = "web/antispam_body.html"
RSPAMD = "rspamd"
AREAS = {
    "filtering": (
        "spam.greylisting.enabled",
        KEY_HFILTER,
        KEY_HFILTER_SCORE,
        "spam.move_to_junk.enabled",
        KEY_MARK_SPAM_AS_READ,
        "spam.check_authenticated.enabled",
    ),
    "learning": ("spam.learning.auto.enabled",),
    "postscreen": ("smtp.dnsbl.enabled", KEY_REJECT_UNKNOWN_HOSTNAME, "smtp.postscreen.action"),
}
# These keys are start settings: the shown value is the written one, else the DMS default.
START_VALUED = frozenset(
    {
        *AREAS["postscreen"],
        "spam.move_to_junk.enabled",
        "spam.check_authenticated.enabled",
        KEY_HFILTER,
        KEY_HFILTER_SCORE,
        KEY_MARK_SPAM_AS_READ,
    }
)
# The pre-screen runs in Postfix: its controls do not depend on Rspamd.
RSPAMD_FREE = frozenset(AREAS["postscreen"])
# The urlencoded form body of the training page stays below the default body limit (3 bytes per escaped byte).
MAX_TRAINING_FORM_BYTES = 262144
REMOVE_FIELD_SEPARATORS = 2  # "list|kind|value": the value of an entry cannot hold a pipe
LEARNING_NOTE = "Training affects the shared global learning database: every mailbox on this server is affected."
TRAINING_UNSUPPORTED = "Manual training is not supported until it is verified on the running mail server."
PAGE_STYLES = ("/static/css/tiles.css",)
PAGE_SCRIPTS = ("/static/vendor/chartjs/chart.umd.js", "/static/js/dashboard-charts.js")


def _service_read(ctx: Ctx, service: str) -> tuple[str, bool]:
    """The state of one service and whether it is unknown only because the first service check is still running."""
    if not ctx.services.dms_connection().connected:
        return "unknown", False
    services, _ = read_view(lambda: ctx.services.views.service_status(ctx.actor))
    if services is None:
        return "unknown", False
    item = next((item for item in services.data if item.service == service), None)
    if item is None:
        return "unknown", False
    pending = item.observation is ServiceObservation.UNAVAILABLE and ctx.services.dashboard.service_status_pending()
    return item.state, pending


def _rspamd_read(ctx: Ctx) -> tuple[str, bool]:
    return _service_read(ctx, RSPAMD)


def _rspamd_state(ctx: Ctx) -> str:
    return _rspamd_read(ctx)[0]


def _start_values(ctx: Ctx, connected: bool) -> dict[str, Any]:
    """The shown value of each start setting on this page: the written value, else the registry default."""
    registry = ctx.services.staging.registry
    values = {key: registry.lookup(key)[0].default for key in START_VALUED}
    if not (ctx.access.view and connected):
        return values
    view, _ = read_view(
        lambda: get_mail_server(ctx.request, ctx.services).settings.settings(ctx.actor), ctx.services.dms_connection
    )
    for group in () if view is None else view.groups:
        for item in group.settings:
            if item.key in START_VALUED and item.states.written.state is StateKind.KNOWN:
                values[item.key] = item.states.written.value
    return values


def _selected(tile: dict[str, Any]) -> object:
    return tile["staged"] if tile["staged"] is not None else tile["approved"]


def _apply_filter_notes(ctx: Ctx, tiles: list[dict[str, Any]]) -> None:
    """Lock the score while the host name check is off; hint at both greylistings on (DMS discourages it)."""
    by_key = {tile["key"]: tile for tile in tiles}
    score = by_key[KEY_HFILTER_SCORE]
    score["locked"] = _selected(by_key[KEY_HFILTER]) is not True
    if score["locked"]:
        score["note"] = "Turn on the host name check to change the score."
    greylisting = by_key["spam.greylisting.enabled"]
    greylisting["service"] = {"name": "postgrey", "label": "Postgrey", "row": service_runtime_row(ctx, "postgrey")}
    if _selected(greylisting) is True and _service_read(ctx, "postgrey")[0] == "active":
        greylisting["note"] = (
            "Postgrey greylisting is on as well. The mail server allows both, but mail from unknown senders is then "
            "delayed twice. Use one of them."
        )


def _tiles(ctx: Ctx, state: str) -> list[dict[str, Any]]:
    staged = open_items(ctx)
    connected = ctx.services.dms_connection().connected
    availability = {s.key: s for s in ctx.services.setting_statuses(ctx.actor)} if ctx.access.view and connected else {}
    start_values = _start_values(ctx, connected)
    settings = []
    for key, label, hint in (*ANTISPAM_SETTINGS, *POSTSCREEN_SETTINGS):
        states = ctx.services.staging.setting_states(ctx.actor, key) if ctx.access.view else []
        item = staged.get(key)
        definition = ctx.services.staging.registry.lookup(key)[0]
        options = definition.allowed_values
        approved = (
            start_values[key]
            if key in START_VALUED
            else next((s.value for s in states if s.change_set_id is None), None)
        )
        settings.append(
            {
                "key": key,
                "label": label,
                "hint": hint,
                "approved": approved,
                "staged": None if item is None else item.new_value,
                "availability": availability.get(key),
                "editable": key in RSPAMD_FREE or state != "inactive",
                "kind": "choice" if options else ("number" if definition.type is SettingType.INTEGER else "switch"),
                "minimum": definition.minimum,
                "maximum": definition.maximum,
                "locked": False,
                "note": "",
                "options": options,
                "option_pairs": [(value, value) for value in options or []],
            }
        )
    _apply_filter_notes(ctx, settings)
    for tile in settings:
        status = tile["availability"]
        tile["blocked"] = status is not None and status.status.value == "unsupported"
        if not connected:
            # Without a connection nothing can be staged: keep the tile, disable its control.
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
    context.update(_rules_context(ctx))
    return context


def _rules_context(ctx: Ctx) -> dict[str, Any]:
    """The lists and the training offer; each stays a Not supported panel while its capability is not verified."""
    view, problem = read_view(lambda: ctx.services.spam_rules().rules(ctx.actor), ctx.services.dms_connection)
    context: dict[str, Any] = {"rules_problem": problem, "rules": None, "rule_rows": []}
    if view is not None:
        reading = view.data
        context["rules"] = {"allow": reading.allow.score, "block": reading.block.score}
        context["rule_rows"] = rule_rows(reading)
    status = ctx.services.views.capability_status(Capability.SPAM_TRAINING)
    context["training_offered"] = status.availability == Availability.AVAILABLE.value
    context["training_reason"] = TRAINING_UNSUPPORTED
    context["rule_kinds"] = [(kind, kind) for kind in KINDS]
    context["rule_lists"] = [(name, name) for name in LISTS]
    context["score_limit"] = SCORE_LIMIT
    context["training_limit"] = MAX_TRAINING_FORM_BYTES
    context["learning_note"] = LEARNING_NOTE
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
    definitions = ctx.services.staging.registry
    allowed = {item[0] for item in ANTISPAM_SETTINGS if definitions.lookup(item[0])[0].type is SettingType.BOOLEAN}
    value = first(values, "value")

    def work() -> str:
        require_connected(ctx)
        if key not in allowed:
            message = "Unknown setting."
            raise ValueError(message)
        stage_value(ctx, key, value == "true")
        return f"Setting {key} change staged."

    notice = attempt(work, "Staged", "", ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=True, **_context(ctx))


def _parse_choice(raw: str, options: list[str]) -> str:
    if raw not in options:
        message = f"The value must be one of: {', '.join(options)}."
        raise ValueError(message)
    return raw


def _parse_number(raw: str, minimum: int, maximum: int) -> int:
    if not (raw.isascii() and raw.isdigit()) or not minimum <= int(raw) <= maximum:
        message = f"The value must be a whole number from {minimum} to {maximum}."
        raise ValueError(message)
    return int(raw)


def _tile_parser(tile: dict[str, Any]) -> Callable[[str], object]:
    if tile["kind"] == "choice":
        return lambda raw, options=tile["options"]: _parse_choice(raw, options)
    if tile["kind"] == "number":
        return lambda raw, low=tile["minimum"], high=tile["maximum"]: _parse_number(raw, low, high)
    return parse_switch


def _area_tiles(ctx: Ctx, area: str) -> list[AreaTile]:
    keys = AREAS[area]
    tiles = []
    for tile in _tiles(ctx, _rspamd_state(ctx)):
        key = tile["key"]
        if key not in keys:
            continue
        selected = _selected(tile)
        tiles.append(
            AreaTile(
                key=key,
                label=tile["label"],
                current=selected if tile["kind"] != "switch" else selected is True,
                stageable=tile["editable"] and not tile["blocked"] and not tile["locked"],
                parse=_tile_parser(tile),
            )
        )
    return tiles


def _current_rules(ctx: Ctx) -> dict[str, Any]:
    reading = ctx.services.spam_rules().rules(ctx.actor).data
    return {name: getattr(reading, name).model_dump() for name in LISTS}


def _parse_score(raw: str, name: str) -> float:
    try:
        score = float(raw.strip())
    except ValueError as error:
        message = f"The {name} score must be a number."
        raise FieldError(message, f"{name}_score") from error
    if not -SCORE_LIMIT <= score <= SCORE_LIMIT:
        message = f"The {name} score must be between -{SCORE_LIMIT} and {SCORE_LIMIT}."
        raise FieldError(message, f"{name}_score")
    return score


def _change_rules(ctx: Ctx, action: str, values: dict[str, list[str]]) -> str:
    """Read both lists, apply one edit and replace them; the executor applies and Rspamd's symbols decide the claim."""
    require_connected(ctx)
    rules = _current_rules(ctx)
    if action == "add":
        name, kind = first(values, "list"), first(values, "kind")
        if name not in LISTS:
            message = "Choose the allow or the block list."
            raise FieldError(message, "list")
        try:
            value = normalize_entry(kind, raw_value(values, "value"))
        except ValueError as error:
            raise FieldError(str(error), "value") from error
        rules[name]["entries"].append({"kind": kind, "value": value})
        done = f"Added {value} to the {name} list."
    elif action == "remove":
        chosen = {item for item in values.get("remove", []) if item.count("|") == REMOVE_FIELD_SEPARATORS}
        if not chosen:
            message = "Select at least one entry to remove."
            raise FieldError(message, "remove")
        for name in LISTS:
            rules[name]["entries"] = [
                entry for entry in rules[name]["entries"] if f"{name}|{entry['kind']}|{entry['value']}" not in chosen
            ]
        done = f"Removed {len(chosen)} {'entry' if len(chosen) == 1 else 'entries'}."
    else:
        for name in LISTS:
            rules[name]["score"] = _parse_score(first(values, f"{name}_score"), name)
        done = "Scores saved."
    try:
        rules = normalize_rules(rules)
    except ValueError as error:
        raise FieldError(str(error), "value") from error
    answer = ctx.services.spam_rules().replace(ctx.actor, rules).data
    if not answer.applied:
        detail = answer.reason or "Rspamd does not show the new configuration yet."
        return f"{done} The effect is unknown: {detail}"
    return f"{done} Rspamd reloaded and shows the entries."


@router.post("/antispam/rules/{action}", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def change_rules(action: str, ctx: Ctx, values: FormValues) -> HTMLResponse:
    if action not in {"add", "remove", "scores"}:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    notice = attempt(lambda: _change_rules(ctx, action, values), "Lists", "value", ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, toast=as_toast(notice), **_context(ctx))


@router.post("/antispam/training", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def train(ctx: Ctx, values: FormValues) -> HTMLResponse:
    message, verdict = raw_value(values, "message"), first(values, "verdict")

    def work() -> str:
        require_connected(ctx)
        if verdict not in {"spam", "ham"}:
            text = "Choose spam or ham."
            raise FieldError(text, "verdict")
        if not message.strip():
            text = "Paste one complete message including its headers."
            raise FieldError(text, "message")
        if len(message.encode()) > MAX_TRAINING_FORM_BYTES:
            text = f"The message is larger than {MAX_TRAINING_FORM_BYTES // 1024} KiB."
            raise FieldError(text, "message")
        ctx.services.spam_rules().train(ctx.actor, message, verdict)
        return f"The message was learned as {verdict}. {LEARNING_NOTE}"

    notice = attempt(work, "Training", "message", ctx.services.dms_connection)
    kept = "" if notice.kind == "success" else message
    return fragment(ctx, BODY, notice, toast=as_toast(notice), training_message=kept, **_context(ctx))


@router.post("/antispam/{area}")
def stage_area_settings(area: str, ctx: Ctx, values: FormValues) -> HTMLResponse:
    if area not in AREAS:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    refused = attempt(lambda: require_connected(ctx), "Staged", "", ctx.services.dms_connection)
    if refused.kind != "success":
        return fragment(ctx, BODY, refused, toast=True, **_context(ctx))
    result = stage_area(ctx, values, _area_tiles(ctx, area))
    return fragment(ctx, BODY, result.notice, stage_changed=result.staged > 0, toast=True, **_context(ctx))
