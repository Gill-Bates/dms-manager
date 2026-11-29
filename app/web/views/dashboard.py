#!/usr/bin/env python3
#
# app/web/views/dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard with tiles, charts and arrangement (Requirements 32.1, 50.1 to 50.12, 51.6, 51.8)."""

from __future__ import annotations

from dataclasses import asdict
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from app.services.dashboard import TileView
from app.services.tiles import LAYOUT_VERSION, TILE_IDS
from app.web import arrangement
from app.web.support import Ctx, FormValues, Notice, attempt, first, fragment, page, read_view

router = APIRouter()
BODY = "web/dashboard_body.html"
TILE = "web/dashboard_tile.html"
ARRANGE = "web/dashboard_arrange.html"
HOME = "/ui/dashboard"
ACTION_SAVE = "save"
ACTION_RESET = "reset"
MOVE_FIELD = "move"
PAGE_STYLES = ("/static/vendor/gridstack/gridstack.min.css", "/static/css/tiles.css")
PAGE_SCRIPTS = (
    "/static/vendor/gridstack/gridstack-all.js",
    "/static/js/dashboard-layout.js",
    "/static/vendor/chartjs/chart.umd.js",
    "/static/js/dashboard-charts.js",
    "/static/js/quota-usage-chart.js",
)


def _tile_views(ctx: Ctx) -> tuple[dict[str, TileView], Any]:
    views, problem = read_view(lambda: ctx.services.dashboard.tiles(ctx.actor))
    return {tile.id: tile for tile in views or ()}, problem


def _entries(ctx: Ctx) -> tuple[list[arrangement.Entry], bool]:
    user_id = ctx.principal.user_id
    if user_id is None:
        return arrangement.default_entries(), True
    resolved = ctx.services.layouts.load(user_id)
    return arrangement.entries_of(resolved.placements), resolved.is_default


def _context(ctx: Ctx, entries: list[arrangement.Entry], *, is_default: bool) -> dict[str, Any]:
    tiles, problem = _tile_views(ctx)
    items = [{"tile": tiles[entry.id], "entry": entry} for entry in entries if entry.id in tiles]
    return {
        "items": items,
        "item_defaults": {entry.id: entry for entry in arrangement.default_entries()},
        "problem": problem,
        "is_default": is_default,
        "width_choices": arrangement.WIDTH_CHOICES,
        "height_choices": arrangement.HEIGHT_CHOICES,
        "grid_columns": arrangement.GRID_COLUMNS,
        "page_styles": PAGE_STYLES,
        "page_scripts": PAGE_SCRIPTS,
        "layout_version": LAYOUT_VERSION,
    }


@router.get("/dashboard")
def show(ctx: Ctx) -> HTMLResponse:
    entries, is_default = _entries(ctx)
    return page(ctx, BODY, title="Dashboard", active="dashboard", **_context(ctx, entries, is_default=is_default))


@router.get("/dashboard/tiles/{tile_id}")
def tile(ctx: Ctx, tile_id: str) -> HTMLResponse:
    """One tile as an HTMX fragment; the value comes from the same Service_Layer function as the API."""
    if tile_id not in TILE_IDS:
        raise HTTPException(HTTPStatus.NOT_FOUND, "Unknown widget.")
    tiles, _problem = _tile_views(ctx)
    entries, _ = _entries(ctx)
    entry = next(item for item in entries if item.id == tile_id)
    if tile_id not in tiles:
        raise HTTPException(HTTPStatus.FORBIDDEN, "You do not have permission to view this widget.")
    return fragment(ctx, TILE, item={"tile": tiles[tile_id], "entry": entry})


@router.post("/dashboard/layout")
def arrange(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """The keyboard form: visibility, size and order per tile, saved or reset without any script."""
    action = first(values, "action")
    entries, _ = _entries(ctx)
    user_id = ctx.principal.user_id

    def work() -> str:
        nonlocal entries
        if user_id is None:
            message = "A dashboard layout belongs to an app user."
            raise ValueError(message)
        if action == ACTION_RESET:
            ctx.services.layouts.reset(ctx.actor, user_id)
            entries = arrangement.default_entries()
            return "The standard layout applies again."
        submitted = arrangement.entries_from_form(entries, values)
        move_request = first(values, MOVE_FIELD)
        if move_request:
            tile_id, _, direction = move_request.partition(":")
            submitted = arrangement.move(submitted, tile_id, direction)
        placements = ctx.services.layouts.save(
            ctx.actor, user_id, LAYOUT_VERSION, [asdict(item) for item in arrangement.flow(submitted)]
        )
        entries = arrangement.entries_of(placements)
        return "The dashboard layout was saved."

    notice: Notice = attempt(work, "Customize dashboard")
    if notice.kind == "success":
        # The grid holds the chart canvases, so it is reloaded as a page and never swapped as a fragment.
        return HTMLResponse(status_code=HTTPStatus.OK, headers={"HX-Redirect": HOME})
    return fragment(ctx, ARRANGE, notice, **_context(ctx, entries, is_default=False))
