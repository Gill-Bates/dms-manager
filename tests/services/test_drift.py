#!/usr/bin/env python3
#
# tests/services/test_drift.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""State tests: drift, takeover, Adopt, Keep_Drift, Restore and the separation of the states (44, 41, 48.2)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import timedelta
from typing import Any

import pytest

from app.adapters.contract import OPERATIONS, VersionResult
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17.start_operations import START_VARIABLE_BY_KEY
from app.apply.model import ApplyConfirmation, ApplyError
from app.auth.roles import Role
from app.db.sqlite.repositories import MetricSample, MetricSampleRepository
from app.runtime.startup_phase import STARTUP
from app.schemas.domain import AliasKind
from app.services import drift as drift_module
from app.services.drift import (
    CAUSE_UNMANAGED,
    DEFAULT_POLL_EVERY,
    MAX_UNLOCKED_RETRIES,
    DriftDependencies,
    DriftError,
    DriftOptions,
    DriftService,
)
from app.services.onboarding_activation import MONITOR_ACTOR
from app.services.ports import Actor, AuditWriteError, PermissionDeniedError
from app.services.staging import StagingError
from tests.apply.support import FaultyAdapter, World, WorldOptions, build_world
from tests.services.doubles import ADMIN, AuditThenFail

QUOTA_ANNA = "mailbox.anna@example.org.quota"
ALIAS_SALES = "alias.sales@example.org.targets"
GREYLISTING = "spam.greylisting.enabled"
EXTERNAL_QUOTA = 321
INTERVAL_ROUND = 2  # the round in which the interval has passed
RESTART_ROUND = 3  # the round that reports a restart and ends the loop
RETRY_ROUNDS = 2  # the failed start check and its retry
CONFIGURATION_OPERATIONS = {op.name for op in OPERATIONS if op.classification.value == "configuration"}


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def initialized() -> World:
    prepared = build_world()
    prepared.initialize()
    return prepared


def configuration_calls(adapter: Any) -> list[str]:
    return [name for name in adapter.executed if name in CONFIGURATION_OPERATIONS]


def checked(world: World, trigger: str) -> Any:
    """A check that must have run; None would mean another one was running."""
    report = world.drift.check(trigger)
    assert report is not None
    return report


def drift_of(report: Any) -> dict[str, Any]:
    return {item.key: item for item in report.configuration_drift}


# Not initialized and the initial takeover


def test_an_empty_database_is_not_initialized_and_dms_writes_stay_locked(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: 5})
    before = world.adapter.state.snapshot()

    report = world.drift.check("start")
    package = world.engine.prepare(ADMIN, change_set)

    assert report is not None
    assert not report.initialized
    assert not world.drift.is_initialized()
    assert not world.drift.state_view(ADMIN).initialized
    assert not package.ready
    assert package.preflight is not None
    assert "not_initialized" in package.preflight.codes()
    assert world.adapter.state.snapshot() == before
    assert configuration_calls(world.adapter) == []
    assert world.snapshots() == []


def test_the_initial_takeover_creates_a_bootstrap_snapshot_without_touching_dms(world: World) -> None:
    before = world.adapter.state.snapshot()
    preview = world.drift.preview_baseline(ADMIN)

    assert preview.origin == "bootstrap"
    assert world.snapshots() == []  # showing the state adopts nothing

    result = world.drift.confirm_initialization(ADMIN, preview.digest)

    (snapshot,) = world.snapshots()
    assert (snapshot["origin"], snapshot["revision"], snapshot["base_revision"]) == ("bootstrap", 1, None)
    assert snapshot["change_set_id"] is None
    assert snapshot["actor"] == "admin"
    assert result.revision == 1
    assert world.adapter.state.snapshot() == before
    assert configuration_calls(world.adapter) == []
    audit = world.database.query_all("SELECT * FROM audit_log WHERE action = 'drift.bootstrap'")
    assert [(row["actor"], row["result"]) for row in audit] == [("admin", "success")]
    assert world.drift.is_initialized()


@pytest.mark.usefixtures("legacy_container_recreate")
def test_values_that_cannot_be_observed_stay_marked_unknown_in_the_baseline(world: World) -> None:
    world.initialize()

    (snapshot,) = world.snapshots()
    payload = json.loads(snapshot["payload"])
    assert "dkim.signing.engine" in payload["unknown"]  # not readable: no default is assumed
    assert "dkim.signing.engine" not in payload["values"]
    package = world.engine.prepare(ADMIN, world.stage({"dkim.signing.engine": "rspamd"}))
    assert not package.ready


ONBOARDED = {"anna@example.org", "bob@example.org"}


def bootstrap_audit(world: World) -> list[tuple[str, str | None]]:
    rows = world.database.query_all("SELECT result, target FROM audit_log WHERE action = 'drift.bootstrap'")
    return [(row["result"], row["target"]) for row in rows]


def test_the_starting_point_after_the_onboarding_is_a_bootstrap_snapshot_for_what_the_setup_created(
    world: World,
) -> None:
    before = world.adapter.state.snapshot()

    result = world.drift.initialize_after_onboarding(ADMIN, ONBOARDED)

    assert result is not None
    (snapshot,) = world.snapshots()
    assert (snapshot["origin"], snapshot["revision"], snapshot["base_revision"]) == ("bootstrap", 1, None)
    assert "dkim.signing.engine" in json.loads(snapshot["payload"])["unknown"]  # unobservable stays unknown
    assert bootstrap_audit(world) == [("success", "onboarding")]
    assert world.adapter.state.snapshot() == before
    assert configuration_calls(world.adapter) == []


