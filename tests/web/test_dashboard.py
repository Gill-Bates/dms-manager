#!/usr/bin/env python3
#
# tests/web/test_dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard view: tiles, fragments, chart markup and the widget editor (Requirements 50.1 to 50.12, 51.6)."""

from __future__ import annotations

import dataclasses
import re
from http import HTTPStatus
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.adapters.base import Availability
from app.adapters.contract import ServiceObservation
from app.adapters.version_declaration import LockState
from app.auth.roles import Role
from app.db.sqlite.repositories import DriftRepository
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER
from app.schemas.capabilities import Capability
from app.services.dashboard_overview import CheckTimes, TrafficSummary, build_overview, with_starting_point
from app.services.dms_views import DmsUnavailableError
from app.services.onboarding_activation import ActivationState
from app.services.readiness import ReadinessFacts, assess, connection
from app.services.service_widget import ServiceWidget, WidgetProblem
from app.services.tiles import HERO_IDS, LAYOUT_VERSION, OPTIONAL_TILE_IDS, TILES, Placement, TileKind, default_layout
from app.web import arrangement
from app.web.support import MAX_FORM_FIELDS, TEMPLATES
from app.web.views import antispam, system
from app.web.views.antispam import _rspamd_read
from app.web.views.system import _pending_services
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


def test_standard_layout_keeps_optional_tiles_hidden_and_identifies_the_simulated_adapter(
    world: ApiWorld,
) -> None:
    html = Browser(world).get("/ui/dashboard").text
    assert _slots(html) == list(OPTIONAL_TILE_IDS)
    assert all(re.search(r"\shidden>$", tag) for tag in _slot_tags(html).values())
    assert 'aria-current="page"' in html
    assert html.count("Simulated adapter") == 1
    assert "DMS offline" not in html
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
    # A tile whose first read is pending carries the bounded ?pending=<n> form of the same refresh.
    assert re.search(rf'hx-get="/ui/dashboard/tiles/{tile_id}(\?pending=\d+)?"', tag)
    assert "every " not in tag
    assert "dms-dashboard-poll" not in tag
    assert "dms-dashboard-changed from:body" in tag
    assert "dms-live-sync from:body" in tag
    assert 'hx-swap="outerHTML"' in tag
    assert "tile-source" not in html
    # Only the decided n/a and pending badges may appear in a number slot.
    assert set(re.findall(r"ui-status-\w+[^>]*>(?:<span[^>]*>[^<]*</span>)?<span>([^<]*)</span>", html)) <= {
        "Unknown",
        "Analyzing",
    }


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


def test_differences_tile_links_the_changes_page(world: ApiWorld) -> None:
    answer = Browser(world).get("/ui/dashboard/tiles/drift").text
    assert 'href="/ui/changes#changes-deviations"' in answer
    assert "data-drift-pending" in answer
    assert "Analyzing" in answer
    assert "Not checked yet" not in answer


