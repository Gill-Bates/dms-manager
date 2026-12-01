#!/usr/bin/env python3
#
# tests/services/test_dashboard_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operator overview of the default dashboard: header state, next action, core cards and guidance."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.services.dashboard import STATE_DEGRADED, STATE_HEALTHY, STATE_UNKNOWN, TileView
from app.services.dashboard_overview import (
    CheckTimes,
    DataQuality,
    OperatingState,
    TrafficSummary,
    build_overview,
)
from app.services.readiness import ReadinessFacts, assess
from app.services.tiles import TILES, TileState

CHECKED_AT = "2026-11-30T12:00:00+00:00"
OBSERVED = ReadinessFacts(
    setup_offered=False,
    prepared=True,
    dms_reachable=True,
    version_confirmed=True,
    tls_trusted=True,
    dns_configured=True,
    postmaster_configured=True,
    activation="verified",
)
_TITLES = {tile.id: tile for tile in TILES}


def tile(tile_id, value, state=TileState.AVAILABLE, reason=""):
    definition = _TITLES[tile_id]
    return TileView(
        tile_id,
        definition.title,
        definition.kind,
        definition.source,
        state,
        reason,
        False,
        None if state is TileState.UNAVAILABLE else value,
    )


def services(overall, *states):
    return {"overall": overall, "services": [{"service": f"s{i}", "state": state} for i, state in enumerate(states)]}


def queue(total=0, deferred=0):
    return {"state": "zero" if total == 0 else "known", "reason": None, "total": total, "deferred": deferred}


def tiles_of(**values):
    defaults = {
        "mailboxes": {"mailboxes": 1, "domains": 1},
        "queue": queue(),
        "dms-status": services(STATE_HEALTHY, "active", "active"),
        "pending-changes": {"count": 0},
        "drift": {"checked": True, "complete": True, "drift_count": 0},
        "spam-rate": {"rate": 0.02, "reason": None, "coverage": {"valid": 24, "expected": 24}},
        "quota-usage": {"rows": [{"address": "a@example.org", "level": "ok"}]},
    }
    defaults.update(values)
    return {
        tile_id: value if isinstance(value, TileView) else tile(tile_id, value) for tile_id, value in defaults.items()
    }


def partial_tiles():
    """1 mailbox, queue 0, spam without a valid interval, DMS status unknown, 1 pending change, drift 0."""
    return {
        **tiles_of(
            queue=queue(),
            **{
                "spam-rate": {"rate": None, "reason": "no valid interval", "coverage": {"valid": 0, "expected": 24}},
                "pending-changes": {"count": 1},
            },
        ),
        "dms-status": tile("dms-status", None, TileState.UNAVAILABLE, "Not verified"),
        "quota-usage": tile("quota-usage", None, TileState.UNAVAILABLE, "Quota data could not be read"),
    }


def card(overview, card_id):
    return next(item for item in overview.cards if item.id == card_id)


def figures(item):
    return {line.label: line.value for line in item.lines}


def test_a_healthy_system_has_one_green_state_no_action_and_a_verified_core():
    overview = build_overview(
        tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(12, 7)
    )
    assert overview.state is OperatingState.HEALTHY
    assert overview.label == "Healthy"
    assert overview.action is None
    assert overview.checked_at == CHECKED_AT
    assert overview.production == "Production ready."
    assert overview.gaps == ()
    assert [item.id for item in overview.cards] == ["system", "mail-flow", "open-issues", "mailboxes"]
    assert {item.quality for item in overview.cards} == {DataQuality.VERIFIED}
    assert figures(card(overview, "mail-flow"))["Last 24 h"] == "12 in, 7 out"