def test_monitor_recording_keeps_the_authorizer_on_the_snapshot_and_names_both_in_audit(world: World) -> None:
    world.drift.initialize_after_onboarding(ADMIN, ONBOARDED, recorder=MONITOR_ACTOR)

    (snapshot,) = world.snapshots()
    (audit,) = world.database.query_all(
        "SELECT actor, result, source_ip FROM audit_log WHERE action = 'drift.bootstrap'"
    )
    assert snapshot["actor"] == ADMIN.name
    assert (audit["actor"], audit["result"], audit["source_ip"]) == (
        MONITOR_ACTOR,
        f"success; authorized by {ADMIN.name}",
        None,
    )


def test_monitor_audit_recorder_does_not_replace_the_authorizer_for_permission_checks(world: World) -> None:
    actor = Actor("unrecognized-user")
    with pytest.raises(PermissionDeniedError):
        world.drift.initialize_after_onboarding(actor, ONBOARDED, recorder=MONITOR_ACTOR)

    (audit,) = world.database.query_all("SELECT actor, result FROM audit_log WHERE action = 'drift.bootstrap'")
    assert (audit["actor"], audit["result"]) == (
        MONITOR_ACTOR,
        f"denied; authorized by {actor.name}",
    )
    assert world.snapshots() == []


def test_the_starting_point_after_the_onboarding_is_not_created_twice(initialized: World) -> None:
    calls = len(initialized.adapter.executed)
    audited = bootstrap_audit(initialized)

    assert initialized.drift.initialize_after_onboarding(ADMIN, ONBOARDED) is None

    assert len(initialized.snapshots()) == 1
    assert len(initialized.adapter.executed) == calls  # nothing was read
    assert bootstrap_audit(initialized) == audited


def add_mailbox(world: World) -> None:
    world.adapter.state.mailboxes["eve@example.org"] = {"password_hash": "$6$x$y", "quota_bytes": None}


def add_alias(world: World) -> None:
    world.adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] = ["anna@example.org"]


def running_apply(world: World) -> None:
    world.database.execute(
        "INSERT INTO change_sets (creator, created_at, updated_at, base_revision, status) "
        "VALUES ('admin', 'x', 'x', NULL, 'applying')"
    )
    world.database.execute(
        "INSERT INTO apply_runs (instance, change_set_id, kind, plan_id, confirmer, state, started_at) "
        "VALUES ('default', 1, 'apply', 'p', 'admin', 'running', 'x')"
    )


@pytest.mark.parametrize(
    ("code", "arrange"),
    [
        ("foreign_configuration", add_mailbox),
        ("foreign_configuration", add_alias),
        ("apply_running", running_apply),
    ],
)
def test_an_ineligible_state_adopts_nothing_and_leaves_no_audit_entry(world: World, code: str, arrange: Any) -> None:
    arrange(world)

    with pytest.raises(DriftError) as caught:
        world.drift.initialize_after_onboarding(ADMIN, ONBOARDED)

    assert caught.value.code == code
    assert world.snapshots() == []
    assert bootstrap_audit(world) == []
    assert world.database.query_all("SELECT id FROM audit_log WHERE action LIKE 'drift.bootstrap%'") == []


def test_an_incomplete_reading_or_an_external_volume_change_blocks_the_starting_point() -> None:
    faulty = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(faulty)
    faulty.fail.add("list-mailboxes")
    with pytest.raises(DriftError) as incomplete:
        prepared.drift.initialize_after_onboarding(ADMIN, ONBOARDED)
    assert incomplete.value.code == "actual_incomplete"
    assert prepared.snapshots() == []

    world = build_world()
    drift, _ = volume_drift(world, ["a.cf"])
    with pytest.raises(DriftError) as changed:
        drift.initialize_after_onboarding(ADMIN, ONBOARDED)
    assert changed.value.code == "volume_changed"
    assert world.snapshots() == []
    assert bootstrap_audit(world) == []


def test_the_starting_point_after_the_onboarding_needs_the_reconciliation_permission() -> None:
    restricted = build_world(options=WorldOptions(users={"operator": Role.OPERATOR}))

    with pytest.raises(PermissionDeniedError):
        restricted.drift.initialize_after_onboarding(Actor("operator"), ONBOARDED)

    assert restricted.snapshots() == []


def test_a_takeover_needs_the_confirmation_of_the_state_that_was_shown(world: World) -> None:
    preview = world.drift.preview_baseline(ADMIN)
    world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA

    with pytest.raises(DriftError) as caught:
        world.drift.confirm_initialization(ADMIN, preview.digest)

    assert caught.value.code == "state_changed"
    assert world.snapshots() == []


def test_a_second_initial_takeover_is_refused(initialized: World) -> None:
    preview = initialized.drift.preview_baseline(ADMIN)

    with pytest.raises(DriftError) as caught:
        initialized.drift.confirm_initialization(ADMIN, preview.digest)

    assert caught.value.code == "already_initialized"
    assert len(initialized.snapshots()) == 1


