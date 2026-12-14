#!/usr/bin/env python3
#
# app/web/views/dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard with tiles, charts and arrangement (Requirements 32.1, 50.1 to 50.12, 51.6, 51.8)."""

from __future__ import annotations

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from app.services.dashboard import TileView, settle_tile
from app.services.dashboard_overview import CheckTimes, Overview, TrafficSummary, build_overview, with_starting_point
from app.services.read_state import REFRESH_LIMIT
from app.services.readiness import DmsConnection
from app.services.tiles import HERO_WIDGETS, LAYOUT_VERSION, OPTIONAL_TILE_IDS, TILE_IDS
from app.web import arrangement
from app.web import readiness as web_readiness
from app.web.support import Ctx, Problem, connected_read_error, fragment, page, read_view

router = APIRouter()
BODY = "web/dashboard_body.html"
TILE = "web/dashboard_tile.html"
OVERVIEW = "web/dashboard_overview_fragment.html"
_NO_PERMISSION = "You do not have permission to view the dashboard."
PAGE_STYLES = ("/static/vendor/gridstack/gridstack.min.css", "/static/css/tiles.css")
PAGE_SCRIPTS = (
    "/static/vendor/gridstack/gridstack-all.js",
    "/static/js/dashboard-layout.js",
    "/static/vendor/chartjs/chart.umd.js",
    "/static/js/dashboard-charts.js",
    "/static/js/quota-usage-chart.js",
)


def _read_error(ctx: Ctx, problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is this page's *Unknown*; *Unavailable* is the connection notice."""
    return connected_read_error(problem) if ctx.access.view else problem


def _tile_views(ctx: Ctx) -> tuple[dict[str, TileView], Problem | None]:
    views, problem = read_view(lambda: ctx.services.dashboard.tiles(ctx.actor), ctx.services.dms_connection)
    return {tile.id: tile for tile in views or ()}, _read_error(ctx, problem)


def _connection(ctx: Ctx) -> DmsConnection | None:
    """The Readiness signal; None for a role that may not view, whose answer stays the permission refusal."""
    return ctx.services.dms_connection() if ctx.access.view else None


def _refuse_read(connection: DmsConnection | None, problem: Problem | None) -> NoReturn:
    """The fragment answer for a dashboard that cannot be read: the Readiness reason, never a permission text."""
    if connection is None:
        raise HTTPException(HTTPStatus.FORBIDDEN, _NO_PERMISSION)
    reason = problem.reason if problem is not None and connection.connected else connection.reason
    raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, reason)


def _entries(ctx: Ctx) -> tuple[list[arrangement.Entry], bool]:
    user_id = ctx.principal.user_id
    if user_id is None:
        return arrangement.default_entries(), True
    resolved = ctx.services.layouts.load(user_id)
    return arrangement.entries_of(resolved.placements), resolved.is_default


def _overview(ctx: Ctx, tiles: dict[str, TileView], problem: Problem | None) -> Overview | None:
    if problem is not None:
        return None
    checked_at = datetime.now(UTC).isoformat()
    inbound, outbound, coverage = ctx.services.dashboard.traffic_totals()
    overview = build_overview(
        tiles,
        web_readiness.readiness_view(ctx),
        simulated=ctx.simulated,
        times=CheckTimes(checked_at, ctx.services.dashboard.last_successful_check()),
        traffic=TrafficSummary(inbound, outbound, coverage),
    )
    if ctx.services.drift.is_initialized():
        return overview
    return with_starting_point(overview, web_readiness.starting_point_reason(ctx))


def _context(ctx: Ctx, entries: list[arrangement.Entry], *, is_default: bool) -> dict[str, Any]:
    connection = _connection(ctx)
    # Not connected: the notice is the whole answer, so no card or tile can carry a second state word.
    missing = connection is not None and not connection.connected
    tiles, problem = ({}, None) if missing else _tile_views(ctx)
    items = [
        {"tile": tiles[entry.id], "entry": entry}
        for entry in entries
        if entry.id in tiles and entry.id in OPTIONAL_TILE_IDS
    ]
    overview = None if missing else _overview(ctx, tiles, problem)
    hero_titles = {hero.id: hero.title for hero in HERO_WIDGETS}
    heroes = arrangement.hero_entries(entries)
    return {
        "overview": overview,
        "items": items,
        "heroes": heroes,
        "hero_items": [{"tile": {"id": hero.id, "title": hero_titles[hero.id]}, "entry": hero} for hero in heroes],
        "item_defaults": {entry.id: entry for entry in arrangement.default_entries()},
        "problem": problem,
        "connection": connection,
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
    connection = _connection(ctx)
    if connection is None or not connection.connected:
        _refuse_read(connection, None)
    tiles, problem = _tile_views(ctx)
    tiles = {tile_id: settle_tile(view, pending) for tile_id, view in tiles.items()}
    overview = _overview(ctx, tiles, problem)
    if overview is None:
        _refuse_read(connection, problem)
    entries, _ = _entries(ctx)
    return fragment(
        ctx,
        OVERVIEW,
        overview=overview,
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
    connection = _connection(ctx)
    if connection is None or not connection.connected:
        _refuse_read(connection, None)
    tiles, problem = _tile_views(ctx)
    if tile_id not in tiles:
        _refuse_read(connection, problem)
    entries, _ = _entries(ctx)
    entry = next(item for item in entries if item.id == tile_id)
    return fragment(ctx, TILE, item={"tile": settle_tile(tiles[tile_id], pending), "entry": entry, "attempt": pending})