def test_the_partial_first_state_is_verification_pending_with_one_action_and_no_fabricated_zero():
    overview = build_overview(
        partial_tiles(),
        assess(ReadinessFacts(setup_offered=False, prepared=True, dms_reachable=None)),
        simulated=False,
        times=CheckTimes(CHECKED_AT),
        traffic=TrafficSummary(None, None),
    )
    assert overview.state is OperatingState.VERIFICATION_PENDING
    assert overview.action is not None
    assert overview.action.href == "/ui/system/services"
    system = card(overview, "system")
    assert figures(system)["Services"] is None
    assert system.quality is DataQuality.UNKNOWN
    flow = card(overview, "mail-flow")
    assert figures(flow)["Queued"] == "0"
    assert "Last 24 h" not in figures(flow)
    assert flow.quality is DataQuality.PARTIAL
    issues = figures(card(overview, "open-issues"))
    assert issues["Pending changes"] == "1"
    assert issues["Configuration drift"] == "0"
    mailboxes = card(overview, "mailboxes")
    assert figures(mailboxes)["Quota monitoring"] == "Unreadable"
    assert mailboxes.quality is DataQuality.PARTIAL
    assert {gap.code for gap in overview.gaps} == {"services", "traffic", "quota", "spam"}
    assert all(gap.link.href.startswith("/ui/") for gap in overview.gaps)


def test_a_service_status_that_is_unknown_is_not_counted_as_observed():
    tiles = tiles_of(**{"dms-status": services(STATE_UNKNOWN, "active", "unknown")})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.VERIFICATION_PENDING
    assert figures(card(overview, "system"))["Services"] is None


def test_an_inactive_service_is_degraded_and_points_to_the_service_status():
    tiles = tiles_of(**{"dms-status": services(STATE_DEGRADED, "active", "inactive")})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.DEGRADED
    assert overview.action.href == "/ui/system/services"
    assert figures(card(overview, "system"))["Services"] == "1 of 2 active"


