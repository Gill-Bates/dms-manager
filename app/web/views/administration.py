#!/usr/bin/env python3
#
# app/web/views/administration.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Administration view: App users, roles, API keys, session lifetime and the Audit_Log (Requirement 32.9, 23, 26)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.audit.service import AuditFilter
from app.auth.roles import CONFIGURABLE_ROLES, Role
from app.services.data_retention import RETENTION_STEPS, TARGET_GEOIP, TARGET_LOGIN_ATTEMPTS, TARGET_METRICS, TARGETS
from app.web.change_text import format_bytes
from app.web.support import Ctx, FormValues, as_toast, attempt, first, fragment, page, raw_value, read_view
from app.web.text import display_text

router = APIRouter()
BODY = "web/administration_body.html"
AUDIT_LIMIT = 50
MINUTES_PER_HOUR = 60


TARGET_LABELS = {
    TARGET_METRICS: "dashboard metrics",
    TARGET_GEOIP: "IP geolocation databases",
    TARGET_LOGIN_ATTEMPTS: "login attempts",
}


def _data_context(ctx: Ctx) -> dict[str, Any]:
    if not ctx.access.settings:
        return {"data": None, "data_problem": None}
    overview, problem = read_view(lambda: ctx.services.data_retention.overview(ctx.actor))
    if overview is None:
        return {"data": None, "data_problem": problem}
    geoip = overview.geoip or {}
    return {
        "data": {
            "metrics_size": None if overview.metrics_bytes is None else format_bytes(overview.metrics_bytes),
            "metrics_files": overview.metrics_files,
            "metrics_days": overview.metrics_raw_days,
            "geoip": {kind: None if info is None else format_bytes(info["bytes"]) for kind, info in geoip.items()},
            "geoip_known": overview.geoip is not None,
            "attempts": overview.login_attempts,
            "attempt_days": overview.login_attempt_days,
            "steps": [(str(days), f"{days} days") for days in RETENTION_STEPS],
            "metric_steps": [
                (str(days), f"{days} days") for days in RETENTION_STEPS if days >= overview.minimum_days[TARGET_METRICS]
            ],
        },
        "data_problem": None,
    }


def _context(ctx: Ctx) -> dict[str, Any]:
    auth = ctx.services.auth
    users, users_problem = read_view(lambda: auth.list_users(ctx.principal))
    keys, keys_problem = read_view(lambda: auth.list_api_keys(ctx.principal)) if ctx.access.api_keys else (None, None)
    audit = []
    if ctx.access.audit:
        audit = ctx.services.audit.query(ctx.actor, AuditFilter(newest_first=True, limit=AUDIT_LIMIT))
    return {
        "users": [] if users is None else users,
        "user_options": [] if users is None else [(user["id"], user["name"]) for user in users],
        "keys": [] if keys is None else keys,
        "audit": audit,
        "users_problem": users_problem,
        "keys_problem": keys_problem,
        "roles": [(role.value, display_text(role.value)) for role in Role],
        "permissions": {role.value: sorted(auth.permissions_of(role)) for role in Role},
        "configurable_roles": [role.value for role in CONFIGURABLE_ROLES],
        **_data_context(ctx),
    }


def _answer(ctx: Ctx, work: Callable[[], str], title: str) -> HTMLResponse:
    notice = attempt(work, title)
    return fragment(ctx, BODY, notice, toast=as_toast(notice), **_context(ctx))


@router.get("/administration")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Administration", active="administration", **_context(ctx))


@router.post("/administration/users")
def create_user(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        name = first(values, "name")
        ctx.services.auth.create_user(
            ctx.principal,
            name,
            raw_value(values, "password"),
            Role(first(values, "role")),
            reauth_password=raw_value(values, "reauth_password") or None,
        )
        return f"User {name} was created."

    return _answer(ctx, work, "Created")


@router.post("/administration/users/role")
def set_role(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        ctx.services.auth.set_user_role(
            ctx.principal,
            int(first(values, "user_id")),
            Role(first(values, "role")),
            reauth_password=raw_value(values, "reauth_password") or None,
        )
        return "The role was changed."

    return _answer(ctx, work, "Updated")


@router.post("/administration/users/active")
def set_active(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        active = first(values, "active") == "true"
        ctx.services.auth.set_user_active(
            ctx.principal,
            int(first(values, "user_id")),
            active=active,
            reauth_password=raw_value(values, "reauth_password") or None,
        )
        return "The user was enabled." if active else "The user was disabled."

    return _answer(ctx, work, "Updated")


@router.post("/administration/session-lifetime")
def session_lifetime(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        hours = int(first(values, "hours"))
        ctx.services.auth.set_session_lifetime(
            ctx.principal, hours * MINUTES_PER_HOUR, reauth_password=raw_value(values, "reauth_password") or None
        )
        return f"The session duration is {hours} hours."

    return _answer(ctx, work, "Updated")


@router.post("/administration/data/retention")
def set_retention(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        target = first(values, "target")
        try:
            days = int(first(values, "days"))
        except ValueError:
            message = "Choose one of 7, 30, 90, 180 or 365 days."
            raise ValueError(message) from None
        ctx.services.data_retention.set_retention(ctx.actor, target, days)
        return f"The {TARGET_LABELS.get(target, target)} are kept for {days} days."

    return _answer(ctx, work, "Updated")


@router.post("/administration/data/reset")
def reset_data(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        target = first(values, "target")
        if target not in TARGETS:
            message = "Unknown data target."
            raise ValueError(message)
        ctx.services.data_retention.reset(
            ctx.principal,
            target,
            confirmed=first(values, "confirm") == "yes",
            reauth_password=raw_value(values, "reauth_password") or None,
        )
        return f"The {TARGET_LABELS[target]} were reset."

    return _answer(ctx, work, "Reset")
