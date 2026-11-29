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

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.schemas.domain import AliasKind
from app.settings.registry import KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS
from app.web.support import Ctx, attempt, first, form_values, fragment, open_items, page, read_view, stage_value

router = APIRouter()
BODY = "web/aliases_body.html"
_SPLIT = re.compile(r"[\s,;]+")
_KEYS = {AliasKind.REGEX.value: KEY_REGEX_ALIAS_TARGETS, "other": KEY_ALIAS_TARGETS}
_PLACEHOLDERS = {AliasKind.REGEX.value: "<pattern>", "other": "<alias>"}


def _key(kind: str, source: str) -> str:
    group = AliasKind.REGEX.value if kind == AliasKind.REGEX.value else "other"
    return _KEYS[group].replace(_PLACEHOLDERS[group], source)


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
    notice = attempt(work, "Staged")
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", **_context(ctx))


@router.post("/aliases/set")
async def set_alias(request: Request, ctx: Ctx) -> HTMLResponse:
    values = await form_values(request)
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
async def remove(request: Request, ctx: Ctx) -> HTMLResponse:
    values = await form_values(request)
    source = first(values, "source")

    def work() -> str:
        stage_value(ctx, _key(first(values, "kind"), source), [])
        return f"Removal of alias {source} is staged."

    return _answer(ctx, work)
