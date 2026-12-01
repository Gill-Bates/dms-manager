#!/usr/bin/env python3
#
# tests/web/test_dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard view: tiles, fragments, chart markup and the arrangement form (Requirements 50.1 to 50.12, 51.6)."""

from __future__ import annotations

import dataclasses
import re
from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient

from app.adapters.base import Availability
from app.auth.roles import Role
from app.db.sqlite.repositories import DriftRepository
from app.schemas.capabilities import Capability
from app.services.dashboard_layout import validate_layout
from app.services.dashboard_overview import CheckTimes, TrafficSummary, build_overview
from app.services.readiness import assess
from app.services.tiles import LAYOUT_VERSION, OPTIONAL_TILE_IDS, TILE_IDS, TILES, TileKind
from app.web import arrangement
from app.web.support import MAX_FORM_FIELDS, TEMPLATES
from tests.api.support import ORIGIN, ApiWorld, build_world
from tests.services.test_dashboard_overview import CHECKED_AT, OBSERVED, tiles_of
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


def _slot_tags(html: str) -> dict[str, str]:
    return {tile_id: _tag(html, f'data-tile-slot="{tile_id}"') for tile_id in _slots(html)}


def test_standard_layout_keeps_the_optional_tiles_hidden_and_only_the_central_offline_indicator(
    world: ApiWorld,
) -> None:
    html = Browser(world).get("/ui/dashboard").text
    assert _slots(html) == list(OPTIONAL_TILE_IDS)
    assert all(re.search(r"\shidden>$", tag) for tag in _slot_tags(html).values())
    assert 'aria-current="page"' in html
    assert html.count("DMS offline") == 1
    assert "Simulated" not in html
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
    placeholder = card[card.index("tile-placeholder") : card.index("</article>")]
    assert 'aria-hidden="true">insert_chart' in placeholder
    assert "<canvas" not in placeholder
    assert re.search(r'class="tile-empty">[^<]+</p>', placeholder)


@pytest.mark.parametrize("tile_id", METRIC_IDS)
def test_metric_tiles_refresh_themselves_through_htmx(world: ApiWorld, tile_id: str) -> None:
    html = Browser(world).get(f"/ui/dashboard/tiles/{tile_id}", **{"HX-Request": "true"}).text
    tag = _tag(html, f'id="tile-{tile_id}"')
    assert f'hx-get="/ui/dashboard/tiles/{tile_id}"' in tag
    assert "every 15s" not in tag
    assert "dms-dashboard-poll from:body" in tag
    assert "dms-live-sync from:body" in tag
    assert 'hx-swap="outerHTML"' in tag
    assert "tile-source" not in html
    assert "ui-status" not in html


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
    assert 'id="visible-mailboxes"' not in form
    for tile_id in OPTIONAL_TILE_IDS:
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
    fields = {
        "order": list(TILE_IDS),
        "visible": ["spam-rate", "quota-usage"],
        "w_spam-rate": "6",
    }
    saved = browser.post("/ui/dashboard/layout", action="save", move="spam-rate:down", **fields)
    assert saved.status_code == HTTPStatus.OK
    assert saved.headers["HX-Redirect"] == "/ui/dashboard"
    html = browser.get("/ui/dashboard").text
    tags = _slot_tags(html)
    assert re.search(r"\shidden>$", tags["traffic-24h"])
    assert not re.search(r"\shidden>$", tags["spam-rate"])
    assert not re.search(r"\shidden>$", tags["quota-usage"])
    assert re.search(r'<div class="col-12 col-lg-6 grid-stack-item" data-tile-slot="spam-rate"', html)
    stored = world.services.layouts.load(1)
    assert not stored.is_default
    validate_layout(LAYOUT_VERSION, [vars(item) for item in stored.placements])
    reset = browser.post("/ui/dashboard/layout", action="reset")
    assert reset.headers["HX-Redirect"] == "/ui/dashboard"
    assert world.services.layouts.load(1).is_default
    assert _slots(browser.get("/ui/dashboard").text) == list(OPTIONAL_TILE_IDS)


