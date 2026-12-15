#!/usr/bin/env python3
#
# tests/web/test_quota_tile.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Quota tile: states, ordering, markup and the absence of server-side formatted numbers."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from http import HTTPStatus

import pytest

from app.adapters import imap_quota
from app.auth.roles import Role
from app.services.dashboard_layout import complete_stored_layout, validate_layout
from app.services.quota_tile import REASON_NO_REASON, REASON_UNLIMITED, REASON_UNLIMITED_USED, field_reads, quota_tile
from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot
from app.services.read_state import REASON_REFRESH_EXHAUSTED, REFRESH_LIMIT
from app.services.tiles import LAYOUT_VERSION, TILES, TileState, default_layout
from tests.api.support import ApiWorld, build_world
from tests.web.test_views import Browser

TILE_URL = "/ui/dashboard/tiles/quota-usage"
OBSERVED = datetime(2026, 1, 2, 13, 4, 5, tzinfo=UTC)
GIB = 1024**3
TOTAL = 15
DEFAULT_ROW = 3


class FakeSource:
    def __init__(self, snapshot: QuotaUsageSnapshot | Exception) -> None:
        self.snapshot = snapshot

    def read(self) -> QuotaUsageSnapshot:
        if isinstance(self.snapshot, Exception):
            raise self.snapshot
        return self.snapshot


def _snapshot(*mailboxes: MailboxQuotaUsage, available: bool = True, reason: str | None = None) -> QuotaUsageSnapshot:
    return QuotaUsageSnapshot(OBSERVED, mailboxes, available, reason)


