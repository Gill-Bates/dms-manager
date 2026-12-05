#!/usr/bin/env python3
#
# app/web/views/dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard with tiles, charts and arrangement (Requirements 32.1, 50.1 to 50.12, 51.6, 51.8)."""

from __future__ import annotations

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from app.services.dashboard import TileView, settle_tile
from app.services.dashboard_overview import CheckTimes, TrafficSummary, build_overview
from app.services.read_state import REFRESH_LIMIT
from app.services.tiles import HERO_WIDGETS, LAYOUT_VERSION, OPTIONAL_TILE_IDS, TILE_IDS
from app.web import arrangement
from app.web import readiness as web_readiness
from app.web.support import Ctx, fragment, page, read_view

router = APIRouter()
BODY = "web/dashboard_body.html"
TILE = "web/dashboard_tile.html"
OVERVIEW = "web/dashboard_overview_fragment.html"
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


def _overview(ctx: Ctx, tiles: dict[str, TileView], problem: Any) -> tuple[Any, str]:
    checked_at = datetime.now(UTC).isoformat()
    if problem is not None:
        return None, checked_at
    inbound, outbound, coverage = ctx.services.dashboard.traffic_totals()
    overview = build_overview(
        tiles,
        web_readiness.readiness_view(ctx),
        simulated=ctx.simulated,
        times=CheckTimes(checked_at, ctx.services.dashboard.last_successful_check()),
        traffic=TrafficSummary(inbound, outbound, coverage),
    )
    return overview, checked_at


def _context(ctx: Ctx, entries: list[arrangement.Entry], *, is_default: bool) -> dict[str, Any]:
    tiles, problem = _tile_views(ctx)
    items = [
        {"tile": tiles[entry.id], "entry": entry}
        for entry in entries
        if entry.id in tiles and entry.id in OPTIONAL_TILE_IDS
    ]
    overview, checked_at = _overview(ctx, tiles, problem)
    hero_titles = {hero.id: hero.title for hero in HERO_WIDGETS}
    heroes = arrangement.hero_entries(entries)
    return {
        "overview": overview,
        "checked_at": checked_at,
        "items": items,
        "heroes": heroes,
        "hero_items": [{"tile": {"id": hero.id, "title": hero_titles[hero.id]}, "entry": hero} for hero in heroes],
        "item_defaults": {entry.id: entry for entry in arrangement.default_entries()},
        "problem": problem,
        "is_default": is_default,
        "height_choices": arrangement.HEIGHT_CHOICES,
        "page_styles": PAGE_STYLES,
        "page_scripts": PAGE_SCRIPTS,
        "layout_version": LAYOUT_VERSION,
    }


@router.get("/dashboard")
def show(ctx: Ctx) -> HTMLResponse:
    entries, is_default = _entries(ctx)
    return page(ctx, BODY, title="Dashboard", active="dashboard", **_context(ctx, entries, is_default=is_default))


@router.get("/dashboard/overview")
def overview_fragment(ctx: Ctx, pending: Annotated[int, Query(ge=0, le=REFRESH_LIMIT)] = 0) -> HTMLResponse:
    """Header and core cards as an HTMX fragment, so the page time and the card values stay current."""
    tiles, problem = _tile_views(ctx)
    tiles = {tile_id: settle_tile(view, pending) for tile_id, view in tiles.items()}
    overview, checked_at = _overview(ctx, tiles, problem)
    if overview is None:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "The dashboard could not be read.")
    entries, _ = _entries(ctx)
    return fragment(
        ctx,
        OVERVIEW,
        overview=overview,
        checked_at=checked_at,
        heroes=arrangement.hero_entries(entries),
        overview_attempt=pending,
    )


@router.get("/dashboard/tiles/{tile_id}")
def tile(ctx: Ctx, tile_id: str, pending: Annotated[int, Query(ge=0, le=REFRESH_LIMIT)] = 0) -> HTMLResponse:
    """One tile as an HTMX fragment; the value comes from the same Service_Layer function as the API.

    ``pending`` counts the bounded refreshes of a first read; once they are used up the tile no longer shows Analyzing.
    """
    if tile_id not in TILE_IDS:
        raise HTTPException(HTTPStatus.NOT_FOUND, "Unknown widget.")
    tiles, _problem = _tile_views(ctx)
    entries, _ = _entries(ctx)
    entry = next(item for item in entries if item.id == tile_id)
    if tile_id not in tiles:
        raise HTTPException(HTTPStatus.FORBIDDEN, "You do not have permission to view this widget.")
    return fragment(ctx, TILE, item={"tile": settle_tile(tiles[tile_id], pending), "entry": entry, "attempt": pending})