def test_layout_form_ignores_unknown_ids_and_out_of_range_sizes(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post(
        "/ui/dashboard/layout",
        action="save",
        order=["ghost", *TILE_IDS],
        visible=list(OPTIONAL_TILE_IDS),
        **{"w_spam-rate": "99", "h_spam-rate": "x"},
    )
    assert answer.headers["HX-Redirect"] == "/ui/dashboard"
    html = browser.get("/ui/dashboard").text
    assert _slots(html) == list(OPTIONAL_TILE_IDS)
    assert re.search(r'class="col-12 col-lg-4 grid-stack-item" data-tile-slot="spam-rate"', html)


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


@pytest.mark.parametrize("direction", ["", "sideways", "UP", "left"])
def test_move_refuses_an_unknown_direction(direction: str) -> None:
    entries = arrangement.default_entries()
    with pytest.raises(ValueError, match="direction"):
        arrangement.move(entries, entries[1].id, direction)


def test_the_layout_form_answers_an_unknown_move_direction_with_a_notice_and_saves_nothing(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post("/ui/dashboard/layout", action="save", move=f"{TILE_IDS[1]}:sideways", order=list(TILE_IDS))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "unknown move direction" in answer.text
    assert "HX-Redirect" not in answer.headers


def test_a_form_with_too_many_fields_is_refused_before_it_is_parsed_into_values(world: ApiWorld) -> None:
    browser = Browser(world)
    flood = {f"field{index}": "x" for index in range(MAX_FORM_FIELDS + 1)}
    answer = browser.post("/ui/dashboard/layout", action="save", **flood)
    assert answer.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE


def test_the_real_layout_form_stays_far_below_the_field_limit() -> None:
    fields = {"action": "save", "order": list(TILE_IDS), "visible": list(TILE_IDS)}
    fields |= {f"{prefix}_{tile}": "1" for tile in TILE_IDS for prefix in ("w", "h")}
    assert sum(len(value) if isinstance(value, list) else 1 for value in fields.values()) * 5 < MAX_FORM_FIELDS


def test_traffic_tile_has_an_accessible_range_selector_with_the_five_ranges(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    card = html[html.index('id="tile-traffic-24h"') :]
    card = card[: card.index("</article>")]
    assert 'role="group" aria-label="Time range"' in card
    ranges = re.findall(
        r'<button type="button" class="tile-range-button ui-segmented-option"'
        r' data-chart-range="([^"]+)" aria-pressed="([^"]+)"',
        card,
    )
    assert ranges == [("24h", "true"), ("7d", "false"), ("30d", "false"), ("90d", "false"), ("1y", "false")]


@pytest.mark.parametrize("range_", ["2d", "", "24H", "1y; drop"])
def test_an_unknown_range_is_refused_by_the_timeseries_api(world: ApiWorld, range_: str) -> None:
    response = Browser(world).get(f"/api/v1/metrics/timeseries?metric=mail.inbound&range={range_}")
    assert response.status_code in {400, 422}


def _queue_tile(world: ApiWorld) -> str:
    return Browser(world).get("/ui/dashboard/tiles/queue").text


def test_the_queue_tile_links_to_the_queue_page_and_shows_total_and_deferred(world: ApiWorld) -> None:
    world.adapter.state.queue = (7, 4, 2, 1)

    html = _queue_tile(world)

    assert 'data-queue-state="known"' in html
    assert re.search(r'data-queue-tile-value><span[^>]*data-number="7"', html)
    assert re.search(r'data-number="4">4</span> deferred', html)
    assert 'href="/ui/queue"' in html


def test_the_queue_tile_shows_a_real_zero_only_for_a_complete_empty_reading(world: ApiWorld) -> None:
    world.adapter.state.queue = (0, 0, 0, 0)

    html = _queue_tile(world)

    assert 'data-queue-state="zero"' in html
    assert re.search(r'data-queue-tile-value><span[^>]*data-number="0"', html)


def test_an_unreadable_queue_shows_unknown_on_the_tile_and_no_number(world: ApiWorld) -> None:
    world.adapter.state.queue = None

    html = _queue_tile(world)

    assert 'data-queue-state="unknown"' in html
    assert "data-queue-tile-value" not in html
    assert re.search(r"data-queue-tile-empty>\s*Unknown\s*<", html)


def test_an_unsupported_queue_shows_not_supported_on_the_tile(world: ApiWorld) -> None:
    world.adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
    world.refresh()

    html = _queue_tile(world)

    assert 'data-tile-state="unavailable"' in html
    assert "data-queue-tile-value" not in html
    assert "tile-empty" in html


def test_a_stale_queue_reading_is_marked_outdated_on_the_tile(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.adapter.state.queue = (5, 2, 3, 0)
    views = world.services.views
    current = views.queue_status
    monkeypatch.setattr(views, "queue_status", lambda actor: dataclasses.replace(current(actor), stale=True))

    html = _queue_tile(world)

    assert 'data-queue-state="stale"' in html
    assert "Outdated." in html
    assert re.search(r'data-number="2">2</span> deferred', html)


GREEN_MARKERS = ("ui-status-success", "overview-state-healthy", "overview-tone-healthy")


def _overview_html(html: str) -> str:
    start = html.index('<section class="overview-status')
    return html[start : html.index('<section class="row g-3 dashboard-grid"')]


def test_default_dashboard_on_a_partial_state_is_verification_pending_with_one_action(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    overview = _overview_html(html)
    assert 'data-overview-state="verification_pending"' in overview
    assert "Mail system status: <span data-overview-label>Verification pending</span>" in overview
    assert "Page updated:" in overview
    assert "Last check:" not in overview
    assert overview.count("ui-button-primary") == 1
    assert 'href="/ui/system/services"' in overview
    assert "Available" not in html
    assert not any(marker in overview for marker in GREEN_MARKERS)
    assert "Source:" not in html
    assert "ui-status" not in overview
    assert re.findall(r'data-card="([^"]+)"', overview) == [
        "system",
        "mail-flow",
        "open-issues",
        "mailboxes",
    ]
    assert "<canvas" not in overview
    assert "<table" not in overview
    assert "readiness-banner" not in html


def test_default_dashboard_lists_data_gaps_with_links_to_the_fix(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    gaps = html[html.index("data-overview-gaps") : html.index('<section class="row g-3 dashboard-grid"')]
    assert "Some data is not available yet" in gaps
    assert re.findall(r'data-gap="([^"]+)"', gaps)
    assert 'href="/ui/mailboxes#quota"' in gaps
    assert len(re.findall(r'<a [^>]*href="/ui/', gaps)) == len(re.findall(r"data-gap=", gaps))


def test_default_dashboard_hides_the_optional_tiles_in_the_first_view(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    assert all(re.search(r"\shidden>$", tag) for tag in _slot_tags(html).values())
    visible = html[: html.index('<section class="row g-3 dashboard-grid"')]
    assert "<canvas" not in visible
    assert "<table" not in visible
    assert "data-chart" not in visible


def test_a_healthy_overview_is_the_only_green_state_and_asks_for_no_action() -> None:
    overview = build_overview(
        tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(12, 7)
    )
    macro = TEMPLATES.env.get_template("web/dashboard_overview.html").module.view
    html = macro(overview, CHECKED_AT)
    assert 'data-overview-state="healthy"' in html
    assert "<span data-overview-label>Healthy</span>" in html
    assert "data-overview-no-action" in html
    assert "ui-button-primary" not in html
    assert "data-overview-gaps" not in html
    assert "Unknown" not in html
    assert "Available" not in html
    assert "<canvas" not in html
    assert "<table" not in html


def test_no_readiness_banner_appears_on_the_dashboard_or_elsewhere(world: ApiWorld) -> None:
    browser = Browser(world)
    for path in ("/ui/dashboard", "/ui/mailboxes"):
        assert "data-readiness" not in browser.get(path).text
        assert "readiness-banner" not in browser.get(path).text


def test_the_last_successful_check_is_the_latest_complete_drift_check_only(world: ApiWorld) -> None:
    dashboard = world.services.dashboard
    drift = DriftRepository(world.services.database)
    assert dashboard.last_successful_check() is None
    drift.record_check("test", None, complete=False, drift_count=0)
    assert dashboard.last_successful_check() is None
    ok_id = drift.record_check("test", None, complete=True, drift_count=0)
    drift.record_check("test", None, complete=False, drift_count=0)
    expected = world.services.database.query_one("SELECT checked_at FROM drift_checks WHERE id = ?", (ok_id,))
    assert dashboard.last_successful_check() == expected["checked_at"]