MIXED = (
    MailboxQuotaUsage("low@example.org", GIB // 10, GIB, "ok"),
    MailboxQuotaUsage("full@example.org", GIB * 97 // 100, GIB, "ok"),
    MailboxQuotaUsage("free@example.org", 3 * GIB, None, "unlimited"),
    MailboxQuotaUsage("unread@example.org", None, None, "unknown"),
    MailboxQuotaUsage("warn@example.org", GIB * 85 // 100, GIB, "ok"),
    MailboxQuotaUsage("over@example.org", GIB * 11 // 10, GIB, "ok"),
)


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": None}, users={"viewer": Role.READ_ONLY})


def _tile(world: ApiWorld, source: FakeSource | None) -> str:
    world.services.dashboard.use_quota_usage(source)
    return Browser(world).get(TILE_URL).text


def _rows(html: str) -> list[str]:
    return re.findall(r'data-quota-row data-address="([^"]+)"', html)


def _state(html: str) -> str:
    return re.search(r'data-tile-state="([^"]+)"', html).group(1)


def test_rows_are_sorted_by_percent_descending_and_unlimited_and_unknown_follow(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    assert _rows(html) == [
        "over@example.org",
        "full@example.org",
        "warn@example.org",
        "low@example.org",
        "free@example.org",
        "unread@example.org",
    ]
    assert "<canvas" in html
    assert 'data-quota-count="4"' in html


def test_a_stale_snapshot_keeps_its_values_but_is_marked_outdated(world: ApiWorld) -> None:
    snapshot = QuotaUsageSnapshot(
        OBSERVED, (MailboxQuotaUsage("low@example.org", 1, 10, "ok"),), True, None, stale_since=OBSERVED
    )
    html = _tile(world, FakeSource(snapshot))
    assert _rows(html) == ["low@example.org"]
    assert "data-quota-stale" in html
    assert "Outdated" not in html
    stale = re.search(r"<p[^>]*data-quota-stale[^>]*>(.*?)</p>", html, re.DOTALL).group(1)
    assert "<span>Unknown</span>" in stale
    assert "The last refresh failed." in stale
    assert OBSERVED.isoformat() in html


def test_every_row_kind_gets_its_level(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    levels = dict(re.findall(r'data-address="([^"]+)" data-level="([^"]+)"', html))
    assert levels == {
        "over@example.org": "critical",
        "full@example.org": "critical",
        "warn@example.org": "warning",
        "low@example.org": "ok",
        "free@example.org": "unlimited",
        "unread@example.org": "unknown",
    }


@pytest.mark.parametrize(
    ("percent", "level"),
    [(79, "ok"), (80, "warning"), (81, "warning"), (94, "warning"), (95, "critical"), (96, "critical")],
)
def test_levels_switch_exactly_at_eighty_and_ninety_five_percent(world: ApiWorld, percent: int, level: str) -> None:
    html = _tile(world, FakeSource(_snapshot(MailboxQuotaUsage("edge@example.org", percent, 100, "ok"))))
    assert dict(re.findall(r'data-address="([^"]+)" data-level="([^"]+)"', html)) == {"edge@example.org": level}


def test_unlimited_shows_used_bytes_only_and_unknown_is_never_zero_percent(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    free = re.search(r'<tr data-quota-row data-address="free@example.org".*?</tr>', html, re.DOTALL).group(0)
    assert f'data-used="{3 * GIB}"' in free
    assert "data-limit" not in free
    assert "data-ratio" not in free
    assert "Disabled" in _visible(free)
    assert "No limit" not in free
    assert REASON_UNLIMITED_USED in free
    assert free.count(">n/a</span>") == LIMIT_AND_SHARE
    unread = re.search(r'<tr data-quota-row data-address="unread@example.org".*?</tr>', html, re.DOTALL).group(0)
    assert "Unknown" in unread
    assert "data-used" not in unread
    assert "data-ratio" not in unread
    assert "0 %" not in unread
    assert REASON_NO_REASON in unread
    assert unread.count(">n/a</span>") == EMPTY_CELLS


def test_a_mailbox_without_a_limit_and_without_usage_is_disabled_never_unknown_or_zero(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(MailboxQuotaUsage("none@example.org", None, None, "unlimited"))))
    row = _row(html, "none@example.org")
    assert 'data-level="unlimited"' in row
    assert "Disabled" in _visible(row)
    assert "Unknown" not in _visible(row)
    assert REASON_UNLIMITED in row
    assert row.count(">n/a</span>") == EMPTY_CELLS
    assert "data-used" not in row
    assert "0 B" not in row
    assert "<canvas" not in html


def test_every_row_that_is_not_a_measurement_carries_a_reason() -> None:
    snapshot = _snapshot(
        *MIXED,
        MailboxQuotaUsage("none@example.org", None, None, "unlimited"),
        MailboxQuotaUsage("fresh@example.org", None, None, "pending"),
        MailboxQuotaUsage("odd@example.org", 5, None, "ok"),
        MailboxQuotaUsage("failed@example.org", None, None, "unknown", "Mailbox read failed"),
    )
    _, value = quota_tile(FakeSource(snapshot), simulated=False)
    reads = {read.key: read for read in field_reads(snapshot)}
    unknown = {row["address"] for row in value["rows"] if row["level"] == "unknown"}
    assert unknown == {"unread@example.org", "fresh@example.org", "odd@example.org", "failed@example.org"}
    assert unknown <= reads.keys()
    assert reads["unread@example.org"].reason == REASON_NO_REASON
    assert reads["odd@example.org"].reason == REASON_NO_REASON
    assert reads["failed@example.org"].reason == "Mailbox read failed"
    assert reads["none@example.org"].reason == REASON_UNLIMITED
    assert reads["free@example.org"].reason == REASON_UNLIMITED_USED
    assert "low@example.org" not in reads


def test_only_the_top_ten_mailboxes_with_a_limit_feed_the_chart(world: ApiWorld) -> None:
    many = tuple(MailboxQuotaUsage(f"m{index:02d}@example.org", index * 1000, 100_000, "ok") for index in range(TOTAL))
    html = _tile(world, FakeSource(_snapshot(*many)))
    assert 'data-quota-count="10"' in html
    assert len(_rows(html)) == TOTAL
    assert _rows(html)[0] == "m14@example.org"


def test_numbers_and_time_are_raw_values_for_the_browser_to_format(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    assert f'<span data-bytes="{GIB * 97 // 100}">' in html
    assert re.search(r'<span class="local-number" data-number="0\.97"[^>]*data-number-style="percent"', html)
    assert "<time" not in html
    assert not re.search(r"\d,\d{3}|\d\.\d{3}\b", re.sub(r'="[^"]*"', "", html))


def test_unavailable_snapshot_shows_the_reason_and_no_chart(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(available=False, reason="IMAP master login failed")))
    assert _state(html) == "unavailable"
    assert "IMAP master login failed" in html
    assert "<canvas" not in html
    assert "data-quota-row" not in html


def test_unreadable_source_and_missing_source_are_unavailable(world: ApiWorld) -> None:
    broken = _tile(world, FakeSource(RuntimeError("boom")))
    assert _state(broken) == "unavailable"
    assert "Unknown: quota data could not be read" in broken
    assert "Unreadable" not in broken
    assert "boom" not in broken
    missing = _tile(world, None)
    assert _state(missing) == "unavailable"
    assert "Unavailable: quota access is not configured" in missing


def _kind(html: str) -> str:
    return re.search(r'data-tile-reason-kind="([^"]+)"', html).group(1)


def test_missing_source_and_loading_snapshot_are_unavailable_never_unreadable(world: ApiWorld) -> None:
    for source in (None, FakeSource(_snapshot(available=False, reason=imap_quota.REASON_LOADING))):
        html = _tile(world, source)
        assert _kind(html) == "unavailable"
        assert ">Unavailable</p>" in html
        assert "Unreadable" not in html
        assert "could not be read" not in html


def test_a_failed_login_is_unknown_with_its_reason_as_detail(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(available=False, reason="IMAP master login failed")))
    assert _kind(html) == "unreadable"
    assert ">Unknown</p>" in html
    assert "IMAP master login failed" in html


def test_empty_snapshot_is_a_neutral_empty_state(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot()))
    assert "data-quota-empty" in html
    assert "<canvas" not in html
    assert _state(html) != "unavailable"


def test_only_unlimited_and_unknown_rows_show_the_table_open_without_a_chart(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(MIXED[2], MIXED[3])))
    assert "<canvas" not in html
    assert '<details class="tile-services quota-all" open>' in html


def test_only_demo_data_is_marked_simulated(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    assert world.services.adapter.simulated is True
    assert _state(html) == "simulated"
    simulated, _ = quota_tile(FakeSource(_snapshot(*MIXED)), simulated=True)
    assert simulated.reason == "Sample data from the simulated adapter"
    real, value = quota_tile(FakeSource(_snapshot(*MIXED)), simulated=False)
    assert real.state is TileState.AVAILABLE
    assert value is not None


def test_tile_is_registered_and_layouts_without_it_still_load() -> None:
    assert "quota-usage" in {tile.id for tile in TILES}
    stored = [{**vars(item), "hidden": False} for item in default_layout() if item.id == "traffic-24h"]
    stored += [vars(item) for item in default_layout() if item.id not in {"quota-usage", "traffic-24h"}]
    completed = complete_stored_layout(stored)
    placements = validate_layout(LAYOUT_VERSION, completed)
    added = next(item for item in placements if item.id == "quota-usage")
    assert not added.hidden
    assert added.y >= DEFAULT_ROW - 1


def test_dashboard_page_loads_the_quota_script_and_keeps_the_canvas_out_of_htmx(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_snapshot(*MIXED)))
    html = Browser(world).get("/ui/dashboard").text
    assert "/static/js/quota-usage-chart.js" in html
    card = html[html.index('id="tile-quota-usage"') :]
    card = card[: card.index("</article>")]
    assert '<canvas id="chart-quota-usage"' in card
    assert "hx-" not in card
    assert "data-chart " not in card


def _mailboxes(world: ApiWorld, source: FakeSource | None) -> str:
    world.services.dashboard.use_quota_usage(source)
    return Browser(world).get("/ui/mailboxes").text


def test_the_mailboxes_page_holds_the_quota_table_in_its_own_tab_under_the_quota_anchor(world: ApiWorld) -> None:
    html = _mailboxes(world, FakeSource(_snapshot(*MIXED)))
    section = html[html.index('id="quota"') :]
    assert "data-quota-section" in html
    assert 'id="mailbox-list-tab"' in html
    assert 'id="quota-tab"' in html
    assert 'aria-labelledby="quota-tab"' in html
    assert html.index('id="quota-pane"') < html.index('id="quota"')
    assert html.index('id="mailbox-list-pane"') < html.index('id="quota-pane"')
    assert 'href="/ui/mailboxes/new"' in html
    assert 'data-ui-tab-owner="mailbox-list-tab"' in html
    assert _rows(section)[0] == "over@example.org"
    assert len(_rows(section)) == len(MIXED)
    assert "<canvas" not in section
    assert Browser(world).client.get("/ui/quota", follow_redirects=False).status_code == HTTPStatus.NOT_FOUND


def test_an_unreadable_quota_source_shows_guidance_instead_of_an_empty_table(world: ApiWorld) -> None:
    html = _mailboxes(world, FakeSource(_snapshot(available=False, reason="IMAP master login failed")))
    section = html[html.index('id="quota"') :]
    assert "data-quota-unavailable" in section
    assert "IMAP master login failed" in section
    assert "data-quota-row" not in section


def _list_pane(html: str) -> str:
    pane = html[html.index('id="mailbox-list-pane"') : html.index('id="quota-pane"')]
    return pane[pane.index("<tbody") : pane.index("</tbody>")]


def test_the_mailbox_list_takes_its_storage_usage_from_the_quota_snapshot(world: ApiWorld) -> None:
    used = MailboxQuotaUsage("anna@example.org", 5 * GIB, GIB * 10, "ok")
    cell = _list_pane(_mailboxes(world, FakeSource(_snapshot(used))))
    assert f'<span data-bytes="{5 * GIB}">' in cell
    assert "not read for this list" not in cell
    assert "Unknown" not in _visible(cell)


def test_the_mailbox_list_shows_a_mailbox_without_a_limit_as_n_a_with_the_disabled_reason(world: ApiWorld) -> None:
    free = MailboxQuotaUsage("anna@example.org", None, None, "unlimited")
    cell = _list_pane(_mailboxes(world, FakeSource(_snapshot(free))))
    assert ">n/a</span>" in cell
    assert f"Disabled: {REASON_UNLIMITED}" in cell
    assert "data-bytes" not in cell
    assert "Unknown" not in _visible(cell)


def test_the_mailbox_list_shows_analyzing_while_the_row_is_pending_and_unknown_after_a_failed_read(
    world: ApiWorld,
) -> None:
    waiting = MailboxQuotaUsage("anna@example.org", None, None, "pending")
    pending = _list_pane(_mailboxes(world, FakeSource(_reading(waiting))))
    assert "ui-status-analyzing" in pending
    assert "n/a" not in pending
    failed = MailboxQuotaUsage("anna@example.org", None, None, "unknown", "Mailbox read failed")
    settled = _list_pane(_mailboxes(world, FakeSource(_snapshot(failed))))
    assert ">n/a</span>" in settled
    assert "Unknown: Mailbox read failed" in settled


def test_the_mailbox_list_names_an_unavailable_quota_source_instead_of_unknown(world: ApiWorld) -> None:
    cell = _list_pane(_mailboxes(world, None))
    assert ">n/a</span>" in cell
    assert "Unavailable: quota access is not configured" in cell
    assert "not read for this list" not in cell


def test_the_dashboard_mailboxes_card_links_to_the_mailboxes_page_with_mailboxes_near_quota(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_snapshot(*MIXED)))
    html = Browser(world).get("/ui/dashboard").text
    card = html[html.index('id="card-mailboxes"') :]
    assert 'href="/ui/mailboxes"' in card[: card.index("</article>")]


MAILBOXES_QUOTA_URL = "/ui/mailboxes/quota-usage"
EMPTY_CELLS = 3
LIMIT_AND_SHARE = 2


def _loading() -> QuotaUsageSnapshot:
    return QuotaUsageSnapshot(OBSERVED, (), False, imap_quota.REASON_LOADING, pending=True)


def _reading(*rows: MailboxQuotaUsage) -> QuotaUsageSnapshot:
    return QuotaUsageSnapshot(OBSERVED, rows, True, None, pending=True)


PENDING_ROWS = (
    MailboxQuotaUsage("read@example.org", GIB // 10, GIB, "ok"),
    MailboxQuotaUsage("fresh@example.org", None, None, "pending"),
)


def _row(html: str, address: str) -> str:
    return re.search(rf'<tr data-quota-row data-address="{re.escape(address)}".*?</tr>', html, re.DOTALL).group(0)


def _visible(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", re.sub(r'<span class="material-icons[^>]*>[^<]*</span>', "", html))


def test_the_first_read_shows_analyzing_instead_of_unavailable_and_asks_again(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_loading()))
    assert "data-tile-pending" in html
    assert "Analyzing" in _visible(html)
    assert "Quota usage is being read in the background" in html
    assert 'data-pending data-pending-interval="5000" data-pending-limit="24"' in html
    assert "data-tile-reason-kind" not in html


def test_a_pending_row_shows_analyzing_in_every_cell_and_the_reader_rows_keep_their_values(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_reading(*PENDING_ROWS)))
    fresh = _row(html, "fresh@example.org")
    assert 'data-read="pending"' in fresh
    assert "Analyzing" in _visible(fresh)
    assert fresh.count("ui-status-compact") == EMPTY_CELLS
    assert "–" not in fresh
    assert "n/a" not in fresh
    assert "data-used" not in fresh
    read = _row(html, "read@example.org")
    assert "Analyzing" not in _visible(read)
    assert "data-bytes" in read
    assert "data-pending " in html


def test_a_row_that_was_read_and_failed_is_unknown_with_its_reason_never_analyzing(world: ApiWorld) -> None:
    failed = (MailboxQuotaUsage("fresh@example.org", None, None, "unknown", imap_quota.ROW_NOT_YET_KNOWN),)
    html = _tile(world, FakeSource(_snapshot(*failed)))
    row = _row(html, "fresh@example.org")
    assert "Unknown" in _visible(row)
    assert "Analyzing" not in _visible(row)
    assert imap_quota.ROW_NOT_YET_KNOWN in row
    assert 'title="Mailbox not yet known to the mail server"' in row
    assert row.count(">n/a</span>") == EMPTY_CELLS
    assert "–" not in row
    assert "data-pending" not in html


def test_a_finished_read_replaces_analyzing_with_the_values(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    assert "Analyzing" not in _visible(html)
    assert "data-pending" not in html
    assert "hourglass_empty" not in html


@pytest.mark.parametrize(
    "reason", [imap_quota.REASON_NOT_PROVISIONED, imap_quota.REASON_LOGIN, "quota access is not configured"]
)
def test_a_permanent_or_failed_quota_source_is_never_analyzing(world: ApiWorld, reason: str) -> None:
    html = _tile(world, FakeSource(_snapshot(available=False, reason=reason)))
    assert "Analyzing" not in _visible(html)
    assert "data-pending" not in html


def test_the_tile_settles_as_unavailable_with_a_reason_after_the_last_refresh(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_loading()))
    browser = Browser(world)
    waiting = browser.get(f"{TILE_URL}?pending={REFRESH_LIMIT - 1}").text
    assert "Analyzing" in _visible(waiting)
    settled = browser.get(f"{TILE_URL}?pending={REFRESH_LIMIT}").text
    assert "Analyzing" not in _visible(settled)
    assert "data-pending" not in settled
    assert REASON_REFRESH_EXHAUSTED in settled


def test_pending_rows_settle_as_unknown_with_a_reason_after_the_last_refresh(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_reading(*PENDING_ROWS)))
    row = _row(Browser(world).get(f"{TILE_URL}?pending={REFRESH_LIMIT}").text, "fresh@example.org")
    assert "Analyzing" not in _visible(row)
    assert "Unknown" in _visible(row)
    assert REASON_REFRESH_EXHAUSTED in row


def test_the_refresh_counter_is_bounded(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_loading()))
    browser = Browser(world)
    assert browser.get(f"{TILE_URL}?pending={REFRESH_LIMIT + 1}").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert browser.get(f"{MAILBOXES_QUOTA_URL}?pending=-1").status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_the_mailboxes_panel_refreshes_itself_only_while_pending_and_only_on_its_container(world: ApiWorld) -> None:
    html = _mailboxes(world, FakeSource(_reading(*PENDING_ROWS)))
    section = html[html.index('id="quota"') :]
    section = section[: section.index("</section>")]
    opening = section[: section.index(">")]
    assert 'hx-get="/ui/mailboxes/quota-usage?pending=1"' in opening
    assert 'hx-trigger="load delay:5s, dms-pending-resume"' in opening
    assert 'aria-live="polite"' in opening
    assert section.count("aria-live") == 1
    assert "Analyzing" in _visible(_row(section, "fresh@example.org"))
    done = _mailboxes(world, FakeSource(_snapshot(*MIXED)))
    assert "data-pending-refresh" not in done
    assert "aria-live" not in done[done.index('id="quota"') : done.index("</section>", done.index('id="quota"'))]


