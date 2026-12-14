#!/usr/bin/env python3
#
# tests/services/test_dashboard_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operator overview of the default dashboard: header state, next action, core cards and guidance."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.adapters.contract import ServiceObservation, ServiceRole, ServiceState
from app.runtime.startup_phase import STARTUP
from app.services.dashboard import (
    REASON_KIND_LABELS,
    TileView,
    service_status_value,
    settle_tile,
    traffic_total,
)
from app.services.dashboard_overview import (
    CheckTimes,
    DataQuality,
    OperatingState,
    TrafficSummary,
    build_overview,
)
from app.services.dms_views import ServiceRuntime, _runtime_row
from app.services.metrics import Delta
from app.services.read_state import REFRESH_LIMIT
from app.services.readiness import ReadinessFacts, assess
from app.services.service_condition import SERVICE_STATUS_MAX_AGE
from app.services.service_widget import build_service_widget
from app.services.tiles import HERO_IDS, TILES, TileState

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


def tile(tile_id, value, state=TileState.AVAILABLE, reason="", reason_kind=""):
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
        reason_kind,
    )


NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
FRESH = NOW - timedelta(seconds=5)
OUTDATED = NOW - SERVICE_STATUS_MAX_AGE - timedelta(seconds=1)


def checked(name, state="active", *, at=FRESH, role=ServiceRole.CORE):
    return ServiceState(service=name, state=state, role=role, observation=ServiceObservation.CHECKED, checked_at=at)


def unobserved(name, observation, *, role=ServiceRole.OTHER):
    state = "inactive" if observation is ServiceObservation.DISABLED and role is ServiceRole.OTHER else "unknown"
    return ServiceState(service=name, state=state, role=role, observation=observation)


def core(smtp="active", submission="active", imap="active", *, at=FRESH):
    return [checked("smtp", smtp, at=at), checked("submission", submission, at=at), checked("imap", imap, at=at)]


def services(*items, stale_since=None):
    return service_status_value(list(items), NOW, stale_since=stale_since)


def queue(total=0, deferred=0):
    return {"state": "zero" if total == 0 else "known", "reason": None, "total": total, "deferred": deferred}