def test_a_takeover_needs_the_reconciliation_permission() -> None:
    restricted = build_world(options=WorldOptions(users={"operator": Role.OPERATOR}))

    with pytest.raises(PermissionDeniedError):
        restricted.drift.preview_baseline(Actor("operator"))
    with pytest.raises(PermissionDeniedError):
        restricted.drift.confirm_initialization(Actor("operator"), "x")

    assert restricted.snapshots() == []


# External changes create drift


def test_an_external_change_creates_configuration_drift_with_desired_actual_time_and_cause(initialized: World) -> None:
    assert checked(initialized, "start").has_drift is False
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    initialized.adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] = ["anna@example.org"]
    del initialized.adapter.state.mailboxes["bob@example.org"]
    before = initialized.adapter.state.snapshot()

    report = initialized.drift.check("interval")

    assert report is not None
    items = drift_of(report)
    quota = items[QUOTA_ANNA]
    assert (quota.desired, quota.actual) == (0, EXTERNAL_QUOTA)
    assert quota.last_successful_check == report.checked_at
    assert items["mailbox.bob@example.org.exists"].actual is False
    assert items[ALIAS_SALES].desired is None
    assert items[ALIAS_SALES].actual == ["anna@example.org"]
    assert items[ALIAS_SALES].cause == CAUSE_UNMANAGED
    assert report.operational_drift == []
    assert initialized.adapter.state.snapshot() == before  # reported, not changed
    assert len(initialized.snapshots()) == 1


def test_a_start_value_is_compared_through_the_written_channel_and_a_missing_file_is_a_known_absence() -> None:
    prepared = build_world()
    variable = START_VARIABLE_BY_KEY[GREYLISTING]
    prepared.adapter.state.start_values[variable.name] = variable.render(True)
    prepared.initialize()
    assert checked(prepared, "start").has_drift is False

    del prepared.adapter.state.start_values[variable.name]
    report = checked(prepared, "view")

    assert (drift_of(report)[GREYLISTING].desired, drift_of(report)[GREYLISTING].actual) == (True, None)
    assert GREYLISTING not in report.unknown


def test_a_start_value_that_was_never_set_is_neither_drift_nor_unknown_nor_part_of_the_baseline(
    initialized: World,
) -> None:
    report = checked(initialized, "start")

    assert GREYLISTING not in drift_of(report)
    assert GREYLISTING not in report.unknown
    assert GREYLISTING not in json.loads(initialized.snapshots()[0]["payload"])["values"]


def test_a_mailbox_created_outside_the_management_is_an_addition(initialized: World) -> None:
    initialized.adapter.state.mailboxes["eve@example.org"] = {"password_hash": "$6$x$y", "quota_bytes": None}

    report = initialized.drift.check("view")

    assert report is not None
    assert drift_of(report)["mailbox.eve@example.org.exists"].cause == CAUSE_UNMANAGED


def test_an_unknown_state_stays_unknown_and_is_not_reported_as_drift(initialized: World) -> None:
    report = initialized.drift.check("start")

    assert report is not None
    assert "dkim.signing.engine" in report.unknown
    assert "dkim.signing.engine" not in drift_of(report)
    assert report.configuration_drift == []


def test_manager_only_keys_leave_the_drift_read(initialized: World) -> None:
    tracked = initialized.drift._tracked(None)  # noqa: SLF001
    assert not {"metrics.retention.raw_days", "metrics.retention.aggregate_days"} & set(tracked)
    report = initialized.drift.check("start")
    assert report is not None
    assert not [key for key in report.unknown if key.startswith("metrics.retention.")]


def test_a_failing_read_makes_the_check_incomplete_and_invents_no_default() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()

    adapter.fail.add("list-mailboxes")
    report = prepared.drift.check("start")

    assert report is not None
    assert report.complete is False
    assert report.configuration_drift == []


def test_operational_drift_is_separate_and_independent_of_the_variable(initialized: World) -> None:
    initialized.adapter.state.operational["rspamd"] = "inactive"  # the variable still says "1"
    initialized.adapter.state.operational["imap"] = "active"

    report = initialized.drift.check("restart_or_version_change")

    assert report is not None
    assert [item.key for item in report.operational_drift] == ["services.rspamd.enabled"]
    assert report.operational_drift[0].kind == "operational"
    assert report.configuration_drift == []


def test_an_inactive_service_in_the_startup_phase_is_unknown_and_stores_no_finding(initialized: World) -> None:
    initialized.adapter.state.operational["rspamd"] = "inactive"
    STARTUP.begin()
    try:
        during = initialized.drift.check("start")
    finally:
        STARTUP.end()
    after = initialized.drift.check("start")

    assert during is not None
    assert during.operational_drift == []
    assert "services.rspamd.enabled" in during.unknown
    assert after is not None
    assert [item.key for item in after.operational_drift] == ["services.rspamd.enabled"]


def test_a_service_without_a_state_observation_is_unknown_not_drift(initialized: World) -> None:
    report = initialized.drift.check("start")

    assert report is not None
    assert report.operational_drift == []
    assert "services.rspamd.enabled" in report.unknown


# Reconciliation


