#!/usr/bin/env python3
#
# tests/services/test_readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Readiness: never production ready from reachability alone, and unobservable facts stay unknown."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from app.adapters.version_declaration import LockState
from app.executor_link import RUN_DIR_ENV, refresh_probe
from app.services import readiness
from app.services.readiness import (
    EXECUTOR_BUSY_REASON,
    PARTIAL_READ_REASON,
    ConnectionState,
    Level,
    NextStepTarget,
    ReadinessFacts,
    Stage,
    assess,
    connection,
    production_reasons,
)
from tests.executor_world import RUNNING, ExecutorWorld

ALL_TRUE = ReadinessFacts(
    setup_offered=False,
    prepared=True,
    dms_reachable=True,
    version_confirmed=True,
    tls_trusted=True,
    dns_configured=True,
    postmaster_configured=True,
)


def codes(facts: ReadinessFacts) -> set[str]:
    return {reason.code for reason in assess(facts).reasons}


def test_only_fully_observed_facts_make_the_installation_production_ready() -> None:
    result = assess(ALL_TRUE)
    assert result.level is Level.READY
    assert result.headline == "Production ready"
    assert result.stage is Stage.OPERATIONAL
    assert result.reasons == ()


def test_a_reachable_dms_alone_is_not_production_ready() -> None:
    result = assess(ReadinessFacts(dms_reachable=True))
    assert result.level is Level.NOT_PRODUCTION_READY
    assert result.headline == "Not yet production ready"
    assert {"version", "tls", "dns", "postmaster"} <= codes(ReadinessFacts(dms_reachable=True))


def test_no_fact_can_stand_for_the_container_healthcheck() -> None:
    names = {field.name for field in dataclasses.fields(ReadinessFacts)}
    assert not any("health" in name for name in names)


def test_an_offered_setup_wins_over_everything_else() -> None:
    result = assess(dataclasses.replace(ALL_TRUE, setup_offered=True))
    assert result.level is Level.SETUP_REQUIRED
    assert result.headline == "Setup required"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"dms_reachable": False}, "dms"),
        ({"version_confirmed": False}, "version"),
        ({"tls_trusted": False}, "tls"),
        ({"dns_configured": False}, "dns"),
        ({"postmaster_configured": False}, "postmaster"),
    ],
)
def test_each_failed_fact_is_named_as_failed(changes: dict[str, bool], code: str) -> None:
    result = assess(dataclasses.replace(ALL_TRUE, **changes))
    assert result.level is Level.NOT_PRODUCTION_READY
    failed = {reason.code for reason in result.reasons if reason.status == "failed"}
    assert code in failed


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("dms_reachable", "dms"),
        ("version_confirmed", "version"),
        ("tls_trusted", "tls"),
        ("dns_configured", "dns"),
        ("postmaster_configured", "postmaster"),
    ],
)
def test_an_unobserved_fact_is_unknown_and_never_counts_as_fine(field: str, code: str) -> None:
    result = assess(dataclasses.replace(ALL_TRUE, **{field: None}))
    assert result.level is Level.NOT_PRODUCTION_READY
    assert {reason.code: reason.status for reason in result.reasons}[code] == "unknown"


@pytest.mark.parametrize(
    ("facts", "stage"),
    [
        (ReadinessFacts(prepared=True, dms_reachable=False), Stage.PREPARED),
        (ReadinessFacts(prepared=True), Stage.PREPARED),
        (ReadinessFacts(prepared=False, dms_reachable=False), Stage.NOT_STARTED),
        (ReadinessFacts(), Stage.UNKNOWN),
        (ReadinessFacts(dms_reachable=True, version_confirmed=False), Stage.PREPARED),
        (ReadinessFacts(dms_reachable=True, version_confirmed=True), Stage.OPERATIONAL),
    ],
)
def test_prepared_and_operational_are_told_apart(facts: ReadinessFacts, stage: Stage) -> None:
    assert assess(facts).stage is stage


def test_the_stage_labels_say_prepared_only_or_operational() -> None:
    assert assess(ReadinessFacts(prepared=True)).stage_label == "DMS prepared only, not confirmed operational"
    assert assess(ALL_TRUE).stage_label == "DMS operational"
    assert assess(ReadinessFacts(prepared=False, dms_reachable=False)).stage_label == "DMS not started"
    assert assess(ReadinessFacts()).stage_label == "DMS state unknown"


