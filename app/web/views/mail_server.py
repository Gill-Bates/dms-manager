#!/usr/bin/env python3
#
# app/web/views/mail_server.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail server settings view: start settings with separate states, staging, reset and the operator step.

Requirements 3.4, 3.5, 3.10, 4.7 and 5.1 to 5.6 of the dms-parameter spec. The view reads the shared application
services and builds every row from registry metadata; it knows no DMS variable, file format or plan parameter.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from app.api.v1.deps import get_mail_server
from app.services.setting_status import SettingAvailability
from app.services.staging import ChangeItemKind, StagingError
from app.services.start_adoption import (
    MEASUREMENT_INTERVAL,
    MailServerSetting,
    StateKind,
    StateValue,
    is_start_setting,
    parse_wire_value,
)
from app.settings.registry import REPORT_ADDRESS_KEYS, REPORT_RECIPIENT_LIST_KEYS, SettingType, UnknownSettingError
from app.web.setting_labels import setting_label
from app.web.settings_area import AreaTile, stage_area
from app.web.support import (
    Ctx,
    FormValues,
    attempt,
    connected_read_error,
    first,
    fragment,
    page,
    read_view,
    service_runtime_row,
)
from app.web.support import draft as open_draft
from app.web.views.mailboxes import require_connected

router = APIRouter()
BODY = "web/mail_server_settings.html"
BASE = "/ui/system/mail-server"
PAGE_STYLES = ("/static/css/mail-server.css",)
ERROR_CODE_HEADER = "X-Error-Code"
GROUP_TITLES = {
    "delivery": "Delivery",
    "security": "Security",
    "forwarding": "Forwarding",
    "reports": "Reports",
}
# Switches of these services live on System → Services; the group only reports their state.
GROUP_SERVICES = {"forwarding": ("srs", "SRS"), "security": ("clamav", "ClamAV")}
# These settings are edited on Anti-Spam and System → Services; the shared use case and the REST API still list them.
MOVED_GROUPS = frozenset({"spam", "services"})
MOVED_KEYS = frozenset(
    {
        "smtp.dnsbl.enabled",
        "smtp.reject_unknown_client_hostname.enabled",
        "smtp.postscreen.action",
        "forwarding.srs.enabled",
    }
)
SOURCE_TEXT = {
    "never_set": "Never set (the DMS default applies)",
    "explicit_default": "Set to the default",
    "user_override": "Changed from the default",
    "profile_fixed": "Fixed by the setup",
}
ADOPTION_TEXT = {
    "unknown": ("applied_unknown", "Unknown"),
    "effective": ("verified", "Effective"),
}
NOT_OBSERVABLE_NOTE = "The running mail server does not show this value."


@dataclass(frozen=True)
class Shown:
    """One separate state of a setting: ``kind`` is the StateKind value; unknown kinds render as Unknown."""

    kind: str
    text: str = ""
    note: str = ""


@dataclass(frozen=True)
class Row:
    key: str
    dom_id: str
    group: str
    label: str
    setting: MailServerSetting
    default_text: str
    saved: Shown
    written: Shown
    running: Shown
    source_text: str | None
    adoption_badge: str | None
    adoption_text: str | None
    staged: list[str] = field(default_factory=list)
    blocked: str = ""
    can_set: bool = False
    can_reset: bool = False
    control_value: Any = ""
    default_value_payload: str = ""
    range_hint: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)
    can_set_default: bool = False


def display_label(key: str) -> str:
    return setting_label(key) or key.replace(".", " ").replace("_", " ").capitalize()


def _format(kind: SettingType, value: Any) -> str:
    if kind is SettingType.BOOLEAN:
        return "Enabled" if value is True else "Disabled"
    if isinstance(value, list):
        return ", ".join(value) or "None"
    return str(value)


def _shown(state: StateValue, kind: SettingType) -> Shown:
    if state.state is StateKind.KNOWN:
        return Shown("known", _format(kind, state.value))
    if state.state is StateKind.NOT_SET:
        return Shown("not_set", "Not set")
    if state.state is StateKind.NOT_OBSERVABLE:
        return Shown("not_observable", note=NOT_OBSERVABLE_NOTE)
    return Shown("unknown")


