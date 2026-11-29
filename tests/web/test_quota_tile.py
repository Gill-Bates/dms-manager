#!/usr/bin/env python3
#
# tests/web/test_quota_tile.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Quota tile: states, ordering, markup and the absence of server-side formatted numbers."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest

from app.auth.roles import Role
from app.services.dashboard_layout import complete_stored_layout, validate_layout
from app.services.quota_tile import quota_tile
from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot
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


def test_levels_use_thresholds_at_eighty_and_ninety_five_percent(world: ApiWorld) -> None:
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


def test_unlimited_shows_used_bytes_only_and_unknown_is_never_zero_percent(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    free = re.search(r'<tr data-quota-row data-address="free@example.org".*?</tr>', html, re.DOTALL).group(0)
    assert f'data-used="{3 * GIB}"' in free
    assert "data-limit" not in free
    assert "data-ratio" not in free
    assert "No limit" in free
    unread = re.search(r'<tr data-quota-row data-address="unread@example.org".*?</tr>', html, re.DOTALL).group(0)
    assert "nicht lesbar" in unread
    assert "data-used" not in unread
    assert "data-ratio" not in unread
    assert "0 %" not in unread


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
    assert 'datetime="2026-01-02T13:04:05Z"' in html
    assert not re.search(r"\d,\d{3}|\d\.\d{3}\b", re.sub(r'="[^"]*"', "", html))


def test_unavailable_snapshot_shows_the_reason_and_no_chart(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(available=False, reason="IMAP master login failed")))
    assert _state(html) == "nicht verfügbar"
    assert "IMAP master login failed" in html
    assert "<canvas" not in html
    assert "data-quota-row" not in html


def test_unreadable_source_and_missing_source_are_unavailable(world: ApiWorld) -> None:
    broken = _tile(world, FakeSource(RuntimeError("boom")))
    assert _state(broken) == "nicht verfügbar"
    assert "Quota data could not be read" in broken
    assert "boom" not in broken
    missing = _tile(world, None)
    assert _state(missing) == "nicht verfügbar"
    assert "The quota source is not connected" in missing


def test_empty_snapshot_is_a_neutral_empty_state(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot()))
    assert "data-quota-empty" in html
    assert "<canvas" not in html
    assert _state(html) != "nicht verfügbar"


def test_only_unlimited_and_unknown_rows_show_the_table_open_without_a_chart(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(MIXED[2], MIXED[3])))
    assert "<canvas" not in html
    assert '<details class="tile-services quota-all" open>' in html


def test_only_demo_data_is_marked_simulated(world: ApiWorld) -> None:
    html = _tile(world, FakeSource(_snapshot(*MIXED)))
    assert world.services.adapter.simulated is True
    assert _state(html) == "simuliert"
    real, value = quota_tile(FakeSource(_snapshot(*MIXED)), simulated=False)
    assert real.state is TileState.AVAILABLE
    assert value is not None


def test_tile_is_registered_and_layouts_without_it_still_load() -> None:
    assert "quota-usage" in {tile.id for tile in TILES}
    stored = [vars(item) for item in default_layout() if item.id != "quota-usage"]
    completed = complete_stored_layout(stored)
    placements = validate_layout(LAYOUT_VERSION, completed)
    added = next(item for item in placements if item.id == "quota-usage")
    assert not added.hidden
    assert added.y >= DEFAULT_ROW


def test_dashboard_page_loads_the_quota_script_and_keeps_the_canvas_out_of_htmx(world: ApiWorld) -> None:
    world.services.dashboard.use_quota_usage(FakeSource(_snapshot(*MIXED)))
    html = Browser(world).get("/ui/dashboard").text
    assert "/static/js/quota-usage-chart.js" in html
    card = html[html.index('id="tile-quota-usage"') :]
    card = card[: card.index("</article>")]
    assert '<canvas id="chart-quota-usage"' in card
    assert "hx-" not in card
    assert "data-chart " not in card
