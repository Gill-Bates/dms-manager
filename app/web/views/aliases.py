#!/usr/bin/env python3
#
# app/web/views/aliases.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Alias view: forwardings, catch-all and regular-expression aliases with their targets (Requirement 32.4, 18)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.schemas.domain import AliasKind
from app.settings.registry import KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS, logical_key
from app.web.support import (
    Ctx,
    FormValues,
    as_toast,
    attempt,
    first,
    fragment,
    open_items,
    page,
    read_view,
    stage_value,
)

router = APIRouter()
BODY = "web/aliases_body.html"
_SPLIT = re.compile(r"[\s,;]+")
_KEYS = {
    AliasKind.ADDRESS.value: KEY_ALIAS_TARGETS,
    AliasKind.CATCH_ALL.value: KEY_ALIAS_TARGETS,
    AliasKind.REGEX.value: KEY_REGEX_ALIAS_TARGETS,
}


def _key(kind: str, source: str) -> str:
    template = _KEYS.get(kind)
    if template is None:
        message = "Unknown alias type."
        raise ValueError(message)
    return logical_key(template, source)


def _context(ctx: Ctx) -> dict[str, Any]:
    view, problem = read_view(lambda: ctx.services.views.aliases(ctx.actor))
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
    return {"rows": rows, "problem": problem, "status": None if view is None else view.status}


@router.get("/aliases")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Aliases", active="aliases", **_context(ctx))


def _answer(ctx: Ctx, work: Callable[[], str]) -> HTMLResponse:
    notice = attempt(work, "Staged", "source")
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=as_toast(notice), **_context(ctx))


@router.post("/aliases/set")
def set_alias(ctx: Ctx, values: FormValues) -> HTMLResponse:
    source = first(values, "source")
    kind = first(values, "kind")

    def work() -> str:
        targets = [target.lower() for target in _SPLIT.split(first(values, "targets")) if target]
        if not targets:
            message = "At least one recipient is required. Use Remove alias to remove it."
            raise ValueError(message)
        stage_value(ctx, _key(kind, source), targets)
        return f"Alias {source} is staged; DMS remains unchanged until apply."

    return _answer(ctx, work)


@router.post("/aliases/remove")
def remove(ctx: Ctx, values: FormValues) -> HTMLResponse:
    source = first(values, "source")

    def work() -> str:
        stage_value(ctx, _key(first(values, "kind"), source), [])
        return f"Removal of alias {source} is staged."

    return _answer(ctx, work)