def _shown_running(state: StateValue, kind: SettingType) -> Shown:
    """The running value; a reading older than one measurement interval says how old it is."""
    shown = _shown(state, kind)
    if state.state is not StateKind.KNOWN or state.observed_at is None:
        return shown
    age = datetime.now(UTC) - state.observed_at
    if age <= MEASUREMENT_INTERVAL:
        return shown
    return Shown(shown.kind, shown.text, f"observed {int(age.total_seconds())} s ago")


def _staged_text(setting: MailServerSetting) -> list[str]:
    lines = []
    for item in setting.states.staged:
        if item.kind is ChangeItemKind.RESET:
            lines.append("Reset to the DMS default")
        else:
            lines.append(_format(setting.type, item.value))
    return lines


def _range_hint(setting: MailServerSetting) -> str:
    if setting.key in REPORT_RECIPIENT_LIST_KEYS:
        return "Comma-separated lowercase e-mail addresses; leave empty for the default recipient."
    if setting.key in REPORT_ADDRESS_KEYS:
        return "One lowercase e-mail address."
    if setting.type is SettingType.STRING_LIST:
        return "Comma-separated lowercase domain names; leave empty for none."
    if setting.key == "relay.default_host":
        return "Host name or address with an optional port, such as [smtp.example.org]:587. No login is stored."
    if setting.type is not SettingType.INTEGER or setting.maximum is None:
        return ""
    return f"Whole number from {setting.minimum or '0'} to {setting.maximum}."


def _control_value(setting: MailServerSetting) -> Any:
    written = setting.states.written
    value = written.value if written.state is StateKind.KNOWN else setting.default
    # A list is edited as one comma-separated text; a missing value is an empty control.
    return "" if value is None else _control_value_of(value)


def _control_value_of(value: Any) -> Any:
    return ", ".join(value) if isinstance(value, list) else value


def _default_text(default: Any) -> str:
    if isinstance(default, bool):
        return str(default).lower()
    return str(_control_value_of(default))


def _row(setting: MailServerSetting, availability: Any, *, can_stage: bool) -> Row:
    states = setting.states
    source = None if states.value_source is None else states.value_source.value
    blocked = ""
    if availability is not None and availability.status in {
        SettingAvailability.UNSUPPORTED,
        SettingAvailability.RESTRICTED,
    }:
        blocked = availability.reason
    elif source == "profile_fixed":
        blocked = SOURCE_TEXT["profile_fixed"]
    elif setting.sensitive:
        blocked = "This setting holds a secret and cannot be changed here."
    allowed = can_stage and not blocked and not states.staged
    adoption = states.adoption
    badge_text = None if adoption is None else ADOPTION_TEXT.get(adoption.state.value)
    return Row(
        key=setting.key,
        dom_id=setting.key.replace(".", "-"),
        group=setting.group,
        label=display_label(setting.key),
        setting=setting,
        default_text="" if setting.default is None else _format(setting.type, setting.default),
        saved=_shown(states.desired, setting.type),
        written=_shown(states.written, setting.type),
        running=_shown_running(states.running, setting.type),
        source_text=None if source is None else SOURCE_TEXT.get(source),
        adoption_badge=None if badge_text is None else badge_text[0],
        adoption_text=None if badge_text is None else badge_text[1],
        staged=_staged_text(setting),
        blocked=blocked,
        can_set=allowed,
        can_reset=allowed
        and (source in {"explicit_default", "user_override"} or states.desired.state is StateKind.KNOWN),
        control_value=_control_value(setting),
        default_value_payload=json.dumps({setting.key: _default_text(setting.default)}),
        can_set_default=allowed
        and setting.default is not None
        and _control_value(setting) != _control_value_of(setting.default),
        range_hint=_range_hint(setting),
        options=[(value, value) for value in setting.allowed_values or []],
    )


def _group_service(ctx: Ctx, group: str) -> dict[str, Any] | None:
    if group not in GROUP_SERVICES:
        return None
    name, label = GROUP_SERVICES[group]
    return {"name": name, "label": label, "row": service_runtime_row(ctx, name)}


