#!/usr/bin/env python3
#
# tests/web/test_dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard view: tiles, fragments, chart markup and the arrangement form (Requirements 50.1 to 50.12, 51.6)."""

from __future__ import annotations

import re
from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient

from app.auth.roles import Role
from app.services.dashboard_layout import validate_layout
from app.services.tiles import LAYOUT_VERSION, TILE_IDS, TILES, TileKind
from app.web import arrangement
from tests.api.support import ORIGIN, ApiWorld, build_world
from tests.web.test_views import CREDENTIAL, Browser

CHART_IDS = tuple(tile.id for tile in TILES if tile.kind is TileKind.CHART and tile.id != "quota-usage")
METRIC_IDS = tuple(tile.id for tile in TILES if tile.kind is TileKind.METRIC)


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": None}, users={"viewer": Role.READ_ONLY})


def _slots(html: str) -> list[str]:
    return re.findall(r'data-tile-slot="([^"]+)"', html)


def _tag(html: str, marker: str) -> str:
    start = html.rindex("<", 0, html.index(marker))
    return html[start : html.index(">", start) + 1]


def test_dashboard_needs_a_session(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    for path in ("/ui/dashboard", "/ui/dashboard/tiles/mailboxes"):
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code == HTTPStatus.SEE_OTHER
        assert answer.headers["location"] == "/ui/login"


def test_standard_layout_shows_every_tile_and_only_the_central_offline_indicator(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    assert _slots(html) == list(TILE_IDS)
    assert "Using the default layout" in html
    assert 'aria-current="page"' in html
    assert 'class="col-12 col-lg-3 grid-stack-item"' in html
    assert html.count("DMS offline") == 1
    assert "Simulated" not in html
    assert 'gs-id="mailboxes" gs-x="0" gs-y="0" gs-w="3" gs-h="1"' in html
    assert "data-dashboard-edit hidden" in html
    assert 'data-dialog-open="dashboard-widgets"' in html
    assert "/static/vendor/gridstack/gridstack-all.js" in html
    assert "/static/vendor/gridstack/gridstack.min.css" in html
    assert "/static/js/dashboard-charts.js" in html
    assert "/static/vendor/chartjs/chart.umd.js" in html
    assert "style=" not in html


def test_unavailable_chart_tile_renders_a_placeholder_with_its_reason_and_no_canvas(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    card = html[html.index('id="tile-quota-usage"') :]
    placeholder = card[card.index("tile-placeholder") : card.index("tile-source")]
    assert 'aria-hidden="true">insert_chart' in placeholder
    assert "<canvas" not in placeholder
    assert re.search(r'class="tile-empty">[^<]+</p>', placeholder)


@pytest.mark.parametrize("tile_id", METRIC_IDS)
def test_metric_tiles_refresh_themselves_through_htmx(world: ApiWorld, tile_id: str) -> None:
    tag = _tag(Browser(world).get("/ui/dashboard").text, f'id="tile-{tile_id}"')
    assert f'hx-get="/ui/dashboard/tiles/{tile_id}"' in tag
    assert "every 15s" not in tag
    assert "dms-dashboard-poll from:body" in tag
    assert "dms-live-sync from:body" in tag
    assert 'hx-swap="outerHTML"' in tag


@pytest.mark.parametrize("tile_id", CHART_IDS)
def test_chart_canvas_is_outside_every_htmx_target(world: ApiWorld, tile_id: str) -> None:
    html = Browser(world).get("/ui/dashboard").text
    card = html[html.index(f'id="tile-{tile_id}"') :]
    card = card[: card.index("</article>")]
    assert f'<canvas id="chart-{tile_id}"' in card
    assert "hx-" not in card
    assert 'data-chart-url="/api/v1/metrics/timeseries"' in card
    assert 'data-chart-metrics="mail.inbound,mail.outbound"' in card
    assert 'data-chart-summary role="status"' in card
    assert not re.search(r'hx-target="[^"]*(?:#dashboard-grid|#tile-)', html)


def test_tile_fragment_is_one_card_without_the_page(world: ApiWorld) -> None:
    answer = Browser(world).get("/ui/dashboard/tiles/mailboxes", **{"HX-Request": "true"})
    assert answer.status_code == HTTPStatus.OK
    assert answer.text.lstrip().startswith("<article")
    assert answer.text.count("<article") == 1
    assert re.search(r"Mailboxes across <span[^>]*data-number=\"1\"[^>]*>1</span> domains", answer.text, re.IGNORECASE)
    assert "<html" not in answer.text


def test_unknown_tile_is_a_404(world: ApiWorld) -> None:
    assert Browser(world).get("/ui/dashboard/tiles/nope").status_code == HTTPStatus.NOT_FOUND


def test_pending_changes_tile_names_the_wait_and_links_the_review(world: ApiWorld) -> None:
    browser = Browser(world)
    before = browser.get("/ui/dashboard/tiles/pending-changes").text
    assert "No staged changes" in before
    assert 'href="/ui/changes"' in before
    assert (
        browser.post("/ui/mailboxes/create", address="carl@example.org", password=CREDENTIAL).status_code
        == HTTPStatus.OK
    )
    after = browser.get("/ui/dashboard/tiles/pending-changes").text
    assert "awaiting review and apply" in after
    assert 'href="/ui/changes"' in after


def test_drift_tile_links_the_drift_view(world: ApiWorld) -> None:
    answer = Browser(world).get("/ui/dashboard/tiles/drift").text
    assert 'href="/ui/drift"' in answer
    assert "Not checked yet" in answer


def test_widget_editor_is_integrated_and_has_a_keyboard_alternative(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    form = html[html.index('id="arrange-form"') :]
    assert '<dialog class="ui-modal dashboard-widgets" id="dashboard-widgets"' in html
    assert "data-dashboard-pointer-hint hidden" in html
    for tile_id in TILE_IDS:
        assert f'id="visible-{tile_id}"' in form
        assert f'name="w_{tile_id}"' in form
        assert f'name="h_{tile_id}"' in form
        assert f'value="{tile_id}:up"' in form
        assert f'value="{tile_id}:down"' in form
    assert "Move up" in form
    assert "Move down" in form
    assert "Done" in html
    assert "Reset layout" in html
    assert f'data-layout-version="{LAYOUT_VERSION}"' in form


def test_layout_form_saves_visibility_size_and_order_and_reset_restores_the_default(world: ApiWorld) -> None:
    browser = Browser(world)
    fields = {"order": list(TILE_IDS), "visible": [t for t in TILE_IDS if t != "queue"], "w_mailboxes": "6"}
    saved = browser.post("/ui/dashboard/layout", action="save", move="mailboxes:down", **fields)
    assert saved.status_code == HTTPStatus.OK
    assert saved.headers["HX-Redirect"] == "/ui/dashboard"
    html = browser.get("/ui/dashboard").text
    assert _slots(html)[:3] == ["queue", "mailboxes", "spam-rate"]
    assert "Using the default layout" not in html
    assert re.search(r'<div class="col-12 col-lg-6 grid-stack-item" data-tile-slot="mailboxes"', html)
    assert re.search(r'data-tile-slot="queue"[^>]*\shidden(?:>|\s)', html)
    stored = world.services.layouts.load(1)
    assert not stored.is_default
    validate_layout(LAYOUT_VERSION, [vars(item) for item in stored.placements])
    reset = browser.post("/ui/dashboard/layout", action="reset")
    assert reset.headers["HX-Redirect"] == "/ui/dashboard"
    assert world.services.layouts.load(1).is_default
    assert _slots(browser.get("/ui/dashboard").text) == list(TILE_IDS)


def test_layout_form_ignores_unknown_ids_and_out_of_range_sizes(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post(
        "/ui/dashboard/layout",
        action="save",
        order=["ghost", *TILE_IDS],
        visible=list(TILE_IDS),
        w_mailboxes="99",
        h_mailboxes="x",
    )
    assert answer.headers["HX-Redirect"] == "/ui/dashboard"
    assert _slots(browser.get("/ui/dashboard").text) == list(TILE_IDS)
    assert re.search(
        r'class="col-12 col-lg-3 grid-stack-item" data-tile-slot="mailboxes"', browser.get("/ui/dashboard").text
    )


def test_flow_wraps_at_twelve_columns_and_hidden_tiles_take_no_space() -> None:
    entries = [
        arrangement.Entry("a", 8, 2),
        arrangement.Entry("b", 4, 1),
        arrangement.Entry("c", 6, 1, hidden=True),
        arrangement.Entry("d", 4, 1),
    ]
    placed = {item.id: (item.x, item.y) for item in arrangement.flow(entries)}
    assert placed == {"a": (0, 0), "b": (8, 0), "c": (0, 2), "d": (0, 2)}


def test_ordered_keeps_a_hidden_tile_before_the_tile_that_took_its_slot() -> None:
    entries = arrangement.default_entries()
    entries[1] = arrangement.Entry(entries[1].id, entries[1].w, entries[1].h, hidden=True)
    again = arrangement.entries_of(arrangement.flow(entries))
    assert [item.id for item in again] == [item.id for item in entries]


def test_move_swaps_neighbours_and_stops_at_the_ends() -> None:
    entries = arrangement.default_entries()
    ids = [item.id for item in entries]
    assert [item.id for item in arrangement.move(entries, ids[1], "up")][:2] == [ids[1], ids[0]]
    assert arrangement.move(entries, ids[0], "up") == entries
    assert arrangement.move(entries, ids[-1], "down") == entries
    assert arrangement.move(entries, "ghost", "up") == entries


def test_traffic_tile_has_an_accessible_range_selector_with_the_five_ranges(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    card = html[html.index('id="tile-traffic-24h"') :]
    card = card[: card.index("</article>")]
    assert 'role="group" aria-label="Time range"' in card
    ranges = re.findall(
        r'<button type="button" class="tile-range-button" data-chart-range="([^"]+)" aria-pressed="([^"]+)"',
        card,
    )
    assert ranges == [("24h", "true"), ("7d", "false"), ("30d", "false"), ("90d", "false"), ("1y", "false")]


@pytest.mark.parametrize("range_", ["2d", "", "24H", "1y; drop"])
def test_an_unknown_range_is_refused_by_the_timeseries_api(world: ApiWorld, range_: str) -> None:
    response = Browser(world).get(f"/api/v1/metrics/timeseries?metric=mail.inbound&range={range_}")
    assert response.status_code in {400, 422}