def tiles_of(**values):
    defaults = {
        "mailboxes": {"mailboxes": 1, "domains": 1},
        "queue": queue(),
        "dms-status": services(*core(), *[unobserved(f"o{i}", ServiceObservation.NOT_OBSERVABLE) for i in range(11)]),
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
        "quota-usage": tile(
            "quota-usage", None, TileState.UNAVAILABLE, "Quota data could not be read", reason_kind="unreadable"
        ),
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
    assert overview.production_ready is True
    assert overview.gaps == ()
    assert [item.id for item in overview.cards] == ["system", "mail-flow", "open-issues", "mailboxes"]
    assert [item.id for item in overview.cards] == list(HERO_IDS)
    assert all(item.lines for item in overview.cards)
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
    assert overview.action.href == "/ui/system?tab=services"
    system = card(overview, "system")
    assert figures(system)["Core checks"] is None
    assert system.quality is DataQuality.UNKNOWN
    flow = card(overview, "mail-flow")
    assert figures(flow)["Queued"] == "0"
    assert "Last 24 h" not in figures(flow)
    assert flow.quality is DataQuality.PARTIAL
    issues = figures(card(overview, "open-issues"))
    assert issues["Pending changes"] == "1"
    assert issues["Differences"] == "0"
    mailboxes = card(overview, "mailboxes")
    assert figures(mailboxes)["Quota monitoring"] == "Unknown (unreadable)"
    assert mailboxes.quality is DataQuality.PARTIAL
    assert {gap.code for gap in overview.gaps} == {"services", "traffic", "quota", "spam"}
    assert all(gap.link.href.startswith("/ui/") for gap in overview.gaps)


def overview_of(*items, readiness=OBSERVED, **kwargs):
    tiles = tiles_of(**{"dms-status": services(*items, **kwargs)})
    return build_overview(tiles, assess(readiness), simulated=False, times=CheckTimes(CHECKED_AT))


def system_figures(overview):
    return figures(card(overview, "system"))


def test_only_an_open_imaps_check_never_makes_the_mail_server_healthy():
    overview = overview_of(checked("imap"))
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    assert overview.label == "Partially verified"
    assert system_figures(overview)["Core checks"] == "1 of 3 confirmed"


@pytest.mark.parametrize(
    "missing",
    [
        unobserved("imap", ServiceObservation.NOT_OBSERVABLE, role=ServiceRole.CORE),
        ServiceState(
            service="imap",
            state="unknown",
            role=ServiceRole.CORE,
            observation=ServiceObservation.UNAVAILABLE,
            detail="No check has run yet",
        ),
    ],
    ids=["not-observable", "unavailable"],
)
def test_a_core_check_that_is_unknown_keeps_the_state_partially_verified_and_not_failed(missing):
    overview = overview_of(*core()[:2], missing)
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    assert system_figures(overview)["Core checks"] == "2 of 3 confirmed"
    assert overview.action.href == "/ui/system?tab=services"
    assert {gap.code for gap in overview.gaps} >= {"services"}


def test_a_core_result_older_than_the_freshness_bound_is_outdated_and_no_current_proof():
    overview = overview_of(*core()[:2], checked("imap", at=OUTDATED))
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    system = card(overview, "system")
    assert figures(system)["Core checks"] == "2 of 3 confirmed (outdated)"
    assert system.quality is DataQuality.STALE
    assert "IMAPS (993): Active (outdated)" in system.details


def test_a_core_result_without_a_check_time_is_outdated():
    overview = overview_of(*core()[:2], checked("imap", at=None))
    assert overview.state is OperatingState.PARTIALLY_VERIFIED


def test_all_core_checks_fresh_and_active_is_healthy_with_unobservable_and_disabled_services():
    others = [unobserved(f"o{i}", ServiceObservation.NOT_OBSERVABLE) for i in range(11)]
    others.append(unobserved("opendkim", ServiceObservation.DISABLED))
    overview = overview_of(*core(), *others)
    assert overview.state is OperatingState.HEALTHY
    assert system_figures(overview)["Core checks"] == "3 of 3 confirmed"
    labels = card(overview, "system").details
    assert "opendkim: Disabled in the profile" in labels
    assert "o0: Unknown" in labels
    assert "SMTP (25): Active" in labels


def test_a_disabled_core_service_is_not_required():
    imap = unobserved("imap", ServiceObservation.DISABLED, role=ServiceRole.CORE)
    overview = overview_of(*core()[:2], imap)
    assert overview.state is OperatingState.HEALTHY
    assert system_figures(overview)["Core checks"] == "2 of 2 confirmed"


def test_a_fresh_failed_core_check_is_degraded_and_points_to_the_service_status():
    overview = overview_of(*core(submission="inactive"))
    assert overview.state is OperatingState.DEGRADED
    assert overview.action.href == "/ui/system?tab=services"
    assert system_figures(overview)["Core checks"] == "2 of 3 confirmed (1 failed)"
    assert "Submission (587): Failed" in card(overview, "system").details


def test_an_outdated_failure_is_not_a_current_proof_of_an_outage():
    overview = overview_of(*core()[:2], checked("imap", "inactive", at=OUTDATED))
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    assert "IMAPS (993): Failed (outdated)" in card(overview, "system").details


def test_a_result_served_after_a_failed_read_is_outdated_even_if_it_is_young():
    overview = overview_of(*core(), stale_since=NOW - timedelta(minutes=1))
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    assert card(overview, "system").quality is DataQuality.STALE


def rspamd(state="active", observation=ServiceObservation.CHECKED, at=FRESH):
    return ServiceState(
        service="rspamd",
        state=state,
        role=ServiceRole.MONITORED,
        observation=observation,
        checked_at=at if observation is ServiceObservation.CHECKED else None,
    )


def test_a_failed_rspamd_keeps_the_core_state_but_is_named_and_listed_as_an_issue():
    overview = overview_of(*core(), rspamd("inactive"))
    assert overview.state is OperatingState.HEALTHY
    assert overview.summary.endswith("Rspamd is down.")
    assert system_figures(overview)["Rspamd"] == "Failed"
    assert figures(card(overview, "open-issues"))["Rspamd down"] == "Yes"


@pytest.mark.parametrize(
    "monitor",
    [rspamd("unknown", ServiceObservation.NOT_OBSERVABLE), rspamd("unknown", ServiceObservation.UNAVAILABLE)],
    ids=["not-observable", "unavailable"],
)
def test_missing_rspamd_observability_is_no_outage(monitor):
    overview = overview_of(*core(), monitor)
    assert overview.state is OperatingState.HEALTHY
    assert "Rspamd is down" not in overview.summary
    assert "Rspamd down" not in figures(card(overview, "open-issues"))


def test_a_disabled_rspamd_is_not_shown_on_the_system_card():
    overview = overview_of(*core(), rspamd("unknown", ServiceObservation.DISABLED))
    assert overview.state is OperatingState.HEALTHY
    assert "Rspamd" not in system_figures(overview)


@pytest.mark.parametrize(
    "tile_value",
    [
        services(*core(), stale_since=None) | {"readable": False},
        services(unobserved("imap", ServiceObservation.NOT_OBSERVABLE, role=ServiceRole.CORE)),
    ],
    ids=["unreadable", "nothing-confirmed"],
)
def test_a_verified_onboarding_with_missing_service_observability_is_never_verification_pending(tile_value):
    tiles = tiles_of(**{"dms-status": tile_value})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    assert system_figures(overview)["Onboarding verification"] == "Complete"


def test_a_service_status_that_could_not_be_read_has_no_core_checks_and_an_unknown_card():
    unreadable = {"overall": "partially_verified", "readable": False, "services": [], "monitor": None}
    overview = build_overview(
        tiles_of(**{"dms-status": unreadable}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    assert overview.state is OperatingState.PARTIALLY_VERIFIED
    assert system_figures(overview)["Core checks"] is None
    assert card(overview, "system").quality is DataQuality.UNKNOWN
    assert next(gap.text for gap in overview.gaps if gap.code == "services") == "Service status: Unknown"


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
    assert overview.action.href == "/ui/changes#changes-deviations"


def test_drift_that_was_never_checked_is_not_shown_as_zero():
    tiles = tiles_of(drift={"checked": False})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert figures(card(overview, "open-issues"))["Differences"] == "Unknown (not checked yet)"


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


def test_a_stale_quota_reading_is_unknown_with_outdated_as_the_reason():
    rows = [{"address": "a", "level": "ok"}]
    tiles = tiles_of(**{"quota-usage": {"rows": rows, "stale_since": NOW.isoformat()}})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    mailboxes = card(overview, "mailboxes")
    assert figures(mailboxes)["Quota monitoring"] == "Unknown (outdated)"
    assert mailboxes.quality is DataQuality.STALE
    assert (mailboxes.status, mailboxes.status_text) == ("unknown", "Storage usage is outdated; the last read failed.")
    assert next(gap.text for gap in overview.gaps if gap.code == "quota") == "Quota usage: Unknown (outdated)"


def test_a_stale_mailbox_list_is_never_verified_even_with_a_complete_quota_reading():
    rows = [{"address": "a", "level": "ok"}]
    tiles = tiles_of(
        **{"quota-usage": {"rows": rows}, "mailboxes": {"mailboxes": 1, "domains": 1, "stale_since": NOW.isoformat()}}
    )
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert card(overview, "mailboxes").quality is DataQuality.STALE


def test_a_quota_warning_beside_unreadable_rows_is_counted_but_never_verified():
    rows = [{"address": "a", "level": "warning"}, {"address": "b", "level": "unknown"}]
    overview = build_overview(
        tiles_of(**{"quota-usage": {"rows": rows}}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    mailboxes = card(overview, "mailboxes")
    assert figures(mailboxes)["Quota monitoring"] == "1 near or over limit, partly unreadable"
    assert mailboxes.quality is DataQuality.PARTIAL
    assert figures(card(overview, "open-issues"))["Mailboxes near quota"] == "1"
    assert "quota" in {gap.code for gap in overview.gaps}


@pytest.mark.parametrize(
    ("kind", "label"),
    [
        ("unavailable", "Unavailable"),
        ("unreadable", "Unknown (unreadable)"),
        ("not_supported", "Not supported by the current DMS Manager adapter"),
    ],
)
def test_the_quota_tile_names_why_it_has_no_value_without_suggesting_a_read_error(kind, label):
    assert REASON_KIND_LABELS[kind] == label
    tiles = tiles_of(**{"quota-usage": tile("quota-usage", None, TileState.UNAVAILABLE, "x", reason_kind=kind)})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert figures(card(overview, "mailboxes"))["Quota monitoring"] == label
    assert next(gap.text for gap in overview.gaps if gap.code == "quota") == f"Quota usage: {label}"


def test_spam_and_traffic_gaps_distinguish_not_supported_from_unavailable_and_are_never_unreadable():
    tiles = tiles_of(
        **{
            "spam-rate": tile("spam-rate", None, TileState.UNAVAILABLE, "x", reason_kind="not_supported"),
            "traffic-24h": tile("traffic-24h", None, TileState.UNAVAILABLE, "x", reason_kind="unreadable"),
        }
    )
    overview = build_overview(
        tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(None, None)
    )
    texts = {gap.code: gap.text for gap in overview.gaps}
    assert texts["spam"] == "Spam statistics: Not supported by the current DMS Manager adapter"
    assert texts["traffic"] == "Mail traffic: Unavailable"


def test_an_available_spam_tile_without_a_measured_rate_is_unavailable_not_unsupported():
    no_rate = {"rate": None, "reason": "no valid interval", "coverage": {"valid": 0, "expected": 24}}
    overview = build_overview(
        tiles_of(**{"spam-rate": no_rate}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    assert next(gap.text for gap in overview.gaps if gap.code == "spam") == "Spam statistics: Unavailable"


def test_the_simulated_adapter_never_counts_as_failed():
    facts = ReadinessFacts(setup_offered=False, prepared=False, dms_reachable=False)
    tiles = tiles_of()
    tiles["queue"] = replace(tiles["queue"], simulated=True)
    tiles["mailboxes"] = replace(tiles["mailboxes"], simulated=True)
    overview = build_overview(tiles, assess(facts), simulated=True, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.HEALTHY
    assert overview.simulated
    assert "Simulated data" in card(overview, "system").summary
    assert "Simulated data" in card(overview, "mail-flow").summary
    mailboxes = card(overview, "mailboxes")
    assert "Simulated data" in mailboxes.summary
    assert mailboxes.link.href == "/ui/mailboxes"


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
    assert figures(card(overview, "system"))["Onboarding verification"] == "Pending"


def test_an_activation_waiting_for_the_postmaster_login_is_pending_and_points_to_the_setup_page():
    facts = replace(OBSERVED, activation="starting")
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.VERIFICATION_PENDING
    assert figures(card(overview, "system"))["Onboarding verification"] == "Pending"
    assert overview.action is not None
    assert overview.action.href == "/ui/setup"


def test_a_failed_check_is_never_shown_as_healthy_or_as_nothing_failed():
    facts = replace(OBSERVED, version_confirmed=False)
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    issues = card(overview, "open-issues")
    assert figures(issues).get("Failed checks") == "1"
    assert (issues.headline, issues.status) == ("1", "failed")
    assert issues.link is not None and issues.link.href == "/ui/system?tab=services"
    assert overview.state is OperatingState.DEGRADED
    assert "Nothing failed" not in overview.summary


def test_open_production_items_of_a_fresh_install_are_not_counted_as_failed_issues():
    facts = replace(OBSERVED, tls_trusted=False, dns_configured=False)
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    issues = card(overview, "open-issues")
    assert (issues.headline, issues.status, issues.summary) == ("0", "", "No open issues")
    assert "Failed checks" not in figures(issues)
    assert issues.link is None
    assert "2 production readiness items open, not counted here" in issues.facts
    assert overview.state is OperatingState.HEALTHY


def test_a_failed_check_during_an_open_activation_is_verification_pending_not_degraded():
    facts = replace(OBSERVED, version_confirmed=False, activation="starting")
    overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    assert overview.state is OperatingState.VERIFICATION_PENDING


def test_a_failed_check_inside_the_start_up_window_is_not_degraded():
    facts = replace(OBSERVED, version_confirmed=False)
    STARTUP.begin()
    try:
        overview = build_overview(tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT))
    finally:
        STARTUP.end()
    assert overview.state is not OperatingState.DEGRADED


LAST_OK = "2026-11-30T11:00:00+00:00"


def test_the_system_card_never_shows_a_time_without_a_proven_successful_check():
    overview = build_overview(tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    line = card(overview, "system").lines[2]
    assert (line.label, line.value, line.as_time) == ("Last successful check", "Unknown (never verified)", False)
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


@pytest.mark.parametrize(
    ("coverage", "quality", "suffix"),
    [(1.0, DataQuality.VERIFIED, ""), (1 / 24, DataQuality.PARTIAL, " (partial, 4% of intervals)")],
)
def test_the_traffic_sum_is_verified_only_with_sufficient_interval_coverage(coverage, quality, suffix):
    traffic = TrafficSummary(12, 7, coverage)
    overview = build_overview(
        tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=traffic
    )
    flow = card(overview, "mail-flow")
    assert figures(flow)["Last 24 h"] == f"12 in, 7 out{suffix}"
    assert flow.quality is quality


def _delta(value):
    return Delta(datetime(2026, 11, 29, tzinfo=UTC), value, None if value is not None else "missed")


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([1] * 4, (4, 1.0)),
        ([5, None, None, None], (5, 0.25)),
        ([2, None, 3, None], (5, 0.5)),
        ([None, 4, 1, 2], (7, 0.75)),
        ([None] * 4, (None, 0.0)),
        ([], (None, 0.0)),
    ],
)
def test_traffic_total_reports_sum_and_coverage_of_valid_intervals(values, expected):
    assert traffic_total([_delta(value) for value in values], 4) == expected


def test_the_production_notice_counts_and_names_the_open_readiness_items():
    facts = replace(OBSERVED, tls_trusted=None, dns_configured=None)
    overview = build_overview(
        tiles_of(), assess(facts), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(12, 7)
    )
    assert overview.production == "Not yet production ready: 2 checks open (TLS trust, DNS records)."
    assert overview.production_ready is False


def test_core_cards_carry_plain_wording_and_an_issue_total_that_never_hides_unknowns():
    rows = [{"address": "a", "level": "critical"}]
    tiles = tiles_of(**{"pending-changes": {"count": 1}, "drift": {"checked": False}, "quota-usage": {"rows": rows}})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    issues = card(overview, "open-issues")
    assert issues.headline == "2"
    assert issues.facts[:2] == ("1 pending change", "0 failed checks")
    assert "Differences not checked yet" in issues.facts
    assert issues.status == "action_required"
    flow = card(overview, "mail-flow")
    assert (flow.status, flow.status_text) == (
        "unavailable",
        "Traffic statistics are not available from this mail server.",
    )
    assert card(overview, "mailboxes").summary == "1 mailbox in 1 domain"
    unread = build_overview(partial_tiles(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert (card(unread, "mailboxes").status, card(unread, "mailboxes").status_text) == (
        "unknown",
        "Storage usage is not read.",
    )


def test_open_issues_never_shows_a_clean_zero_while_the_checks_are_not_read():
    overview = build_overview(tiles_of(), None, simulated=False, times=CheckTimes(CHECKED_AT))
    issues = card(overview, "open-issues")
    assert "Failed checks not read" in issues.facts
    assert issues.summary == "No issues found so far"
    assert issues.status == "unknown"


def test_open_issues_headline_is_unknown_while_the_drift_check_is_missing():
    tiles = tiles_of(drift={"checked": False, "complete": False, "drift_count": 0})
    overview = build_overview(tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT))
    assert card(overview, "open-issues").headline is None


def test_a_missing_outbound_count_is_a_traffic_gap():
    overview = build_overview(
        tiles_of(), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(12, None)
    )
    assert any(gap.code == "traffic" for gap in overview.gaps)


def test_a_pending_quota_read_is_analyzing_and_a_settled_one_is_never_claimed_complete():
    rows = [{"address": "a", "level": "unknown"}]
    pending = replace(tile("quota-usage", {"rows": rows}), pending=True)
    overview = build_overview(
        tiles_of(**{"quota-usage": pending}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    mailboxes = card(overview, "mailboxes")
    assert figures(mailboxes)["Quota monitoring"] == "Analyzing"
    assert mailboxes.status == "analyzing"
    settled = settle_tile(pending, REFRESH_LIMIT)
    assert not settled.pending
    overview = build_overview(
        tiles_of(**{"quota-usage": settled}), assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT)
    )
    assert figures(card(overview, "mailboxes"))["Quota monitoring"] != "Analyzing"


@pytest.mark.parametrize(
    ("pending", "status"),
    [(True, "analyzing"), (False, "unavailable")],
)
def test_the_mail_flow_statistics_are_analyzing_until_the_first_interval_and_unavailable_after(pending, status):
    spam = replace(
        tile(
            "spam-rate",
            {"rate": None, "reason": "no valid measurement intervals", "coverage": {"valid": 0, "expected": 24}},
        ),
        pending=pending,
    )
    tiles = tiles_of(**{"spam-rate": spam})
    overview = build_overview(
        tiles, assess(OBSERVED), simulated=False, times=CheckTimes(CHECKED_AT), traffic=TrafficSummary(None, None)
    )
    flow = card(overview, "mail-flow")
    assert flow.status == status
    assert ("being read" in flow.status_text) is pending


def widget_of(*items, pending=False):
    rows = {row.service: row for row in (_runtime_row(item, NOW, pending) for item in items)}
    return build_service_widget(list(items), ServiceRuntime(rows))


def test_the_services_widget_is_healthy_when_every_checked_service_is_active_and_names_the_unchecked_ones():
    widget = widget_of(
        *core(),
        unobserved("a", ServiceObservation.NOT_OBSERVABLE),
        unobserved("b", ServiceObservation.NOT_OBSERVABLE),
        unobserved("c", ServiceObservation.DISABLED),
    )
    assert widget.healthy
    assert widget.problems == ()
    assert widget.caption == "3 checked · 2 not observable · 1 disabled"


def test_an_inactive_service_is_listed_and_the_healthy_ones_are_not():
    widget = widget_of(*core(imap="inactive"))
    assert not widget.healthy
    assert [(p.service, p.badge) for p in widget.problems] == [("imap", "inactive")]


def test_a_service_with_an_intended_check_but_no_answer_is_listed_as_unknown():
    missing = ServiceState(
        service="rspamd",
        state="unknown",
        role=ServiceRole.MONITORED,
        observation=ServiceObservation.UNAVAILABLE,
        detail="The probe timed out",
    )
    widget = widget_of(*core(), missing)
    assert [(p.service, p.badge) for p in widget.problems] == [("rspamd", "unknown")]
    assert "The probe timed out" in widget.problems[0].reason
    assert widget.checked == len(core())


def test_an_outdated_check_is_listed_as_unknown_with_the_age_reason():
    widget = widget_of(*core(at=OUTDATED))
    assert {p.badge for p in widget.problems} == {"unknown"}
    assert "older than" in widget.problems[0].reason


def test_problems_are_sorted_core_first_then_monitored_then_other_and_by_name_inside_a_role():
    items = [
        checked("zeta", "inactive", role=ServiceRole.OTHER),
        checked("rspamd", "inactive", role=ServiceRole.MONITORED),
        checked("smtp", "inactive"),
        checked("alpha", "inactive", role=ServiceRole.OTHER),
        checked("imap", "inactive"),
    ]
    assert [p.service for p in widget_of(*items).problems] == ["imap", "smtp", "rspamd", "alpha", "zeta"]


def test_only_unobservable_and_disabled_services_are_neither_listed_nor_healthy():
    widget = widget_of(unobserved("a", ServiceObservation.NOT_OBSERVABLE), unobserved("b", ServiceObservation.DISABLED))
    assert widget.problems == ()
    assert not widget.healthy
    assert widget.caption == "0 checked · 1 not observable · 1 disabled"


def test_a_service_read_without_rows_is_not_readable_and_never_healthy():
    widget = build_service_widget([], ServiceRuntime({}, "The service check failed: timeout"))
    assert not widget.readable
    assert not widget.healthy
    assert widget.reason == "The service check failed: timeout"