def _context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    context: dict[str, Any] = {
        "base_url": BASE,
        "connection": connection,
        "problem": None,
        "groups": [],
        "writing": False,
        "last_written_at": None,
    }
    if not connection.connected:
        # Every setting here is a DMS start setting: nothing is read or offered without a connection.
        return context
    mail_server = get_mail_server(ctx.request, ctx.services)
    settings, problem = read_view(lambda: mail_server.settings.settings(ctx.actor), ctx.services.dms_connection)
    summary, summary_problem = read_view(lambda: mail_server.adoption.summary(ctx.actor), ctx.services.dms_connection)
    context["problem"] = connected_read_error(problem or summary_problem)
    if settings is None or summary is None:
        return context
    availability = {s.key: s for s in ctx.services.setting_statuses(ctx.actor)}
    shown = [
        (group, [s for s in group.settings if s.key not in MOVED_KEYS])
        for group in settings.groups
        if group.group not in MOVED_GROUPS
    ]
    context["groups"] = [
        {
            "id": group.group,
            "service": _group_service(ctx, group.group),
            "title": GROUP_TITLES.get(group.group, group.group.replace("_", " ").capitalize()),
            "rows": [_row(s, availability.get(s.key), can_stage=ctx.access.stage) for s in kept],
        }
        for group, kept in shown
        if kept
    ]
    context["writing"] = settings.writing or summary.writing
    context["last_written_at"] = summary.last_written_at
    return context


@router.get("/system/mail-server")
def show(ctx: Ctx) -> HTMLResponse:
    return page(
        ctx, BODY, title="System → Mail server settings", active="mail-server", page_styles=PAGE_STYLES, **_context(ctx)
    )


def _definition(ctx: Ctx, key: str) -> Any:
    try:
        definition, _ = ctx.services.staging.registry.lookup(key)
    except UnknownSettingError:
        definition = None
    if definition is None or not is_start_setting(definition):
        message = "Unknown setting."
        raise ValueError(message)
    return definition


def _typed(definition: Any, raw: str) -> Any:
    """The value the staging use case checks; a malformed text is passed on so it refuses it like REST does."""
    text = raw.strip()
    if definition.type is SettingType.BOOLEAN and text in {"true", "false"}:
        return text == "true"
    if definition.type is SettingType.STRING_LIST:
        return [item.strip() for item in text.split(",") if item.strip()]
    return parse_wire_value(definition, raw)


def _answer(ctx: Ctx, notice: Any, refused: list[str]) -> HTMLResponse:
    answer = fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=True, **_context(ctx))
    if refused:
        answer.headers[ERROR_CODE_HEADER] = refused[0]
    return answer


def _current(definition: Any, row: Row) -> Any:
    """The value the control was rendered with, in the type the posted text is parsed to."""
    if definition.type is SettingType.BOOLEAN:
        return row.control_value is True
    try:
        return _typed(definition, "" if row.control_value is None else str(row.control_value))
    except StagingError, ValueError:
        return None


def _area_tiles(ctx: Ctx, rows: list[Row]) -> list[AreaTile]:
    tiles = []
    for row in rows:
        definition = _definition(ctx, row.key)
        tiles.append(
            AreaTile(
                key=row.key,
                label=row.label,
                current=_current(definition, row),
                stageable=row.can_set,
                refusal_title="Already staged" if row.setting.states.staged else "",
                parse=lambda raw, definition=definition: _typed(definition, raw),
            )
        )
    return tiles


@router.post("/system/mail-server/groups/{group}")
def stage_group(group: str, ctx: Ctx, values: FormValues) -> HTMLResponse:
    refused = attempt(lambda: require_connected(ctx), "Staged", "", ctx.services.dms_connection)
    if refused.kind != "success":
        return fragment(ctx, BODY, refused, toast=True, **_context(ctx))
    rows = next((item["rows"] for item in _context(ctx)["groups"] if item["id"] == group), None)
    if rows is None:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    result = stage_area(ctx, values, _area_tiles(ctx, rows))
    answer = fragment(ctx, BODY, result.notice, stage_changed=result.staged > 0, toast=True, **_context(ctx))
    if result.code:
        answer.headers[ERROR_CODE_HEADER] = result.code
    return answer


@router.post("/system/mail-server/reset")
def stage_reset(ctx: Ctx, values: FormValues) -> HTMLResponse:
    key = first(values, "key")
    refused: list[str] = []

    def work() -> str:
        require_connected(ctx)
        _definition(ctx, key)
        try:
            ctx.services.staging.stage_reset(ctx.actor, open_draft(ctx).id, key)
        except StagingError as error:
            refused.append(error.code)
            raise
        return f"Reset of {display_label(key)} to the DMS default staged."

    return _answer(ctx, attempt(work, "Staged", "", ctx.services.dms_connection), refused)