def test_production_reasons_list_only_the_open_production_items_with_name_and_next_step() -> None:
    facts = dataclasses.replace(ALL_TRUE, tls_trusted=None, dns_configured=False, version_confirmed=None)
    reasons = production_reasons(assess(facts))
    assert [(reason.code, reason.status) for reason in reasons] == [("tls", "unknown"), ("dns", "failed")]
    assert all(reason.label and reason.next_step for reason in reasons)
    assert production_reasons(assess(ALL_TRUE)) == ()
    assert production_reasons(None) == ()


def test_a_failed_activation_is_never_production_ready_even_when_every_check_passed() -> None:
    readiness = assess(dataclasses.replace(ALL_TRUE, activation="failed"))
    assert readiness.level is Level.NOT_PRODUCTION_READY
    assert [(reason.code, reason.status) for reason in readiness.reasons] == [("activation", "failed")]


def test_an_activation_awaiting_the_recreate_is_never_production_ready() -> None:
    readiness = assess(dataclasses.replace(ALL_TRUE, activation="starting"))
    assert readiness.level is Level.NOT_PRODUCTION_READY
    [reason] = readiness.reasons
    assert (reason.code, reason.status) == ("activation", "unknown")
    assert "External apply pending" in reason.text


def test_the_dns_reason_names_the_missing_record_and_the_unknown_reason_says_so() -> None:
    failed = assess(dataclasses.replace(ALL_TRUE, dns_configured=False, dns_detail="SPF missing"))
    [reason] = failed.reasons
    assert reason.status == "failed"
    assert reason.text.endswith("missing: SPF missing.")
    unknown = assess(dataclasses.replace(ALL_TRUE, dns_configured=None, dns_detail="DKIM could not be looked up"))
    assert unknown.reasons[0].status == "unknown"
    assert "DKIM could not be looked up" in unknown.reasons[0].text
    assert assess(dataclasses.replace(ALL_TRUE, dns_detail="ignored when passed")).level is Level.READY


LIVE = ReadinessFacts(adapter_selected=True, dms_pending=False, dms_reachable=True, version_confirmed=True)
CONNECTION_CASES = [
    (LIVE, ConnectionState.CONNECTED, "", ""),
    (
        dataclasses.replace(LIVE, dms_pending=True, dms_reachable=None),
        ConnectionState.PENDING,
        "analyzing",
        "DMS has not been read yet.",
    ),
    (
        dataclasses.replace(LIVE, version_confirmed=False, version_lock=LockState.CHECKING.value),
        ConnectionState.VERSION_CHECKING,
        "analyzing",
        "The DMS version has not been checked.",
    ),
    (
        dataclasses.replace(
            LIVE, dms_reachable=False, version_confirmed=False, version_lock=LockState.BEHAVIOR_MISMATCH.value
        ),
        ConnectionState.VERSION_NOT_CONFIRMED,
        "unknown",
        "The DMS version is not confirmed.",
    ),
    (
        dataclasses.replace(LIVE, version_confirmed=False, version_lock=LockState.UNREACHABLE.value),
        ConnectionState.NOT_CONNECTED,
        "unavailable",
        "DMS could not be read; the mail server is down or unreachable.",
    ),
    (
        dataclasses.replace(LIVE, dms_reachable=False),
        ConnectionState.NOT_CONNECTED,
        "unavailable",
        "DMS could not be read; the mail server is down or unreachable.",
    ),
    (
        dataclasses.replace(LIVE, dms_reachable=False, dms_partial=True),
        ConnectionState.PENDING,
        "analyzing",
        PARTIAL_READ_REASON,
    ),
    (
        dataclasses.replace(
            LIVE, adapter_selected=False, adapter_detail="no released adapter", version_confirmed=False
        ),
        ConnectionState.NO_ADAPTER,
        "failed",
        "no released adapter",
    ),
]


@pytest.mark.parametrize(("facts", "state", "badge", "reason"), CONNECTION_CASES)
def test_the_connection_signal_names_state_badge_and_the_readiness_reason(
    facts: ReadinessFacts, state: ConnectionState, badge: str, reason: str
) -> None:
    signal = connection(facts)
    assert (signal.state, signal.badge, signal.reason) == (state, badge, reason)
    assert signal.connected is (state is ConnectionState.CONNECTED)
    assert bool(signal.title) is not signal.connected