def test_widget_editor_is_integrated_and_offers_one_add_remove_button_per_widget(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    form = html[html.index('id="arrange-form"') :]
    assert '<dialog class="ui-modal dashboard-widgets ui-modal-compact" id="dashboard-widgets"' in html
    for tile_id in (*HERO_IDS, *OPTIONAL_TILE_IDS):
        assert f'id="visible-{tile_id}"' in form
    for removed in (
        "Layout controls",
        "data-arrange-height",
        "data-arrange-move",
        "data-arrange-width",
        "data-arrange-help",
    ):
        assert removed not in html
    for tile_id in (*HERO_IDS, *OPTIONAL_TILE_IDS):
        row = form[form.index(f'data-arrange-row="{tile_id}"') :].split("</li>")[0]
        assert row.count("<button") == 1
        assert row.count("data-arrange-visible") == 1
    assert "Done" in html
    assert "Reset layout" in html
    assert f'data-layout-version="{LAYOUT_VERSION}"' in form


def _save_layout(browser: Browser, layout: list[dict]) -> None:
    answer = browser.client.put(
        "/api/v1/me/dashboard-layout",
        json={"version": LAYOUT_VERSION, "layout": layout},
        headers={"Origin": ORIGIN, CSRF_HEADER: browser.client.cookies.get(CSRF_COOKIE, "")},
    )
    assert answer.status_code == HTTPStatus.OK


def _hero_layout(**changes: dict) -> list[dict]:
    layout = [dataclasses.asdict(item) for item in default_layout()]
    for entry in layout:
        entry.update(changes.get(entry["id"], {}))
    return layout


def test_the_hero_cards_are_listed_first_in_the_widget_editor_with_their_titles(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    form = html[html.index('id="arrange-form"') :]
    rows = re.findall(r'data-arrange-row="([^"]+)"', form)
    assert rows[:4] == list(HERO_IDS)
    assert re.findall(r'aria-label="Remove widget: ([^"]+)"', form)[:4] == [
        "System status",
        "Mail flow",
        "Open issues",
        "Mailboxes",
    ]


def test_a_saved_hero_order_and_visibility_shape_the_overview_and_its_fragment(world: ApiWorld) -> None:
    browser = Browser(world)
    _save_layout(
        browser,
        _hero_layout(
            **{"mailboxes": {"x": 0}, "system": {"x": 3}, "mail-flow": {"x": 9, "hidden": True}},
        ),
    )
    for html in (
        _overview_html(browser.get("/ui/dashboard").text),
        browser.get("/ui/dashboard/overview", **{"HX-Request": "true"}).text,
    ):
        assert re.findall(r'data-card="([^"]+)"', html) == ["mailboxes", "system", "open-issues", "mail-flow"]
        assert not re.search(r'<section class="overview-cards"[^>]*\shidden', html)
        assert re.findall(r'<article[^>]*data-card="([^"]+)"[^>]*\shidden', html) == ["mail-flow"]


def test_hiding_all_hero_cards_leaves_a_hidden_row_and_a_working_page(world: ApiWorld) -> None:
    browser = Browser(world)
    _save_layout(browser, _hero_layout(**{hero_id: {"hidden": True} for hero_id in HERO_IDS}))
    answer = browser.get("/ui/dashboard")
    assert answer.status_code == HTTPStatus.OK
    assert re.search(r'<section class="overview-cards"[^>]*\shidden>', answer.text)
    assert answer.text.count('id="visible-system"') == 1
    assert "Add widget: System status" in answer.text
    assert browser.get("/ui/dashboard/overview", **{"HX-Request": "true"}).status_code == HTTPStatus.OK


def test_an_unknown_hero_id_is_refused_by_the_layout_api(world: ApiWorld) -> None:
    browser = Browser(world)
    layout = _hero_layout()
    layout[0]["id"] = "hero-x"
    answer = browser.client.put(
        "/api/v1/me/dashboard-layout",
        json={"version": LAYOUT_VERSION, "layout": layout},
        headers={"Origin": ORIGIN, CSRF_HEADER: browser.client.cookies.get(CSRF_COOKIE, "")},
    )
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_ordered_keeps_a_hidden_tile_before_the_tile_that_took_its_slot() -> None:
    placements = [
        Placement("mailboxes", 0, 0, 4, 1),
        Placement("drift", 0, 0, 4, 1, hidden=True),
        Placement("queue", 4, 0, 4, 1),
    ]
    assert [item.id for item in arrangement.entries_of(placements)] == ["drift", "mailboxes", "queue"]


def test_a_form_with_too_many_fields_is_refused_before_it_is_parsed_into_values(world: ApiWorld) -> None:
    browser = Browser(world)
    flood = {f"field{index}": "x" for index in range(MAX_FORM_FIELDS + 1)}
    answer = browser.post("/ui/mailboxes/create", **flood)
    assert answer.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE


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


def _widget(*problems: tuple[str, str, str], checked: int = 12, not_observable: int = 0, readable: bool = True):
    items = tuple(WidgetProblem(name, name.title(), badge, reason) for name, badge, reason in problems)
    return ServiceWidget(items, checked, not_observable, 0, readable=readable, reason="" if readable else "No check")


def _services_html(widget: ServiceWidget | None) -> str:
    tile = SimpleNamespace(id="dms-status", value={"overall": "healthy"}, pending=False, services=widget)
    return TEMPLATES.env.get_template("components/tile.html").module.metric_value(tile)


def test_the_services_widget_is_one_line_with_a_check_icon_when_every_checked_service_is_active() -> None:
    html = _services_html(_widget(checked=12, not_observable=3))
    text = _visible_text(html)
    assert "All services healthy" in text
    assert "12 checked · 3 not observable" in text
    assert "check_circle" in html
    assert "<li" not in html


def test_the_services_widget_lists_only_the_affected_services_with_state_text_reason_and_link() -> None:
    html = _services_html(_widget(("imap", "inactive", "The check found it stopped."), checked=12))
    assert "All services healthy" not in html
    items = re.findall(r"<li[^>]*>.*?</li>", html, re.DOTALL)
    assert len(items) == 1
    text = _visible_text(items[0])
    assert "Inactive" in text
    assert "The check found it stopped." in text
    assert 'href="/ui/system?tab=services#service-imap">Imap</a>' in items[0]
    assert 'data-condition="inactive"' in items[0]
    assert "1 need attention" in _visible_text(html)


def test_the_services_widget_without_any_checked_service_never_claims_health() -> None:
    html = _services_html(_widget(checked=0, not_observable=4))
    text = _visible_text(html)
    assert "All services healthy" not in text
    assert "Unknown" in text
    assert "0 checked · 4 not observable" in text


def test_the_services_widget_without_a_readable_check_is_unknown_with_its_reason() -> None:
    text = _visible_text(_services_html(_widget(readable=False)))
    assert "Unknown" in text
    assert "No check" in text
    assert "All services healthy" not in text


def _simulate_services(world: ApiWorld, **states: str) -> None:
    operational = world.adapter.state.operational
    for name in ("smtp", "submission", "imap"):
        operational[name] = "active"
    operational.update(states)
    world.adapter.state.service_checked_at = None


def test_the_services_tile_is_all_healthy_for_the_simulated_core_services_and_lists_nothing(world: ApiWorld) -> None:
    _service_check_pending(world, False)
    _simulate_services(world)
    html = Browser(world).get("/ui/dashboard/tiles/dms-status", **{"HX-Request": "true"}).text
    assert 'data-services-state="healthy"' in html
    assert "<li" not in html


def test_the_services_tile_lists_a_failed_core_service_and_follows_the_services_event(world: ApiWorld) -> None:
    _service_check_pending(world, False)
    _simulate_services(world, imap="inactive")
    html = Browser(world).get("/ui/dashboard/tiles/dms-status", **{"HX-Request": "true"}).text
    tag = _tag(html, 'id="tile-dms-status"')
    assert 'data-services-state="affected"' in html
    assert re.search(r'<li data-service="imap" data-condition="inactive">', html)
    assert "dms-services-updated from:body" in tag
    assert "dms-dashboard-changed from:body" in tag
    assert 'data-service="smtp"' not in html


def test_the_services_tile_title_is_services(world: ApiWorld) -> None:
    _service_check_pending(world, False)
    html = Browser(world).get("/ui/dashboard/tiles/dms-status", **{"HX-Request": "true"}).text
    assert 'id="tile-dms-status-title">Services</h3>' in html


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
    assert re.search(r"data-queue-tile-empty[^>]*>\s*n/a\s*<", html)


@pytest.mark.parametrize("reason", ["no valid measurement intervals", None])
def test_the_spam_rate_tile_shows_n_a_with_its_reason_on_the_caption_when_there_is_no_rate(reason: str | None) -> None:
    tile = SimpleNamespace(
        id="spam-rate",
        value={"rate": None, "reason": reason, "coverage": {"valid": 0, "expected": 24}},
    )

    html = TEMPLATES.get_template("components/tile.html").module.metric_value(tile)

    assert re.search(r"data-spam-rate-empty[^>]*>n/a<", html)
    assert "No data" not in html
    assert ('aria-describedby="tile-spam-rate-reason"' in html) is (reason is not None)
    assert ("data-spam-rate-reason" in html) is (reason is not None)


@pytest.mark.parametrize("pending", [True, False])
def test_the_spam_rate_tile_shows_the_hourglass_while_the_first_interval_is_read_and_n_a_once_settled(
    pending: bool,
) -> None:
    tile = SimpleNamespace(
        id="spam-rate",
        pending=pending,
        value={"rate": None, "reason": "no valid measurement intervals", "coverage": {"valid": 0, "expected": 24}},
    )
    html = TEMPLATES.get_template("components/tile.html").module.metric_value(tile)
    assert ("data-spam-rate-pending" in html and "Analyzing" in html) is pending
    assert ("data-spam-rate-empty" in html) is not pending
    assert (">n/a<" in html) is not pending


@pytest.mark.parametrize("kind", ["not_supported", "unavailable", "unreadable"])
def test_a_metric_tile_without_a_value_shows_n_a_and_its_kind_on_a_badge(kind: str) -> None:
    tile = SimpleNamespace(
        id="mailboxes", pending=False, reason_kind=kind, reason="", state=SimpleNamespace(value="unavailable")
    )
    html = TEMPLATES.get_template("components/tile.html").module.no_value(tile, number_slot=True)
    assert re.search(r'aria-describedby="tile-mailboxes-kind">n/a<', html)
    assert 'id="tile-mailboxes-kind"' in html and "ui-status" in html


def test_the_drift_tile_shows_n_a_with_a_badge_before_the_first_check() -> None:
    tile = SimpleNamespace(id="drift", pending=False, value={"checked": False})
    html = TEMPLATES.get_template("components/tile.html").module.metric_value(tile)
    assert re.search(r'data-drift-empty aria-describedby="tile-drift-state">n/a<', html)
    assert "Unknown" in html and "No check has completed." in html
    assert "Analyzing" not in html


def test_the_drift_tile_shows_analyzing_while_the_first_check_is_outstanding() -> None:
    tile = SimpleNamespace(id="drift", pending=True, value={"checked": False})
    html = TEMPLATES.get_template("components/tile.html").module.metric_value(tile)
    assert "data-drift-pending" in html and "Analyzing" in html
    assert "n/a" not in html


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
    assert "Outdated" not in html
    assert "Unknown" in html and "Reading is out of date." in html
    assert re.search(r'data-number="2">2</span> deferred', html)


GREEN_MARKERS = ("ui-status-success", "overview-state-healthy", "overview-tone-healthy")


def _overview_html(html: str) -> str:
    start = html.index('<div id="dashboard-overview"')
    return html[start : html.index('<section class="row g-3 dashboard-grid"')]


def test_default_dashboard_on_a_partial_state_is_partially_verified_with_one_action(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    overview = _overview_html(html)
    assert 'data-overview-state="partially_verified"' in overview
    assert "<span data-overview-label>Partially verified</span>" in overview
    assert "Core checks" in overview
    assert "Verification pending" not in overview
    assert "Last check:" not in overview
    assert 'href="/ui/system?tab=services"' in overview
    assert "Available" not in html
    assert not any(marker in overview for marker in GREEN_MARKERS)
    assert "Source:" not in html
    assert re.findall(r'data-card="([^"]+)"', overview) == [
        "system",
        "mail-flow",
        "open-issues",
        "mailboxes",
    ]
    assert "<canvas" not in overview
    assert "<table" not in overview
    assert "readiness-banner" not in html


def test_default_dashboard_states_data_gaps_in_plain_words_without_a_second_link(world: ApiWorld) -> None:
    html = Browser(world).get("/ui/dashboard").text
    overview = _overview_html(html)
    flow = overview[overview.index('id="card-mail-flow"') :].split("</article>", 1)[0]
    assert "ui-status" not in flow and "data-gap" not in flow and "overview-sub-badge" not in flow
    assert "statistics are not available from this mail server" not in overview
    assert 'aria-describedby="card-mail-flow-detail"' not in flow
    assert not re.search(r'data-gap="quota"|Storage usage is not read', overview)
    assert not re.search(r"<a [^>]*>(?:(?!</a>).)*<a ", overview, re.DOTALL)
    assert overview.count("<a ") == len(re.findall(r'data-card="', overview))
    assert not re.search(r"Quota: |Traffic: |Spam: |Unreadable", overview)
    assert not re.search(r"data-gap=[^>]*>[^<]*(could not be read|DMS 17)", html)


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
    html = macro(overview)
    assert 'data-overview-state="healthy"' in html
    assert "<span data-overview-label>Healthy</span>" in html
    assert "ui-button-primary" not in html
    assert not re.search(r'data-gap="(traffic|spam|service)"', html)
    assert "Unknown" not in html
    assert "Available" not in html
    assert "<canvas" not in html
    assert "<table" not in html
    assert "Core checks:" in html
    assert "Show services" not in html
    assert 'class="overview-details"' not in html
    assert 'href="/ui/system?tab=services"' in html
    for card in overview.cards:
        rendered = html[html.index(f'id="card-{card.id}"') :].split("</article>", 1)[0]
        assert "ui-metric-value" in rendered
    for detail in overview.cards[0].details:
        assert detail not in html


def test_no_readiness_banner_appears_on_the_dashboard_or_elsewhere(world: ApiWorld) -> None:
    browser = Browser(world)
    for path in ("/ui/dashboard", "/ui/mailboxes"):
        page = browser.get(path).text
        assert "data-readiness" not in page
        assert "readiness-banner" not in page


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


def _visible_text(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", re.sub(r'<span class="material-icons[^>]*>[^<]*</span>', "", html))


def _service_check_pending(world: ApiWorld, pending: bool) -> None:
    world.services.dashboard.service_status_pending = lambda: pending  # type: ignore[method-assign]


def test_the_service_tile_says_analyzing_only_while_the_first_check_runs_and_asks_again(world: ApiWorld) -> None:
    _service_check_pending(world, True)
    html = Browser(world).get("/ui/dashboard/tiles/dms-status", **{"HX-Request": "true"}).text
    tag = _tag(html, 'id="tile-dms-status"')
    assert "Analyzing" in _visible_text(html)
    assert "hourglass_empty" in html
    assert "data-services-state" not in html
    assert "All services healthy" not in html
    assert 'hx-get="/ui/dashboard/tiles/dms-status?pending=1"' in tag
    assert "dms-dashboard-changed from:body" in tag
    assert tag.count("aria-live") == 1


def test_the_service_tile_shows_the_result_once_the_check_is_final(world: ApiWorld) -> None:
    _service_check_pending(world, False)
    html = Browser(world).get("/ui/dashboard/tiles/dms-status", **{"HX-Request": "true"}).text
    assert "Analyzing" not in _visible_text(html)
    assert "hourglass_empty" not in html
    assert "data-pending-refresh" not in html
    assert "data-services-state" in html


def test_the_service_tile_stops_asking_at_the_refresh_limit_and_never_stays_analyzing(world: ApiWorld) -> None:
    _service_check_pending(world, True)
    browser = Browser(world)
    assert "pending=24" in browser.get("/ui/dashboard/tiles/dms-status?pending=23", **{"HX-Request": "true"}).text
    last = browser.get("/ui/dashboard/tiles/dms-status?pending=24", **{"HX-Request": "true"}).text
    assert "Analyzing" not in _visible_text(last)
    assert "data-pending-refresh" not in last


def test_the_system_card_reads_analyzing_while_the_first_check_runs_and_settles_after_the_limit(
    world: ApiWorld,
) -> None:
    _service_check_pending(world, True)
    browser = Browser(world)
    waiting = browser.get("/ui/dashboard/overview", **{"HX-Request": "true"}).text
    assert "Analyzing" in _visible_text(waiting)
    assert 'hx-get="/ui/dashboard/overview?pending=1"' in waiting
    assert "Core checks are being read" in waiting
    settled = browser.get("/ui/dashboard/overview?pending=24", **{"HX-Request": "true"}).text
    assert "data-pending-refresh" not in settled
    assert "Core checks are being read" not in settled
    _service_check_pending(world, False)
    final = browser.get("/ui/dashboard/overview", **{"HX-Request": "true"}).text
    assert "Core checks are being read" not in final
    assert "hourglass_empty" not in final


def test_the_tile_api_keeps_state_and_value_while_the_service_check_is_pending(world: ApiWorld) -> None:
    _service_check_pending(world, True)
    tile = {item["id"]: item for item in world.signed_in().get("/dashboard/tiles").json()["items"]}["dms-status"]
    assert tile["state"] != "unknown"
    assert tile["value"] is not None
    assert "pending" not in tile


def _unavailable(name: str, observation) -> object:
    return SimpleNamespace(service=name, observation=observation)


def test_only_a_service_with_an_unfinished_first_check_counts_as_pending() -> None:
    states = SimpleNamespace(
        data=[
            _unavailable("smtp", ServiceObservation.UNAVAILABLE),
            _unavailable("imap", ServiceObservation.CHECKED),
            _unavailable("opendkim", ServiceObservation.DISABLED),
            _unavailable("clamav", ServiceObservation.NOT_OBSERVABLE),
        ]
    )

    def ctx(pending: bool) -> SimpleNamespace:
        dashboard = SimpleNamespace(service_status_pending=lambda: pending)
        return SimpleNamespace(services=SimpleNamespace(dashboard=dashboard))

    assert _pending_services(ctx(True), states, 0) == {"smtp"}
    assert _pending_services(ctx(False), states, 0) == frozenset()
    assert _pending_services(ctx(True), states, 24) == frozenset()
    assert _pending_services(ctx(True), None, 0) == frozenset()


@pytest.mark.parametrize(("path", "marker"), [("/ui/system", "system-service-states")])
def test_the_service_pages_show_analyzing_in_a_container_that_refreshes_itself(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str, marker: str
) -> None:
    world.services.detector.detect()
    monkeypatch.setattr(
        system, "_pending_services", lambda _ctx, states, _attempt: frozenset(i.service for i in states.data)
    )
    html = Browser(world).get(path).text
    container = _tag(html, f'id="{marker}"')
    assert f'hx-get="{path}?tab=overview&amp;pending=1"' in container
    assert f'hx-select="#{marker}"' in container
    assert container.count("aria-live") == 1
    assert "Analyzing" in _visible_text(html)
    monkeypatch.undo()
    final = Browser(world).get(path).text
    assert "data-pending-refresh" not in final
    assert "hourglass_empty" not in final


# DMS version, Compatibility and Configuration writes.
SYSTEM_PENDING_SLOTS = 3


def test_the_dms_version_says_analyzing_only_until_the_first_detection_finished(world: ApiWorld) -> None:
    pending = Browser(world).get("/ui/system").text
    assert "data-pending-page" in pending
    assert "Analyzing" in _visible_text(pending)
    assert pending.count("hourglass_empty") == SYSTEM_PENDING_SLOTS
    world.services.detector.detect()
    final = Browser(world).get("/ui/system").text
    assert "data-pending-page" not in final
    assert "Analyzing" not in _visible_text(final)
    assert "hourglass_empty" not in final


def test_the_rspamd_state_is_analyzing_only_while_its_first_service_check_runs() -> None:
    def ctx(observation: ServiceObservation | None, pending: bool, state: str = "unknown") -> SimpleNamespace:
        data = [] if observation is None else [SimpleNamespace(service="rspamd", state=state, observation=observation)]
        views = SimpleNamespace(service_status=lambda _actor: SimpleNamespace(data=data))
        dashboard = SimpleNamespace(service_status_pending=lambda: pending)
        connected = SimpleNamespace(connected=True)
        services = SimpleNamespace(views=views, dashboard=dashboard, dms_connection=lambda: connected)
        return SimpleNamespace(actor=None, services=services)

    assert _rspamd_read(ctx(ServiceObservation.UNAVAILABLE, True)) == ("unknown", True)
    assert _rspamd_read(ctx(ServiceObservation.UNAVAILABLE, False)) == ("unknown", False)
    assert _rspamd_read(ctx(ServiceObservation.NOT_OBSERVABLE, True)) == ("unknown", False)
    assert _rspamd_read(ctx(ServiceObservation.DISABLED, True, "inactive")) == ("inactive", False)
    assert _rspamd_read(ctx(None, True)) == ("unknown", False)


def test_the_antispam_page_shows_analyzing_for_a_pending_rspamd_and_unknown_after_a_failed_read(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(antispam, "_rspamd_read", lambda _ctx: ("unknown", True))
    pending = Browser(world).get("/ui/antispam").text
    assert "data-pending-page" in pending
    assert pending.count("hourglass_empty") == 1
    monkeypatch.setattr(antispam, "_rspamd_read", lambda _ctx: ("unknown", False))
    failed = Browser(world).get("/ui/antispam").text
    assert "data-pending-page" not in failed
    assert "hourglass_empty" not in failed
    assert "Unknown" in _visible_text(failed)
    monkeypatch.setattr(antispam, "_rspamd_read", lambda _ctx: ("inactive", False))
    inactive = Browser(world).get("/ui/antispam").text
    assert "hourglass_empty" not in inactive


def _signal(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, *, setup_offered: bool = False, **facts: object
) -> ReadinessFacts:
    """Makes Readiness report this connection; any dashboard read through the tiles then fails the test."""
    signal = connection(ReadinessFacts(setup_offered=setup_offered, **facts))
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)

    def unread(_actor: object) -> list[object]:
        pytest.fail("the dashboard read the tiles although the mail server is not connected")

    monkeypatch.setattr(world.services.dashboard, "tiles", unread)
    return signal


NOT_CONNECTED_CASES = [
    ({"dms_reachable": False}, "Mail server not connected", "Unavailable", False),
    (
        {"version_confirmed": False, "version_lock": LockState.CHECK_FAILED},
        "Mail server version not confirmed",
        "Unknown",
        True,
    ),
    (
        {"version_confirmed": False, "version_lock": LockState.CHECKING},
        "Mail server version not confirmed",
        "Analyzing",
        False,
    ),
    ({"dms_pending": True}, "Mail server is being read", "Analyzing", False),
    ({"adapter_selected": False}, "No adapter for this mail server", "Failed", True),
]


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES, ids=[case[1] + "/" + case[2] for case in NOT_CONNECTED_CASES])
def test_a_dashboard_without_a_connected_mail_server_is_the_one_notice_and_no_card_or_tile(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: tuple[dict[str, object], str, str, bool]
) -> None:
    facts, title, badge, setup = case
    signal = _signal(world, monkeypatch, setup_offered=setup, **facts)
    html = Browser(world).get("/ui/dashboard").text
    panel = html[html.index('<section class="panel unsupported-panel"') :]
    panel = panel[: panel.index("</section>")]
    assert f'aria-label="{title}"' in panel
    assert signal.reason in panel
    assert badge in _visible_text(panel)
    assert ("Analyzing" in panel) is (badge == "Analyzing")
    assert ("data-pending-page" in panel) is (badge == "Analyzing")
    assert signal.next_step in html
    assert ('href="/ui/setup">' in html) is setup
    assert ("Start setup" in html) is setup
    assert not re.search(r"data-card=|data-tile-slot=|id=\"dashboard-grid\"|dashboard-overview", html)
    assert "Not supported" not in _visible_text(html)


@pytest.mark.parametrize(
    "path", ["/ui/dashboard/overview", "/ui/dashboard/tiles/queue", "/ui/dashboard/tiles/dms-status"]
)
def test_the_dashboard_fragments_answer_503_with_the_readiness_reason_when_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    signal = _signal(world, monkeypatch, dms_reachable=False)
    answer = Browser(world).client.get(path, headers={"HX-Request": "true"})
    assert answer.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert signal.reason in answer.text
    assert "permission" not in answer.text


@pytest.mark.parametrize("path", ["/ui/dashboard", "/ui/dashboard/overview", "/ui/dashboard/tiles/queue"])
def test_a_failed_read_with_a_confirmed_version_is_the_unknown_of_the_dashboard_not_the_notice(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    def failing(_actor: object) -> list[object]:
        raise DmsUnavailableError("read_failed", "The tile values could not be read", "failed")

    monkeypatch.setattr(world.services.dashboard, "tiles", failing)
    answer = Browser(world).client.get(path, headers={"HX-Request": "true"})
    text = _visible_text(answer.text)
    assert "Mail server not connected" not in text
    if path == "/ui/dashboard":
        assert answer.status_code == HTTPStatus.OK
        assert "Unknown" in text
        assert "The tile values could not be read" in text
        assert "Unavailable" not in text
    else:
        assert answer.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        assert "The tile values could not be read" in answer.text
        assert "permission" not in answer.text


def test_the_overview_names_why_no_starting_point_was_saved(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        world.services,
        "activation",
        SimpleNamespace(
            status=lambda _principal: SimpleNamespace(state=ActivationState.NOT_ACTIVATED),
            starting_point_refusal=lambda _principal: "foreign_configuration",
        ),
    )
    overview = _overview_html(Browser(world).get("/ui/dashboard").text)
    reason = (
        "No starting point saved: The mail server already holds mailboxes or aliases that the setup did not create."
    )
    card = overview[overview.index('id="card-open-issues"') :].split("</article>", 1)[0]
    assert re.search(
        rf'<span class="overview-sub-badge" title="{reason}">.*?<span>No starting point</span>', card, re.DOTALL
    )
    assert f"<li>{reason}</li>" in card
    assert 'href="/ui/changes"' in card
    assert "No starting point" not in card.split("overview-detail", 1)[0].split("<dd", 1)[0]


def _open_issues_card(status: str | None, reason: str) -> str:
    overview = build_overview(
        tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(12, 7)
    )
    if status is not None:
        cards = tuple(
            dataclasses.replace(card, status=status) if card.id == "open-issues" else card for card in overview.cards
        )
        overview = dataclasses.replace(overview, cards=cards)
    marked = with_starting_point(overview, reason)
    html = TEMPLATES.env.get_template("web/dashboard_overview.html").module.view(marked)
    return html[html.index('id="card-open-issues"') :].split("</article>", 1)[0]


def test_a_failed_issues_card_keeps_its_badge_and_names_the_missing_starting_point_in_the_detail() -> None:
    card = _open_issues_card("failed", "The setup was not allowed to save the starting point.")
    assert "<span>Failed</span>" in card
    assert "No starting point</span>" not in card
    assert "<li>No starting point saved: The setup was not allowed to save the starting point.</li>" in card
    assert 'href="/ui/changes"' not in card.split("overview-detail", 1)[0].split("ui-card-hero-link", 1)[0]


def test_an_unknown_issues_card_shows_the_starting_point_badge_and_keeps_its_unknown_reasons() -> None:
    card = _open_issues_card("unknown", "The managed files on the mail server volume could not be read.")
    assert "<span>No starting point</span>" in card
    assert "<span>Unknown</span>" not in card
    assert "No starting point saved: The managed files on the mail server volume could not be read." in card
    assert "pending change" in card
