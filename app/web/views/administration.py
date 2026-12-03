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
from app.web.support import Ctx, FormValues, as_toast, attempt, first, fragment, page, raw_value, read_view
from app.web.text import display_text

router = APIRouter()
BODY = "web/administration_body.html"
AUDIT_LIMIT = 50
MINUTES_PER_HOUR = 60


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