def test_the_connection_titles_follow_the_decisions() -> None:
    titles = {case[1]: connection(case[0]).title for case in CONNECTION_CASES}
    assert titles[ConnectionState.NOT_CONNECTED] == "Mail server not connected"
    assert titles[ConnectionState.VERSION_CHECKING] == titles[ConnectionState.VERSION_NOT_CONFIRMED]
    assert titles[ConnectionState.VERSION_NOT_CONFIRMED] == "Mail server version not confirmed"


def test_an_unobserved_connection_fact_is_never_connected() -> None:
    assert connection(ReadinessFacts()).state is ConnectionState.PENDING
    for unobserved in ("adapter_selected", "version_confirmed", "dms_reachable"):
        signal = connection(dataclasses.replace(LIVE, **{unobserved: None}))
        assert not signal.connected, unobserved
        assert signal.state is ConnectionState.PENDING


def test_the_next_step_links_to_the_setup_only_while_it_is_offered() -> None:
    down = dataclasses.replace(LIVE, dms_reachable=False)
    services = connection(down)
    assert (services.target, services.next_step) == (NextStepTarget.SERVICES, "Check the service status page.")
    setup = connection(dataclasses.replace(down, setup_offered=True))
    assert setup.target is NextStepTarget.SETUP
    assert connection(LIVE).target is None


def _dms_reason(facts: ReadinessFacts) -> str:
    return next(item.text for item in assess(facts).reasons if item.code == "dms")


def test_the_failed_dms_reason_names_time_and_message_of_the_abort(executor_world: ExecutorWorld) -> None:
    executor_world.write_failure_state()
    refresh_probe()
    facts = ReadinessFacts(dms_reachable=False, setup_offered=False)
    expected = "DMS aborted at 2026-12-09T15:00:00+00:00: Invalid value for LOGROTATE_INTERVAL!"
    assert expected in _dms_reason(facts)
    assert expected in connection(facts).reason


def test_an_abort_outranks_a_cached_snapshot_that_still_shows_a_reachable_dms(executor_world: ExecutorWorld) -> None:
    executor_world.write_failure_state()
    refresh_probe()
    stale = dataclasses.replace(ALL_TRUE, dms_partial=True)
    expected = "DMS aborted at 2026-12-09T15:00:00+00:00: Invalid value for LOGROTATE_INTERVAL!"
    assert expected in _dms_reason(stale)
    signal = connection(stale)
    assert signal.state is ConnectionState.NOT_CONNECTED
    assert expected in signal.reason


def test_the_dms_reason_stays_plain_without_an_abort_or_while_dms_runs(executor_world: ExecutorWorld) -> None:
    facts = ReadinessFacts(dms_reachable=False, setup_offered=False)
    plain = _dms_reason(facts)
    assert "aborted" not in plain
    executor_world.write_failure_state()
    executor_world.supervisor.state = RUNNING
    refresh_probe()
    assert _dms_reason(facts) == plain


def test_an_unreachable_executor_leaves_the_dms_reason_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(RUN_DIR_ENV, str(tmp_path / "nothing"))
    facts = ReadinessFacts(dms_reachable=False, setup_offered=False)
    assert _dms_reason(facts) == "DMS could not be read; the mail server is down or unreachable."


@pytest.mark.usefixtures("silent_executor")
def test_a_busy_executor_keeps_a_complete_positive_snapshot_connected() -> None:
    result = assess(dataclasses.replace(ALL_TRUE, setup_offered=False))
    assert "dms" not in {item.code for item in result.reasons}
    assert result.level is Level.READY


def test_a_timed_out_probe_with_a_complete_snapshot_stays_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "probe_failure", lambda: (False, None))
    assert connection(LIVE).state is ConnectionState.CONNECTED


def test_a_timed_out_probe_without_a_snapshot_is_pending_with_the_busy_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "probe_failure", lambda: (False, None))
    for facts in (
        dataclasses.replace(LIVE, dms_pending=True, dms_reachable=None),
        dataclasses.replace(LIVE, dms_partial=True),
    ):
        result = connection(facts)
        assert result.state is ConnectionState.PENDING
        assert result.badge == "analyzing"
    assert connection(dataclasses.replace(LIVE, dms_pending=True, dms_reachable=None)).reason == EXECUTOR_BUSY_REASON


def test_a_reported_abort_wins_over_a_complete_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "probe_failure", lambda: (True, "DMS aborted: boom"))
    result = connection(LIVE)
    assert result.state is ConnectionState.NOT_CONNECTED
    assert "DMS aborted: boom" in result.reason