def test_adopt_acts_only_after_the_confirmation_and_never_writes_to_dms(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    preview = initialized.drift.preview_baseline(ADMIN)
    assert preview.origin == "adopt"
    assert len(initialized.snapshots()) == 1  # the preview adopted nothing
    assert checked(initialized, "view").has_drift
    before = initialized.adapter.state.snapshot()

    result = initialized.drift.adopt_actual_state(ADMIN, preview.digest)

    snapshots = initialized.snapshots()
    assert [row["origin"] for row in snapshots] == ["bootstrap", "adopt"]
    assert (snapshots[-1]["revision"], snapshots[-1]["base_revision"]) == (2, 1)
    assert snapshots[-1]["change_set_id"] is None
    assert result.revision == snapshots[-1]["revision"]
    assert initialized.adapter.state.snapshot() == before
    assert configuration_calls(initialized.adapter) == []
    assert checked(initialized, "view").has_drift is False
    assert snapshots[0] == initialized.snapshots()[0]  # the earlier snapshot is unchanged


def test_adopt_with_a_stale_confirmation_is_refused(initialized: World) -> None:
    preview = initialized.drift.preview_baseline(ADMIN)
    initialized.adapter.state.mailboxes["bob@example.org"]["quota_bytes"] = EXTERNAL_QUOTA

    with pytest.raises(DriftError) as caught:
        initialized.drift.adopt_actual_state(ADMIN, preview.digest)

    assert caught.value.code == "state_changed"
    assert len(initialized.snapshots()) == 1


def test_adopt_is_refused_while_an_apply_is_running(initialized: World) -> None:
    initialized.database.execute(
        "INSERT INTO change_sets (creator, created_at, updated_at, base_revision, status) "
        "VALUES ('admin', 'x', 'x', 1, 'applying')"
    )
    initialized.database.execute(
        "INSERT INTO apply_runs (instance, change_set_id, kind, plan_id, confirmer, state, started_at) "
        "VALUES ('default', 1, 'apply', 'p', 'admin', 'running', 'x')"
    )
    preview = initialized.drift.preview_baseline(ADMIN)

    with pytest.raises(DriftError) as caught:
        initialized.drift.adopt_actual_state(ADMIN, preview.digest)

    assert caught.value.code == "apply_running"


def _start_running_apply(world: World) -> None:
    world.database.execute(
        "INSERT INTO change_sets (creator, created_at, updated_at, base_revision, status) "
        "VALUES ('admin', 'x', 'x', 1, 'applying')"
    )
    world.database.execute(
        "INSERT INTO apply_runs (instance, change_set_id, kind, plan_id, confirmer, state, started_at) "
        "VALUES ('default', 1, 'apply', 'p', 'admin', 'running', 'x')"
    )


def _assert_keep_refused_without_decision(world: World, code: str) -> None:
    assert world.database.query_all("SELECT * FROM drift_decisions") == []
    results = world.database.query_all("SELECT result FROM audit_log WHERE action = 'drift.keep'")
    assert [row["result"] for row in results] == [f"rejected: {code}"]


def test_keep_drift_is_refused_while_an_apply_is_running_before_dms_is_read(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    _start_running_apply(initialized)

    with pytest.raises(DriftError) as caught:
        initialized.drift.keep_drift(ADMIN, QUOTA_ANNA, "hosting team")

    assert caught.value.code == "apply_running"
    _assert_keep_refused_without_decision(initialized, "apply_running")


def test_keep_drift_is_refused_when_an_apply_starts_during_the_dms_read() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    adapter.gate = "list-mailboxes"
    outcome: dict[str, str] = {}

    def keep() -> None:
        try:
            prepared.drift.keep_drift(ADMIN, QUOTA_ANNA, "hosting team")
        except DriftError as error:
            outcome["code"] = error.code

    thread = threading.Thread(target=keep, daemon=True)
    thread.start()
    assert adapter.entered.wait(10)
    _start_running_apply(prepared)
    adapter.release.set()
    thread.join(10)

    assert not thread.is_alive()
    assert outcome == {"code": "apply_running"}
    _assert_keep_refused_without_decision(prepared, "apply_running")


def test_keep_drift_stores_reason_and_actor_and_keeps_showing_the_deviation(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA

    with pytest.raises(DriftError) as caught:
        initialized.drift.keep_drift(ADMIN, QUOTA_ANNA, "  ")
    assert caught.value.code == "reason_required"
    with pytest.raises(DriftError) as no_drift:
        initialized.drift.keep_drift(ADMIN, "mailbox.bob@example.org.quota", "no deviation here")
    assert no_drift.value.code == "no_drift"

    initialized.drift.keep_drift(ADMIN, QUOTA_ANNA, "managed by the hosting team")
    report = initialized.drift.check("view")

    assert report is not None
    item = drift_of(report)[QUOTA_ANNA]
    assert item.known_deviation is not None
    assert (item.known_deviation.reason, item.known_deviation.actor) == ("managed by the hosting team", "admin")
    assert len(initialized.snapshots()) == 1
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA + 1
    assert drift_of(initialized.drift.check("view"))[QUOTA_ANNA].known_deviation is None  # a new deviation


def test_restore_desired_state_stages_a_change_set_and_the_regular_apply_executes_it(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    initialized.adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] = ["anna@example.org"]
    before = initialized.adapter.state.snapshot()

    result = initialized.drift.restore_desired_state(ADMIN)

    assert sorted(result.staged) == [ALIAS_SALES, QUOTA_ANNA]
    assert initialized.adapter.state.snapshot() == before  # staging changes nothing
    assert configuration_calls(initialized.adapter) == []
    assert initialized.status(result.change_set_id) == "staged"
    _, confirmation = initialized.review(result.change_set_id)
    outcome = initialized.engine.apply(ADMIN, result.change_set_id, confirmation)

    assert outcome.status == "succeeded"
    assert configuration_calls(initialized.adapter) == ["delete-alias", "set-quota-target"]
    assert initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] is None
    assert (AliasKind.ADDRESS.value, "sales@example.org") not in initialized.adapter.state.aliases
    assert [row["origin"] for row in initialized.snapshots()] == ["bootstrap", "apply"]
    assert checked(initialized, "after_apply").has_drift is False


def test_restore_does_not_leave_a_staged_change_when_its_audit_fails(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    drift = DriftService(
        DriftDependencies(
            initialized.database,
            initialized.dependencies.registry,
            initialized.adapter,
            initialized.staging,
            initialized.dependencies.permissions,
            AuditThenFail(initialized.database),
        ),
        DriftOptions(clock=initialized.clock),
    )

    with pytest.raises(AuditWriteError, match="failure after the audit entry"):
        drift.restore_desired_state(ADMIN)

    assert initialized.database.query_all("SELECT id FROM change_sets") == []
    assert initialized.database.query_all("SELECT id FROM audit_log WHERE action LIKE 'drift.restore%'") == []
    assert initialized.database.query_all("SELECT id FROM drift_checks WHERE trigger = 'reconciliation'") == []
    assert initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == EXTERNAL_QUOTA


def test_restore_without_a_drift_is_refused_and_stages_nothing(initialized: World) -> None:
    with pytest.raises(DriftError) as caught:
        initialized.drift.restore_desired_state(ADMIN)
    assert caught.value.code == "nothing_to_restore"
    assert initialized.database.query_all("SELECT id FROM change_sets") == []


def test_restore_that_stages_nothing_leaves_no_change_set(initialized: World, monkeypatch: pytest.MonkeyPatch) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA

    def refuse(*_: Any) -> None:
        raise StagingError("rejected", "refused by the test")

    monkeypatch.setattr(initialized.staging, "stage_change", refuse)
    with pytest.raises(DriftError) as caught:
        initialized.drift.restore_desired_state(ADMIN)

    assert caught.value.code == "nothing_staged"
    assert initialized.database.query_all("SELECT id FROM change_sets") == []


def test_restore_needs_an_initialized_desired_state(world: World) -> None:
    with pytest.raises(DriftError) as caught:
        world.drift.restore_desired_state(ADMIN)

    assert caught.value.code == "not_initialized"


# The states stay apart


def test_desired_actual_and_candidate_state_are_output_separately(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    change_set = initialized.stage({"mailbox.bob@example.org.quota": 9})

    view = initialized.drift.state_view(ADMIN)

    assert view.desired.revision == 1
    assert view.desired.origin == "bootstrap"
    assert view.desired.values[QUOTA_ANNA] == 0
    assert view.actual.values[QUOTA_ANNA] == EXTERNAL_QUOTA
    assert view.actual.read_at
    assert view.actual.simulated
    assert [(c.change_set_id, c.changes) for c in view.candidates] == [
        (change_set, {"mailbox.bob@example.org.quota": 9})
    ]
    # The candidate did not leak into the desired state.
    assert view.desired.values["mailbox.bob@example.org.quota"] == 0


def test_time_series_do_not_flow_into_desired_actual_or_drift(initialized: World) -> None:
    before_view = initialized.drift.state_view(ADMIN)
    before_report = initialized.drift.check("start")
    samples = MetricSampleRepository(initialized.database)
    samples.upsert(MetricSample("scanned", initialized.clock(), "simulated", raw_counter=10, value=10))
    samples.upsert(MetricSample("spam", initialized.clock(), "simulated", raw_counter=3, value=3))

    after_view = initialized.drift.state_view(ADMIN)
    after_report = initialized.drift.check("start")

    assert after_view.desired == before_view.desired
    assert after_view.actual.values == before_view.actual.values
    assert after_report is not None
    assert before_report is not None
    assert after_report.configuration_drift == before_report.configuration_drift
    assert not any("scanned" in key or key == "spam" for key in after_view.actual.values)


# Triggers, background detection, one check at a time


def test_the_background_check_only_reports_and_respects_the_interval(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    before = initialized.adapter.state.snapshot()

    first = initialized.drift.background_tick()
    assert first is not None
    assert first.has_drift
    assert initialized.drift.background_tick() is None  # the interval has not passed
    initialized.clock.advance(timedelta(minutes=16))
    assert initialized.drift.background_tick() is not None

    assert initialized.adapter.state.snapshot() == before
    assert configuration_calls(initialized.adapter) == []
    assert len(initialized.snapshots()) == 1


def test_a_view_triggers_a_check_only_when_the_last_result_is_older_than_the_minimum_age(initialized: World) -> None:
    assert initialized.drift.check_for_view() is not None
    assert initialized.drift.check_for_view() is None
    initialized.clock.advance(timedelta(minutes=2))
    assert initialized.drift.check_for_view() is not None


def test_a_check_runs_before_and_after_every_apply_and_on_the_other_triggers(initialized: World) -> None:
    initialized.apply({QUOTA_ANNA: 12})
    initialized.drift.check("start")
    initialized.drift.check("restart_or_version_change")

    assert recorded_triggers(initialized) == [
        "before_apply",
        "after_apply",
        "start",
        "restart_or_version_change",
    ]


def test_an_unknown_trigger_is_refused(initialized: World) -> None:
    with pytest.raises(DriftError):
        initialized.drift.check("whenever")


def test_at_most_one_check_runs_at_a_time() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.gate = "list-mailboxes"
    results: dict[str, Any] = {}
    thread = threading.Thread(target=lambda: results.update(first=prepared.drift.check("interval")))

    thread.start()
    assert adapter.entered.wait(10)
    second = prepared.drift.check("view")
    adapter.release.set()
    thread.join(10)

    assert second is None
    assert results["first"] is not None


def test_keep_drift_waits_for_a_running_check_without_holding_the_database() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    adapter.gate = "list-mailboxes"
    check = threading.Thread(target=lambda: prepared.drift.check("interval"), daemon=True)
    keep = threading.Thread(target=lambda: prepared.drift.keep_drift(ADMIN, QUOTA_ANNA, "hosting team"), daemon=True)
    probe = threading.Thread(target=lambda: prepared.database.query_one("SELECT 1"), daemon=True)

    check.start()
    assert adapter.entered.wait(10)
    keep.start()
    time.sleep(0.2)  # keep_drift needs a moment to reach its wait for the running check
    probe.start()
    probe.join(2)
    database_free = not probe.is_alive()
    adapter.release.set()
    check.join(10)
    keep.join(10)

    assert database_free, "keep_drift holds the database lock while it waits for the running check"
    assert not check.is_alive()
    assert not keep.is_alive()


def test_a_blocked_dms_read_of_keep_drift_does_not_hold_the_write_transaction() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    adapter.gate = "list-mailboxes"
    keep = threading.Thread(target=lambda: prepared.drift.keep_drift(ADMIN, QUOTA_ANNA, "hosting team"), daemon=True)

    def write() -> None:
        with prepared.database.transaction():
            pass

    probe = threading.Thread(target=write, daemon=True)
    keep.start()
    assert adapter.entered.wait(10)
    probe.start()
    probe.join(2)
    write_completed = not probe.is_alive()
    adapter.release.set()
    keep.join(10)

    assert write_completed, "a blocked DMS read keeps the write transaction open"
    assert not keep.is_alive()


def test_an_apply_that_ran_during_the_dms_read_makes_adopt_refuse_with_state_changed() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    digest = prepared.drift.preview_baseline(ADMIN).digest
    adapter.gate = "list-mailboxes"
    outcome: dict[str, str] = {}

    def adopt() -> None:
        try:
            prepared.drift.adopt_actual_state(ADMIN, digest)
        except DriftError as error:
            outcome["code"] = error.code

    thread = threading.Thread(target=adopt, daemon=True)
    thread.start()
    assert adapter.entered.wait(10)
    change_set_id = prepared.database.execute(
        "INSERT INTO change_sets (creator, created_at, updated_at, base_revision, status) "
        "VALUES ('admin', 'x', 'x', NULL, 'failed')"
    ).lastrowid
    prepared.database.execute(
        "INSERT INTO apply_runs (instance, change_set_id, kind, plan_id, confirmer, state, started_at, finished_at) "
        "VALUES ('default', ?, 'apply', 'p', 'admin', 'finished', 'x', 'x')",
        (change_set_id,),
    )
    adapter.release.set()
    thread.join(10)

    assert outcome == {"code": "state_changed"}


def test_an_apply_through_the_engine_refuses_when_nothing_is_initialized_even_with_a_forged_confirmation(
    world: World,
) -> None:
    change_set = world.stage({QUOTA_ANNA: 5})

    with pytest.raises(ApplyError):
        world.engine.apply(ADMIN, change_set, ApplyConfirmation(content_digest="x", base_revision=None, plan_id="y"))
    assert configuration_calls(world.adapter) == []


def recorded_triggers(world: World) -> list[str]:
    return [row["trigger"] for row in world.database.query_all("SELECT trigger FROM drift_checks ORDER BY id")]


def scheduled(world: World) -> DriftService:
    """A service on the world's database whose loop does not wait between rounds."""
    deps = world.dependencies
    return DriftService(
        DriftDependencies(deps.database, deps.registry, deps.adapter, deps.staging, deps.permissions, deps.audit),
        DriftOptions(clock=world.clock, poll_every=timedelta(0)),
    )


def test_the_check_runs_at_start_even_when_the_application_stops_at_once(initialized: World) -> None:
    service = scheduled(initialized)
    stop = asyncio.Event()
    stop.set()
    asyncio.run(asyncio.wait_for(service.run(stop, lambda: False), timeout=10))
    assert recorded_triggers(initialized) == ["start"]
    assert configuration_calls(initialized.adapter) == []


def test_the_loop_checks_on_the_interval_and_after_a_detected_restart_without_changing_dms(initialized: World) -> None:
    service = scheduled(initialized)
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    before = initialized.adapter.state.snapshot()
    rounds: list[int] = []

    async def scenario() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def restart_detected() -> bool:
            rounds.append(len(rounds) + 1)
            if rounds[-1] == INTERVAL_ROUND:
                initialized.clock.advance(timedelta(minutes=16))
            if rounds[-1] == RESTART_ROUND:
                loop.call_soon_threadsafe(stop.set)
                return True
            return False

        await asyncio.wait_for(service.run(stop, restart_detected), timeout=10)

    asyncio.run(scenario())
    assert recorded_triggers(initialized) == ["start", "interval", "restart_or_version_change"]
    assert initialized.adapter.state.snapshot() == before
    assert configuration_calls(initialized.adapter) == []
    assert len(initialized.snapshots()) == 1


def test_the_first_round_is_pending_until_one_round_has_finished(initialized: World) -> None:
    service = scheduled(initialized)
    assert service.first_round_pending

    async def scenario() -> None:
        stop = asyncio.Event()
        stop.set()
        await asyncio.wait_for(service.run(stop, lambda: False), timeout=10)

    asyncio.run(scenario())
    assert not service.first_round_pending


def test_a_failing_round_is_logged_and_the_loop_continues(initialized: World, caplog: pytest.LogCaptureFixture) -> None:
    service = scheduled(initialized)
    calls: list[int] = []

    async def scenario() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def restart_detected() -> bool:
            calls.append(1)
            if len(calls) == 1:
                message = "probe failed"
                raise RuntimeError(message)
            loop.call_soon_threadsafe(stop.set)
            return True

        await asyncio.wait_for(service.run(stop, restart_detected), timeout=10)

    with caplog.at_level("ERROR", logger="app.services.drift"):
        asyncio.run(scenario())
    assert "drift check round failed" in caplog.text
    assert recorded_triggers(initialized) == ["start", "restart_or_version_change"]


def test_an_incomplete_check_is_retried_with_a_short_backoff_until_it_is_complete() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.fail.add("list-mailboxes")
    adapter.version = VersionResult(version=None, confirmed=False)
    waits = []
    for _ in range(8):
        assert prepared.drift.check("start") is not None
        waits.append(prepared.drift.next_wait())
    assert waits == [3.0, 5.0, 10.0, 30.0, 30.0, 30.0, 30.0, 30.0]
    adapter.fail.clear()
    adapter.version = None
    assert prepared.drift.check("start") is not None
    assert prepared.drift.next_wait() == DEFAULT_POLL_EVERY.total_seconds()


def test_retries_with_a_clear_version_lock_are_bounded() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.fail.add("list-mailboxes")
    adapter.version = VersionResult(version="17.0.0", confirmed=True)
    for _ in range(MAX_UNLOCKED_RETRIES + 1):
        prepared.drift.check("start")
    assert prepared.drift.next_wait() == DEFAULT_POLL_EVERY.total_seconds()


def test_the_loop_checks_again_without_waiting_for_the_interval_once_a_failed_start_check_can_recover() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.fail.add("list-mailboxes")
    counted: list[int] = []

    async def scenario() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def changed() -> None:
            counted.append(1)
            adapter.fail.clear()
            if len(counted) == RETRY_ROUNDS:
                loop.call_soon_threadsafe(stop.set)

        deps = prepared.dependencies
        service = DriftService(
            DriftDependencies(deps.database, deps.registry, deps.adapter, deps.staging, deps.permissions, deps.audit),
            DriftOptions(clock=prepared.clock, poll_every=timedelta(0), changed=changed),
        )
        await asyncio.wait_for(service.run(stop, lambda: False), timeout=10)

    asyncio.run(scenario())
    assert recorded_triggers(prepared)[:RETRY_ROUNDS] == ["start", "restart_or_version_change"]


class ExternalVolumeAdapter:
    """The world's adapter plus a managed volume that reports externally changed files."""

    def __init__(self, inner: Any, names: list[str]) -> None:
        self._inner = inner
        self.changed = list(names)
        self.accepted: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def external_changes(self) -> list[Any]:
        return [_VolumeChange(name) for name in self.changed]

    def accept_external_changes(self, names: list[str]) -> list[str]:
        self.accepted.extend(names)
        self.changed = [name for name in self.changed if name not in names]
        return list(names)


class _VolumeChange:
    def __init__(self, name: str) -> None:
        self.name = name
        self.recorded = "manager"
        self.found = "external"


class UnreadableVolumeAdapter(ExternalVolumeAdapter):
    def external_changes(self) -> list[Any]:
        message = "volume unreadable"
        raise OSError(message)


def volume_drift(
    world: World, names: list[str], audit: Any = None, adapter_type: type[ExternalVolumeAdapter] = ExternalVolumeAdapter
) -> tuple[DriftService, ExternalVolumeAdapter]:
    adapter = adapter_type(world.adapter, names)
    drift = DriftService(
        DriftDependencies(
            world.database,
            world.dependencies.registry,
            adapter,
            world.staging,
            world.dependencies.permissions,
            audit or world.dependencies.audit,
        ),
        DriftOptions(clock=world.clock),
    )
    return drift, adapter


def test_keep_drift_accepts_exactly_the_kept_volume_file_after_the_commit(initialized: World) -> None:
    drift, adapter = volume_drift(initialized, ["a.cf", "b.cf", "c.cf"])

    drift.keep_drift(ADMIN, "managed-volume:b.cf", "edited by the hosting team")

    assert adapter.accepted == ["b.cf"]
    assert adapter.changed == ["a.cf", "c.cf"]


@pytest.mark.parametrize("decision", ["keep", "adopt"])
def test_a_failing_audit_write_accepts_no_volume_change(initialized: World, decision: str) -> None:
    drift, adapter = volume_drift(initialized, ["a.cf", "b.cf"], AuditThenFail(initialized.database))

    with pytest.raises(AuditWriteError):
        if decision == "keep":
            drift.keep_drift(ADMIN, "managed-volume:a.cf", "edited by the hosting team")
        else:
            drift.adopt_actual_state(ADMIN, drift.preview_baseline(ADMIN).digest)

    assert adapter.accepted == []
    assert adapter.changed == ["a.cf", "b.cf"]


def test_restore_accepts_no_volume_file_it_did_not_stage(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    drift, adapter = volume_drift(initialized, ["a.cf", "b.cf"])

    result = drift.restore_desired_state(ADMIN, [QUOTA_ANNA, "managed-volume:a.cf"])

    assert result.staged == [QUOTA_ANNA]
    assert "managed-volume:a.cf" in result.skipped
    assert adapter.accepted == []
    assert adapter.changed == ["a.cf", "b.cf"]


def test_adopt_refuses_a_volume_file_changed_after_the_preview(initialized: World) -> None:
    drift, adapter = volume_drift(initialized, ["a.cf"])
    preview = drift.preview_baseline(ADMIN)
    adapter.changed.append("b.cf")

    with pytest.raises(DriftError) as refused:
        drift.adopt_actual_state(ADMIN, preview.digest)

    assert refused.value.code == "state_changed"
    assert adapter.accepted == []


def test_an_unreadable_volume_refuses_the_preview_instead_of_reading_no_change(initialized: World) -> None:
    drift, _ = volume_drift(initialized, ["a.cf"], adapter_type=UnreadableVolumeAdapter)

    with pytest.raises(DriftError) as refused:
        drift.preview_baseline(ADMIN)

    assert refused.value.code == "volume_unreadable"


def test_an_unreadable_volume_takes_nothing_over_and_audits_the_refusal(initialized: World) -> None:
    drift, adapter = volume_drift(initialized, ["a.cf"], adapter_type=UnreadableVolumeAdapter)
    revisions = initialized.database.query_all("SELECT * FROM desired_state_snapshots")

    with pytest.raises(DriftError) as refused:
        drift.adopt_actual_state(ADMIN, "any-digest")

    assert refused.value.code == "volume_unreadable"
    assert adapter.accepted == []
    assert initialized.database.query_all("SELECT * FROM desired_state_snapshots") == revisions
    refusal = initialized.database.query_all("SELECT result FROM audit_log WHERE action = 'drift.adopt'")
    assert [row["result"] for row in refusal] == ["rejected: volume_unreadable"]


def test_restore_stages_into_the_given_change_set_of_the_same_administrator(initialized: World) -> None:
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    cart = initialized.staging.create_change_set(ADMIN)
    initialized.staging.stage_change(ADMIN, cart.id, GREYLISTING, True)

    result = initialized.drift.restore_desired_state(ADMIN, change_set_id=cart.id)

    assert result.change_set_id == cart.id
    assert len(initialized.database.query_all("SELECT id FROM change_sets")) == 1
    keys = {row["logical_key"] for row in initialized.database.query_all("SELECT logical_key FROM change_items")}
    assert keys == {GREYLISTING, QUOTA_ANNA}


def test_restore_refuses_a_foreign_or_closed_change_set_and_stages_nothing() -> None:
    initialized = build_world(options=WorldOptions(users={"other": Role.ADMINISTRATOR}))
    initialized.initialize()
    initialized.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    foreign = initialized.staging.create_change_set(Actor("other"))
    with pytest.raises(StagingError) as caught:
        initialized.drift.restore_desired_state(ADMIN, change_set_id=foreign.id)
    assert caught.value.code == "not_owner"
    own = initialized.staging.create_change_set(ADMIN)
    initialized.database.execute("UPDATE change_sets SET status = 'succeeded' WHERE id = ?", (own.id,))
    with pytest.raises(StagingError) as closed:
        initialized.drift.restore_desired_state(ADMIN, change_set_id=own.id)
    assert closed.value.code == "status_conflict"
    assert initialized.database.query_all("SELECT id FROM change_items") == []


def test_an_incomplete_reading_logs_debug_first_then_one_warning_and_a_recovery_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    drift_module.flaky_log.clear()
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    prepared.initialize()
    adapter.fail.add("list-mailboxes")
    adapter.version = VersionResult(version=None, confirmed=False)
    with caplog.at_level("DEBUG", logger="app.services.drift"):
        prepared.drift.check("start")
        assert not [r for r in caplog.records if r.levelname == "WARNING"]
        for _ in range(2):
            prepared.drift.check("start")
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        adapter.fail.clear()
        adapter.version = None
        prepared.drift.check("start")
    assert len(warnings) == 1
    assert "drift read incomplete" in warnings[0]
    assert "repeated=3" in warnings[0]
    assert "drift check start trigger=start" in caplog.text
    assert any(r.levelname == "INFO" and "recovered after 3 failures" in r.getMessage() for r in caplog.records)
    assert "password" not in caplog.text.lower()