@pytest.mark.parametrize(
    "facts",
    [
        ReadinessFacts(setup_offered=False, prepared=False, dms_reachable=False),
        ReadinessFacts(setup_offered=False, prepared=True, dms_reachable=False, activation="failed"),
    ],
    ids=["dms-unreachable", "activation-failed"],
)
def test_an_unreachable_dms_or_a_failed_activation_is_failed_even_without_service_tiles(facts):
    tiles = tiles_of(**{"dms-status": tile("dms-status", None, TileState.UNAVAILABLE, "Not verified")})
    overview = build_overview(tiles, assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.FAILED
    assert overview.label == "Failed"
    assert overview.action is not None


def test_a_failed_activation_points_to_the_activation():
    facts = ReadinessFacts(setup_offered=False, prepared=True, dms_reachable=False, activation="failed")
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.action.href == "/ui/setup"


def test_setup_offered_means_setup_required_and_beats_everything_else():
    facts = ReadinessFacts(setup_offered=True, prepared=False, dms_reachable=False)
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.SETUP_REQUIRED
    assert overview.action.href == "/ui/setup"


def test_a_healthy_system_with_a_pending_change_names_the_review_as_its_only_action():
    tiles = tiles_of(**{"pending-changes": {"count": 2}})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.HEALTHY
    assert overview.action.href == "/ui/changes"


def test_drift_is_the_action_when_nothing_is_pending():
    tiles = tiles_of(drift={"checked": True, "complete": True, "drift_count": 3})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.action.href == "/ui/drift"


def test_drift_that_was_never_checked_is_not_shown_as_zero():
    tiles = tiles_of(drift={"checked": False})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert figures(card(overview, "open-issues"))["Configuration drift"] == "Not checked yet"


def test_an_unreadable_queue_has_no_numbers_and_an_unknown_card():
    tiles = tiles_of(queue={"state": "unknown", "reason": "unreadable", "total": None, "deferred": None})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    flow = card(overview, "mail-flow")
    assert flow.quality is DataQuality.UNKNOWN
    assert figures(flow)["Queued"] is None
    assert figures(flow)["Deferred"] is None
    assert "queue" in {gap.code for gap in overview.gaps}


def test_quota_warnings_are_counted_in_the_mailbox_and_issue_cards():
    rows = [{"address": "a", "level": "critical"}, {"address": "b", "level": "ok"}]
    overview = build_overview(
        tiles_of(**{"quota-usage": {"rows": rows}}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    assert figures(card(overview, "mailboxes"))["Quota monitoring"] == "1 near or over limit"
    assert figures(card(overview, "open-issues"))["Mailboxes near quota"] == "1"


def test_partly_unreadable_quota_never_claims_that_no_mailbox_is_near_its_limit():
    rows = [{"address": "a", "level": "ok"}, {"address": "b", "level": "unknown"}]
    overview = build_overview(
        tiles_of(**{"quota-usage": {"rows": rows}}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    assert figures(card(overview, "mailboxes"))["Quota monitoring"] == "Partly unreadable"
    assert "quota" in {gap.code for gap in overview.gaps}


def test_a_quota_source_that_is_not_connected_is_guidance_not_an_error_value():
    tiles = tiles_of(
        **{"quota-usage": tile("quota-usage", None, TileState.UNAVAILABLE, "The quota source is not connected")}
    )
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert figures(card(overview, "mailboxes"))["Quota monitoring"] == "Not configured"


def test_the_simulated_adapter_never_counts_as_failed():
    facts = ReadinessFacts(setup_offered=False, prepared=False, dms_reachable=False)
    overview = build_overview(tiles_of(), assess(facts), simulated=True, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.HEALTHY
    assert overview.simulated


def test_the_header_text_says_nothing_about_availability():
    for state in OperatingState:
        facts = ReadinessFacts(setup_offered=state is OperatingState.SETUP_REQUIRED)
        overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
        assert "available" not in overview.label.lower()
        assert "available" not in overview.summary.lower()


def test_healthy_needs_a_completed_verification_and_the_card_agrees_with_the_header():
    facts = replace(OBSERVED, activation=None)
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is not OperatingState.HEALTHY
    assert figures(card(overview, "system"))["Verification"] == "Pending"


def test_an_activation_waiting_for_the_postmaster_login_is_pending_and_points_to_the_setup_page():
    facts = replace(OBSERVED, activation="awaiting_external_apply")
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.VERIFICATION_PENDING
    assert figures(card(overview, "system"))["Verification"] == "Pending"
    assert overview.action is not None
    assert overview.action.href == "/ui/setup"


def test_a_failed_check_is_never_shown_as_healthy_or_as_nothing_failed():
    facts = replace(OBSERVED, tls_trusted=False)
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    shown = figures(card(overview, "open-issues")).get("Failed checks")
    assert shown == "1"
    assert overview.state is OperatingState.DEGRADED
    assert "Nothing failed" not in overview.summary


LAST_OK = "2026-11-30T11:00:00+00:00"


def test_the_system_card_never_shows_a_time_without_a_proven_successful_check():
    overview = build_overview(tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    line = card(overview, "system").lines[2]
    assert (line.label, line.value, line.as_time) == ("Last successful check", "Never verified", False)
    assert CHECKED_AT not in {item.value for item in card(overview, "system").lines}


def test_the_system_card_shows_the_time_of_the_last_successful_check_not_the_render_time():
    overview = build_overview(tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT, LAST_OK))
    line = card(overview, "system").lines[2]
    assert (line.label, line.value, line.as_time) == ("Last successful check", LAST_OK, True)
    assert overview.checked_at == CHECKED_AT


def test_a_failed_check_after_a_success_keeps_the_last_successful_time_and_shows_the_failed_state():
    facts = replace(OBSERVED, dms_reachable=False)
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT, LAST_OK))
    assert overview.state is OperatingState.FAILED
    assert figures(card(overview, "system"))["Last successful check"] == LAST_OK
    assert figures(card(overview, "system"))["Mail server"] == "Failed"


def test_the_simulated_adapter_has_no_successful_dms_check():
    overview = build_overview(tiles_of(), assess(OBSERVED), simulated=True, times=CheckTimes(CHECKED_AT, LAST_OK))
    assert figures(card(overview, "system"))["Last successful check"] == "Not applicable"