def test_the_mailboxes_fragment_counts_up_and_stops_at_the_limit(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_reading(*PENDING_ROWS)))
    browser = Browser(world)
    middle = browser.get(f"{MAILBOXES_QUOTA_URL}?pending=3").text
    assert 'hx-get="/ui/mailboxes/quota-usage?pending=4"' in middle
    last = browser.get(f"{MAILBOXES_QUOTA_URL}?pending={REFRESH_LIMIT}").text
    assert "data-pending-refresh" not in last
    assert "Analyzing" not in _visible(last)
    assert REASON_REFRESH_EXHAUSTED in last


def test_the_api_keeps_its_representation_while_the_web_shows_analyzing(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_reading(*PENDING_ROWS)))
    api = world.signed_in()
    tile = {item["id"]: item for item in api.get("/dashboard/tiles").json()["items"]}["quota-usage"]
    rows = {row["address"]: row for row in tile["value"]["rows"]}
    assert rows["fresh@example.org"] == {
        "address": "fresh@example.org",
        "used_bytes": None,
        "limit_bytes": None,
        "ratio": None,
        "level": "unknown",
    }
    assert "pending" not in tile
    world.services.dashboard.use_quota_usage(FakeSource(_loading()))
    loading = {item["id"]: item for item in api.get("/dashboard/tiles").json()["items"]}["quota-usage"]
    assert (loading["state"], loading["value"]) == ("unavailable", None)
    assert loading["reason"] == imap_quota.REASON_LOADING
