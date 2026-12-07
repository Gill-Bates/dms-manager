#!/usr/bin/env python3
#
# app/web/views/aliases.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Alias view: forwardings, catch-all and regular-expression aliases with their targets (Requirement 32.4, 18)."""

from __future__ import annotations

import re
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.schemas.domain import AliasKind
from app.settings.registry import KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS, logical_key
from app.web.support import (
    Ctx,
    FieldError,
    FormValues,
    Problem,
    as_toast,
    attempt,
    domain_options,
    first,
    fragment,
    open_items,
    page,
    read_view,
    stage_value,
)
from app.web.views.mailboxes import require_connected

router = APIRouter()
BODY = "web/aliases_body.html"
NEW_BODY = "web/alias_new_body.html"
LIST_URL = "/ui/aliases"
NEW_ASSETS = {
    "page_styles": ["/static/css/mailbox-create.css", "/static/css/alias-create.css"],
    "page_scripts": ["/static/js/mailbox-create.js", "/static/js/alias-create.js"],
}
# The control a refusal of the source belongs to, by alias type.
_SOURCE_FIELD = {
    AliasKind.ADDRESS.value: "local_part",
    AliasKind.CATCH_ALL.value: "domain",
    AliasKind.REGEX.value: "source",
}
_SPLIT = re.compile(r"[\s,;]+")
_KEYS = {
    AliasKind.ADDRESS.value: KEY_ALIAS_TARGETS,
    AliasKind.CATCH_ALL.value: KEY_ALIAS_TARGETS,
    AliasKind.REGEX.value: KEY_REGEX_ALIAS_TARGETS,
}


def _check_kind(kind: str) -> None:
    if kind not in _KEYS:
        message = "Unknown alias type."
        raise ValueError(message)


def _key(kind: str, source: str) -> str:
    _check_kind(kind)
    return logical_key(_KEYS[kind], source)


def _read_error(problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is this page's *Unknown*, never *Unavailable* (DMS-STATUS-002)."""
    if problem is None or problem.state != "unavailable":
        return problem
    return Problem("unknown", problem.reason, problem.status)


def _context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    view, problem = None, None
    if connection.connected:
        view, problem = read_view(lambda: ctx.services.views.aliases(ctx.actor), ctx.services.dms_connection)
        problem = _read_error(problem)
    staged = open_items(ctx)
    rows = []
    for alias in [] if view is None else sorted(view.data, key=lambda a: (a.kind.value, a.source)):
        item = staged.get(_key(alias.kind.value, alias.source))
        rows.append(
            {
                "source": alias.source,
                "kind": alias.kind.value,
                "targets": alias.targets,
                "removal_staged": item is not None and item.new_value == [],
                "targets_staged": item.new_value if item is not None and item.new_value else None,
            }
        )
    return {"connection": connection, "rows": rows, "problem": problem, "status": None if view is None else view.status}


@router.get("/aliases")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Aliases", active="aliases", **_context(ctx))


def _answer(ctx: Ctx, work: Callable[[], str]) -> HTMLResponse:
    notice = attempt(work, "Staged", "source", ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=as_toast(notice), **_context(ctx))


def _new_context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    domains, domain_problem = domain_options(ctx) if connection.connected else ([], None)
    return {"connection": connection, "domains": domains, "domain_problem": domain_problem}


@router.get("/aliases/new")
def new(ctx: Ctx) -> Response:
    if not ctx.access.stage:
        return RedirectResponse(LIST_URL, status_code=HTTPStatus.SEE_OTHER)
    return page(ctx, NEW_BODY, title="Create alias", active="aliases", **NEW_ASSETS, **_new_context(ctx))


def _submitted_source(values: dict[str, list[str]], kind: str) -> str:
    """The alias source: composed from the address parts where the form sends them, else the free-text field."""
    if kind == AliasKind.ADDRESS.value and "local_part" in values:
        local, domain = first(values, "local_part"), first(values, "domain")
        if not local or "@" in local:
            message = "Enter only the part of the address before the @."
            raise FieldError(message, "local_part")
        if not domain:
            message = "Select a domain."
            raise FieldError(message, "domain")
        return f"{local}@{domain}".lower()
    if kind == AliasKind.CATCH_ALL.value and "domain" in values:
        domain = first(values, "domain")
        if not domain:
            message = "Select a domain."
            raise FieldError(message, "domain")
        return f"@{domain}".lower()
    return first(values, "source")


@router.post("/aliases/set")
def set_alias(ctx: Ctx, values: FormValues) -> HTMLResponse:
    kind = first(values, "kind")
    stayed = first(values, "after") == "new"

    def work() -> str:
        require_connected(ctx)
        _check_kind(kind)
        source = _submitted_source(values, kind)
        targets = [target.lower() for target in _SPLIT.split(first(values, "targets")) if target]
        if not targets:
            message = "At least one recipient is required. Use Remove alias to remove it."
            raise FieldError(message, "targets")
        stage_value(ctx, _key(kind, source), targets)
        return f"Alias {source} change staged."

    notice = attempt(work, "Staged", _SOURCE_FIELD.get(kind, "source"), ctx.services.dms_connection)
    staged = notice.kind == "success"
    if not staged or stayed:
        return fragment(ctx, NEW_BODY, notice, stage_changed=staged, toast=as_toast(notice), **_new_context(ctx))
    response = fragment(ctx, BODY, notice, stage_changed=True, toast=True, **_context(ctx))
    response.headers["HX-Push-Url"] = LIST_URL
    return response


@router.post("/aliases/remove")
def remove(ctx: Ctx, values: FormValues) -> HTMLResponse:
    source = first(values, "source")

    def work() -> str:
        require_connected(ctx)
        stage_value(ctx, _key(first(values, "kind"), source), [])
        return f"Removal of alias {source} staged."

    return _answer(ctx, work)
