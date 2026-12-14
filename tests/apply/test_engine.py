#!/usr/bin/env python3
#
# tests/apply/test_engine.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Apply_Engine: Property 5 (immutable Desired_State_Snapshots) and the apply, recovery and protocol tests."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.adapters.base import Availability, OperationResult
from app.adapters.capability_matrix import FunctionSupport
from app.adapters.contract import OPERATIONS, OperationStatus, VersionResult
from app.adapters.simulated import SimulatedDmsAdapter, SimulationOptions
from app.apply.engine import ApplyEngine, ApplyOptions
from app.apply.model import (
    CODE_UNMANAGED,
    STEP_DONE,
    STEP_FAILED,
    ApplyBusyError,
    ApplyConfirmation,
    ApplyError,
    ConfirmationVoidError,
    Verification,
)
from app.auth.roles import Role
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ExecutionJournalRepository, SettingsRepository
from app.db.sqlite.schema import initialize_schema
from app.schemas.capabilities import Capability
from app.schemas.domain import AliasKind, ObservationState, SettingValue
from app.services.ports import Actor, PermissionChecker, PermissionDeniedError
from app.services.staging import PERMISSION_APPLY, StagingError
from app.settings.registry import KEY_METRICS_AGGREGATE_DAYS, KEY_METRICS_RAW_DAYS
from tests.apply.support import (
    PHRASE,
    FaultyAdapter,
    FlakyAudit,
    SimulatedCrashError,
    World,
    WorldOptions,
    build_world,
    confirmation_of,
)
from tests.services.doubles import ADMIN, seed_alias

EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
QUOTA_ANNA = "mailbox.anna@example.org.quota"
QUOTA_BOB = "mailbox.bob@example.org.quota"
ALIAS_SALES = "alias.sales@example.org.targets"
ALIAS_INFO = "alias.info@example.org.targets"
NEW_QUOTA = 4096
RAW_DAYS = 60
AGGREGATE_DAYS = 400
EXTERNAL_QUOTA = 77
OPERATOR = Actor("operator", "10.0.0.2")
STORED_ROWS = (
    "SELECT * FROM execution_journals",
    "SELECT * FROM audit_log",
    "SELECT * FROM apply_runs",
    "SELECT * FROM config_snapshots",
    "SELECT * FROM desired_state_snapshots",
)
ALLOWED_APPLY_CHECKS = 2
CONFIGURATION_OPERATIONS = {op.name for op in OPERATIONS if op.classification.value == "configuration"}


@pytest.fixture
def world() -> World:
    prepared = build_world()
    prepared.initialize()
    return prepared


def written(adapter: Any) -> list[str]:
    """The configuration operations the adapter executed."""
    return [name for name in adapter.executed if name in CONFIGURATION_OPERATIONS]


def test_empty_review_never_probes_dms_and_can_be_retried_after_staging(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = world.stage({})
    with monkeypatch.context() as patch:

        def unavailable() -> None:
            pytest.fail("An empty draft must not probe DMS")

        patch.setattr(world.detector, "detect", unavailable)
        for _ in range(2):
            package = world.engine.prepare(ADMIN, change_set)
            assert not package.ready
            assert package.plan is None
            assert package.preflight is not None
            assert package.preflight.codes() == {"empty_change_set"}
            assert package.change_set.status == "staged"
            assert not written(world.adapter)
    world.staging.stage_change(ADMIN, change_set, QUOTA_ANNA, NEW_QUOTA)
    assert world.engine.prepare(ADMIN, change_set).ready


def test_prepare_announces_only_a_status_transition() -> None:
    prepared = build_world()
    prepared.initialize()
    announced: list[int] = []
    engine = ApplyEngine(prepared.dependencies, replace(prepared.options, progress=lambda: announced.append(1)))
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    assert engine.prepare(ADMIN, change_set).ready
    assert prepared.status(change_set) == "in_review"
    assert announced == [1]
    assert engine.prepare(ADMIN, change_set).ready
    assert announced == [1]


def confirmation_for(engine: ApplyEngine, change_set: int) -> ApplyConfirmation:
    """Prepare with this engine and confirm what it showed."""
    return confirmation_of(engine.prepare(ADMIN, change_set))


def revert_alias_after_apply(adapter: FaultyAdapter) -> None:
    """An external writer puts the alias back right after the Apply wrote it."""

    def revert(operation: str) -> None:
        if operation == "set-alias":
            adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] = ["bob@example.org"]

    adapter.after_run = revert


def faulty_world(**options: Any) -> tuple[World, FaultyAdapter]:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter, WorldOptions(**options))
    prepared.initialize()
    return prepared, adapter


@EXAMPLES
@given(steps=st.lists(st.sampled_from(["apply", "fail", "adopt", "start"]), max_size=6))
def test_property_5_snapshots_stay_unchanged_and_only_confirmed_takeovers_and_verified_applies_create_one(
    steps: list[str],
) -> None:
    world, adapter = faulty_world(management_backup=lambda: None)
    expected_origins = ["bootstrap"]
    for number, step in enumerate(steps, start=1):
        before = world.snapshots()
        quota = 100 + number
        if step in {"apply", "start"}:
            changes = {QUOTA_ANNA: quota} if step == "apply" else {"mail.message_size_limit": 5_000_000 + number}
            outcome = world.apply(changes, risk=step == "start")
            assert outcome.status == "succeeded"
            expected_origins.append("apply")
            assert world.snapshots()[-1]["change_set_id"] == outcome.change_set_id
            assert outcome.snapshot_revision == len(expected_origins)
        elif step == "fail":
            adapter.fail.add("set-quota-target")
            outcome = world.apply({QUOTA_BOB: quota})
            adapter.fail.clear()
            assert outcome.status == "failed"
        else:
            adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = quota
            preview = world.drift.preview_baseline(ADMIN)
            world.drift.adopt_actual_state(ADMIN, preview.digest)
            expected_origins.append("adopt")
        after = world.snapshots()
        assert after[: len(before)] == before
        assert [row["origin"] for row in after] == expected_origins
        assert [row["revision"] for row in after] == list(range(1, len(after) + 1))
    world.database.close()


def test_apply_is_refused_while_another_open_change_set_stages_the_same_setting(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    world.stage({QUOTA_ANNA: NEW_QUOTA + 1})
    with pytest.raises(StagingError) as refused:
        world.engine.apply(ADMIN, change_set, confirmation)
    assert refused.value.code == "unresolved_conflicts"
    assert world.status(change_set) == "in_review"


def test_a_confirmed_apply_executes_verifies_journals_and_creates_exactly_one_snapshot(world: World) -> None:
    change_set = world.stage(
        {"mailbox.carl@example.org.exists": True, QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]},
        {"carl@example.org": PHRASE},
    )
    _, confirmation = world.review(change_set)

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "succeeded"
    assert [step.verification for step in outcome.steps] == [Verification.VERIFIED] * 3
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == NEW_QUOTA
    assert "carl@example.org" in world.adapter.state.mailboxes
    snapshots = world.snapshots()
    assert [row["origin"] for row in snapshots] == ["bootstrap", "apply"]
    assert snapshots[-1]["change_set_id"] == change_set
    assert snapshots[-1]["base_revision"] == 1
    payload = json.loads(snapshots[-1]["payload"])["values"]
    assert payload[QUOTA_ANNA] == NEW_QUOTA
    assert payload["mailbox.carl@example.org.exists"] is True
    assert world.status(change_set) == "succeeded"


def test_a_mailbox_left_without_its_quota_fails_the_apply_with_the_reason(world: World) -> None:
    message = "mailbox carl@example.org exists without its quota limit; set the limit or delete the mailbox"

    original = world.adapter.run_operation

    def fail_create(call: Any) -> OperationResult:
        if call.operation != "create-mailbox":
            return original(call)
        return OperationResult(
            operation=call.operation,
            status=OperationStatus.FAILED,
            duration_ms=0,
            message=message,
            technical_error="unexpected_response",
            simulated=True,
        )

    world.adapter.run_operation = fail_create  # type: ignore[method-assign]
    change_set = world.stage({"mailbox.carl@example.org.exists": True}, {"carl@example.org": PHRASE})
    _, confirmation = world.review(change_set)

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "failed"
    assert [step.status for step in outcome.steps] == [STEP_FAILED]
    assert message in str(outcome.steps[0].message)
    assert world.status(change_set) == "failed"


def test_a_retention_only_change_set_has_no_dms_step_and_stores_the_manager_setting(world: World) -> None:
    change_set = world.stage({KEY_METRICS_RAW_DAYS: RAW_DAYS, KEY_METRICS_AGGREGATE_DAYS: AGGREGATE_DAYS})
    package, confirmation = world.review(change_set)
    assert package.plan is not None
    assert package.plan.steps == []

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "succeeded"
    assert outcome.steps == []
    assert written(world.adapter) == []
    settings_repo = SettingsRepository(world.database)
    assert int(settings_repo.get(KEY_METRICS_RAW_DAYS)) == RAW_DAYS
    assert int(settings_repo.get(KEY_METRICS_AGGREGATE_DAYS)) == AGGREGATE_DAYS
    assert [row["origin"] for row in world.snapshots()] == ["bootstrap", "apply"]


def test_the_configuration_snapshot_exists_before_the_first_operation_runs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    seen: list[int] = []
    original = world.adapter.run_operation

    def spy(call: Any) -> Any:
        if call.operation == "set-quota-target":
            seen.append(len(world.database.query_all("SELECT id FROM config_snapshots")))
        return original(call)

    monkeypatch.setattr(world.adapter, "run_operation", spy)
    world.engine.apply(ADMIN, change_set, confirmation)

    assert seen == [1]
    row = world.database.query_one("SELECT content_before FROM config_snapshots")
    assert row is not None
    stored = json.loads(row["content_before"])
    assert stored["values"][QUOTA_ANNA] == 0
    assert stored["source"] == "simulated"


def test_audit_and_the_planned_operation_are_persisted_before_each_side_effect(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    seen: list[tuple[int, int]] = []
    original = world.adapter.run_operation

    def spy(call: Any) -> Any:
        if call.operation == "set-quota-target":
            planned = world.database.query_all(
                "SELECT * FROM execution_journals WHERE step = 'execute' AND result = 'planned'"
            )
            audited = world.database.query_all("SELECT * FROM audit_log WHERE action = 'apply.operation'")
            seen.append((len(planned), len(audited)))
        return original(call)

    monkeypatch.setattr(world.adapter, "run_operation", spy)
    world.engine.apply(ADMIN, change_set, confirmation)

    assert seen == [(1, 1)]
    results = [row["result"] for row in world.journal(change_set) if row["step"] == "execute"]
    assert results == ["planned", STEP_DONE]


def test_the_confirmer_is_audited_apart_from_the_creator() -> None:
    world = build_world(options=WorldOptions(users={OPERATOR.name: Role.OPERATOR}))
    world.initialize()
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA}, actor=OPERATOR)
    _, confirmation = world.review(change_set, ADMIN)

    world.engine.apply(ADMIN, change_set, confirmation)

    rows = world.database.query_all("SELECT * FROM audit_log WHERE action = 'apply.finalize'")
    assert [row["actor"] for row in rows] == ["admin"]
    assert "creator:operator" in rows[0]["target"]
    creator = world.database.query_one("SELECT creator FROM change_sets WHERE id = ?", (change_set,))
    assert creator is not None
    assert creator["creator"] == "operator"


def test_the_journal_audit_and_stored_plan_contain_no_secret(world: World) -> None:
    change_set = world.stage({}, {"anna@example.org": PHRASE})
    _, confirmation = world.review(change_set)
    outcome = world.engine.apply(ADMIN, change_set, confirmation)
    assert outcome.status == "succeeded"
    target_hash = world.adapter.state.mailboxes["anna@example.org"]["password_hash"]

    for query in STORED_ROWS:
        dump = json.dumps([[str(value) for value in row] for row in world.database.query_all(query)])
        assert PHRASE not in dump
        assert target_hash not in dump


def test_runtime_changes_use_only_contract_operations_inside_a_grant(world: World) -> None:
    world.adapter.executed.clear()
    world.apply({QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]})

    assert written(world.adapter) == ["set-quota-target", "set-alias"]
    assert set(world.adapter.executed) <= {op.name for op in OPERATIONS}


def test_a_password_change_is_verified_through_the_credential_check(world: World) -> None:
    outcome = world.apply({}, {"anna@example.org": PHRASE})

    assert outcome.status == "succeeded"
    assert outcome.steps[0].verification is Verification.VERIFIED


def test_without_a_credential_check_a_password_change_cannot_be_verified_and_ends_partial() -> None:
    prepared = build_world()
    prepared.initialize()
    engine = ApplyEngine(prepared.dependencies, replace(prepared.options, credential_check=None))
    change_set = prepared.stage({}, {"anna@example.org": PHRASE})

    outcome = engine.apply(ADMIN, change_set, confirmation_for(engine, change_set))

    assert outcome.status == "partial"
    assert outcome.steps[0].verification is Verification.NOT_OBSERVABLE
    assert len(prepared.snapshots()) == 1


def test_an_apply_is_impossible_without_an_initialized_desired_state() -> None:
    uninitialized = build_world()
    change_set = uninitialized.stage({QUOTA_ANNA: NEW_QUOTA})
    before = uninitialized.adapter.state.snapshot()

    package = uninitialized.engine.prepare(ADMIN, change_set)

    assert not package.ready
    assert package.preflight is not None
    assert "not_initialized" in package.preflight.codes()
    assert uninitialized.adapter.state.snapshot() == before
    with pytest.raises(ApplyError) as caught:
        uninitialized.engine.apply(
            ADMIN, change_set, ApplyConfirmation(content_digest="x", base_revision=None, plan_id="y")
        )
    assert caught.value.code == "status_conflict"


def test_an_apply_without_the_permission_is_denied_and_audited() -> None:
    guest = Actor("guest")
    restricted = build_world(options=WorldOptions(users={"guest": Role.READ_ONLY}))
    restricted.initialize()
    change_set = restricted.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = restricted.review(change_set)

    with pytest.raises(PermissionDeniedError):
        restricted.engine.apply(guest, change_set, confirmation)

    rows = restricted.database.query_all("SELECT * FROM audit_log WHERE action = 'apply.confirm'")
    assert [row["result"] for row in rows] == ["denied"]
    assert written(restricted.adapter) == []


def test_only_a_reviewed_change_set_can_be_applied(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})

    with pytest.raises(ApplyError) as caught:
        world.engine.apply(ADMIN, change_set, ApplyConfirmation(content_digest="x", base_revision=1, plan_id="y"))

    assert caught.value.code == "status_conflict"
    assert written(world.adapter) == []


def _assert_void(world: World, change_set: int, before: dict[str, Any]) -> None:
    assert world.adapter.state.snapshot() == before
    assert world.status(change_set) == "staged"
    assert len(world.snapshots()) == 1
    row = world.database.query_one("SELECT state FROM apply_runs ORDER BY id DESC LIMIT 1")
    assert row["state"] == "finished"  # the lock is released


def test_a_changed_change_set_voids_the_confirmation(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    before = world.adapter.state.snapshot()
    tampered = confirmation.model_copy(update={"content_digest": "0" * 64})

    with pytest.raises(ConfirmationVoidError):
        world.engine.apply(ADMIN, change_set, tampered)

    _assert_void(world, change_set, before)


def test_an_edit_after_the_review_returns_the_set_and_the_old_confirmation_is_refused(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    world.staging.stage_change(ADMIN, change_set, QUOTA_BOB, 7)

    with pytest.raises(ApplyError) as caught:
        world.engine.apply(ADMIN, change_set, confirmation)

    assert caught.value.code == "status_conflict"
    assert world.status(change_set) == "staged"
    assert written(world.adapter) == []


def test_a_changed_capability_voids_the_confirmation(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    before = world.adapter.state.snapshot()
    world.adapter.set_capability(Capability.QUOTA_TARGET, Availability.UNAVAILABLE)

    with pytest.raises(ConfirmationVoidError):
        world.engine.apply(ADMIN, change_set, confirmation)

    _assert_void(world, change_set, before)


def test_a_changed_support_verdict_voids_the_confirmation(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    before = world.adapter.state.snapshot()
    detection = world.detector.detect()
    outcome = detection.capabilities[Capability.QUOTA_TARGET]
    other = next(support for support in FunctionSupport if support != outcome.support)
    changed = {**detection.capabilities, Capability.QUOTA_TARGET: outcome.model_copy(update={"support": other})}
    monkeypatch.setattr(world.detector, "detect", lambda: detection.model_copy(update={"capabilities": changed}))

    with pytest.raises(ConfirmationVoidError):
        world.engine.apply(ADMIN, change_set, confirmation)

    _assert_void(world, change_set, before)


def test_a_changed_adapter_version_voids_the_confirmation() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    versioned = build_world(adapter)
    versioned.initialize()
    change_set = versioned.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = versioned.review(change_set)
    before = adapter.state.snapshot()
    adapter.version = VersionResult(version="17.0.0", confirmed=True)

    with pytest.raises(ConfirmationVoidError) as caught:
        versioned.engine.apply(ADMIN, change_set, confirmation)

    assert "different plan" in caught.value.reason
    _assert_void(versioned, change_set, before)


def test_a_withdrawn_permission_voids_the_confirmation_before_execute() -> None:
    class RevokingPermissions:
        def __init__(self, inner: PermissionChecker) -> None:
            self._inner = inner
            self.calls = 0

        def require(self, actor: Actor, permission: str) -> None:
            if permission == PERMISSION_APPLY:
                self.calls += 1
                if self.calls > ALLOWED_APPLY_CHECKS:
                    raise PermissionDeniedError(actor.name, permission)
            self._inner.require(actor, permission)

    prepared = build_world(options=WorldOptions(wrap_permissions=RevokingPermissions))
    prepared.initialize()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = prepared.review(change_set)
    before = prepared.adapter.state.snapshot()

    with pytest.raises(ConfirmationVoidError) as caught:
        prepared.engine.apply(ADMIN, change_set, confirmation)

    assert "permission" in caught.value.reason
    _assert_void(prepared, change_set, before)


def test_an_external_change_after_the_review_stops_the_apply_as_conflicted(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "conflicted"
    assert QUOTA_ANNA in outcome.message
    assert written(world.adapter) == []
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == EXTERNAL_QUOTA  # nothing was overwritten
    assert len(world.snapshots()) == 1
    entries = [row for row in world.journal(change_set) if row["step"] == "conflict_detection"]
    assert [row["result"] for row in entries] == ["external_change"]

    world.staging.rebase_change_set(ADMIN, change_set)
    _, again = world.review(change_set)
    assert world.engine.apply(ADMIN, change_set, again).status == "succeeded"
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == NEW_QUOTA


def test_a_newer_desired_state_revision_makes_the_base_revision_stale(world: World) -> None:
    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    world.adapter.state.mailboxes["bob@example.org"]["quota_bytes"] = 5
    world.drift.adopt_actual_state(ADMIN, world.drift.preview_baseline(ADMIN).digest)

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "conflicted"
    assert "base revision" in outcome.message
    assert written(world.adapter) == []
    world.staging.rebase_change_set(ADMIN, change_set)
    _, again = world.review(change_set)
    assert world.engine.apply(ADMIN, change_set, again).status == "succeeded"
    assert [row["origin"] for row in world.snapshots()] == ["bootstrap", "adopt", "apply"]


def test_a_second_apply_against_the_same_instance_is_rejected_while_one_runs() -> None:
    prepared, adapter = faulty_world()
    adapter.gate = "set-quota-target"
    first = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    second = prepared.stage({QUOTA_BOB: NEW_QUOTA})
    _, confirm_first = prepared.review(first)
    _, confirm_second = prepared.review(second)
    results: dict[str, Any] = {}
    thread = threading.Thread(target=lambda: results.update(first=prepared.engine.apply(ADMIN, first, confirm_first)))

    thread.start()
    assert adapter.entered.wait(10)
    with pytest.raises(ApplyBusyError):
        prepared.engine.apply(ADMIN, second, confirm_second)
    running = prepared.database.query_all("SELECT * FROM apply_runs WHERE state = 'running'")
    adapter.release.set()
    thread.join(10)

    assert len(running) == 1
    assert results["first"].status == "succeeded"
    assert prepared.status(second) == "in_review"  # untouched, not lost
    assert adapter.state.mailboxes["bob@example.org"]["quota_bytes"] is None
    refused = prepared.database.query_all("SELECT result FROM audit_log WHERE action = 'apply.lock'")
    assert "rejected: apply_busy" in [row["result"] for row in refused]


class _BlockingQuotaAdapter(SimulatedDmsAdapter):
    """The quota write blocks until released; its handler outlives the operation timeout."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        short = SimulationOptions(timeout_for=lambda definition: 0.2 if definition.name == "set-quota-target" else 5.0)
        super().__init__(options=short)

    def _set_quota(self, params: Any) -> Any:
        self.entered.set()
        assert self.release.wait(10)
        return super()._set_quota(params)


def _blocking_world(handler_end_wait: float) -> tuple[World, ApplyEngine, _BlockingQuotaAdapter]:
    adapter = _BlockingQuotaAdapter()
    prepared = build_world(adapter)
    prepared.initialize()
    engine = ApplyEngine(prepared.dependencies, replace(prepared.options, handler_end_wait=handler_end_wait))
    return prepared, engine, adapter


def _wait_until(condition: Any) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def _running_rows(prepared: World) -> list[Any]:
    return prepared.database.query_all("SELECT * FROM apply_runs WHERE state = 'running'")


def _hold_entries(prepared: World, change_set: int) -> list[Any]:
    return [row for row in prepared.journal(change_set) if row["step"] == "hold"]


def test_a_handler_that_ends_within_its_operation_timeout_needs_no_extra_wait() -> None:
    prepared, engine, adapter = _blocking_world(handler_end_wait=0.05)
    adapter.release.set()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    outcome = engine.apply(ADMIN, change_set, confirmation_for(engine, change_set))
    assert outcome.status == "succeeded"
    assert not _hold_entries(prepared, change_set)
    assert not _running_rows(prepared)


def test_a_timed_out_handler_that_ends_only_during_the_wait_is_concluded_from_the_re_read_state() -> None:
    prepared, engine, adapter = _blocking_world(handler_end_wait=5.0)
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    confirmation = confirmation_for(engine, change_set)
    threading.Timer(0.5, adapter.release.set).start()
    outcome = engine.apply(ADMIN, change_set, confirmation)
    assert outcome.status == "partial"
    assert outcome.reconciliation_offer
    assert not _hold_entries(prepared, change_set)
    assert not _running_rows(prepared)


def test_a_handler_that_does_not_end_after_the_wait_keeps_the_lock_and_the_apply_open() -> None:
    prepared, engine, adapter = _blocking_world(handler_end_wait=0.1)
    first = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    second = prepared.stage({QUOTA_BOB: NEW_QUOTA})
    confirm_second = confirmation_for(engine, second)
    outcome = engine.apply(ADMIN, first, confirmation_for(engine, first))
    assert outcome.status == "applying"
    assert not outcome.reconciliation_offer
    assert "WARNING" in outcome.message
    assert "still running" in outcome.message
    assert prepared.status(first) == "applying"
    assert len(_running_rows(prepared)) == 1
    assert len(_hold_entries(prepared, first)) == 1
    with pytest.raises(ApplyBusyError):
        engine.apply(ADMIN, second, confirm_second)
    adapter.release.set()
    assert _wait_until(lambda: not _running_rows(prepared))


def test_the_apply_lock_lives_as_long_as_a_writing_handler_that_outlives_timeout_and_wait() -> None:
    prepared, engine, adapter = _blocking_world(handler_end_wait=0.1)
    first = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    second = prepared.stage({QUOTA_BOB: NEW_QUOTA})
    confirm_second = confirmation_for(engine, second)
    engine.apply(ADMIN, first, confirmation_for(engine, first))

    # Deliberate window: it spans several polls of the settling thread after both waits have elapsed.
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        with pytest.raises(ApplyBusyError):
            engine.apply(ADMIN, second, confirm_second)
        assert len(_running_rows(prepared)) == 1
        assert prepared.status(first) == "applying"
        assert prepared.database.query_all("SELECT 1 FROM audit_log WHERE action = 'apply.finalize'") == []
        assert adapter.state.mailboxes["bob@example.org"]["quota_bytes"] is None
        time.sleep(0.25)

    adapter.release.set()
    assert _wait_until(lambda: not _running_rows(prepared))
    assert prepared.status(first) == "partial"
    assert engine.apply(ADMIN, second, confirmation_for(engine, second)).status == "succeeded"


class _BlockingAliasAdapter(SimulatedDmsAdapter):
    """The alias deletion blocks until released; its handler outlives the operation timeout."""

    def __init__(self) -> None:
        self.release = threading.Event()
        short = SimulationOptions(timeout_for=lambda definition: 0.2 if definition.name == "delete-alias" else 5.0)
        super().__init__(options=short)

    def _delete_alias(self, params: Any) -> Any:
        assert self.release.wait(10)
        return super()._delete_alias(params)


def test_a_compensation_whose_handler_outlives_its_timeout_keeps_the_lock_until_it_ends() -> None:
    inner = _BlockingAliasAdapter()
    adapter = FaultyAdapter(inner)
    prepared = build_world(adapter)
    prepared.initialize()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)
    other = prepared.stage({QUOTA_BOB: NEW_QUOTA})
    confirm_other = confirmation_for(prepared.engine, other)

    outcome = prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    assert outcome.status == STEP_FAILED
    assert "lock stays held" in outcome.message
    assert len(_running_rows(prepared)) == 1
    with pytest.raises(ApplyBusyError):
        prepared.engine.apply(ADMIN, other, confirm_other)
    inner.release.set()
    assert _wait_until(lambda: not _running_rows(prepared))
    reverified = [
        r for r in prepared.journal(change_set) if r["step"] == "reverify" and r["operation"] == "00:delete-alias"
    ]
    assert [r["result"] for r in reverified] == ["verified"]
    assert prepared.engine.apply(ADMIN, other, confirmation_for(prepared.engine, other)).status == "succeeded"


def test_a_compensation_whose_handler_ended_before_the_release_returns_the_reverified_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inner = _BlockingAliasAdapter()
    adapter = FaultyAdapter(inner)
    prepared = build_world(adapter)
    prepared.initialize()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)

    def handler_ended(_: float) -> bool:
        inner.release.set()
        return inner.wait_for_writers(5.0)

    monkeypatch.setattr(adapter, "wait_for_writers", handler_ended)
    outcome = prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    assert outcome.verification == "verified"
    assert outcome.status == STEP_DONE


def test_recovery_reports_a_compensation_whose_timed_out_outcome_was_never_re_read() -> None:
    inner = _BlockingAliasAdapter()
    adapter = FaultyAdapter(inner)
    prepared = build_world(adapter)
    prepared.initialize()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)
    prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    prepared.new_engine().recover_interrupted()
    run = prepared.database.query_one(
        "SELECT note FROM apply_runs WHERE change_set_id = ? AND kind = 'compensation'", (change_set,)
    )
    inner.release.set()

    assert "never re-read" in run["note"]


def test_a_later_reverification_closes_the_open_compensation_outcome() -> None:
    inner = _BlockingAliasAdapter()
    adapter = FaultyAdapter(inner)
    prepared = build_world(adapter)
    prepared.initialize()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)
    prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)
    inner.release.set()
    assert _wait_until(lambda: not _running_rows(prepared))

    steps = [(r["step"], r["result"]) for r in prepared.journal(change_set) if r["operation"] == "00:delete-alias"]
    assert steps.index(("reverify", "verified")) > steps.index(("hold", "compensation_outcome_open"))
    assert (
        "never re-read"
        not in prepared.database.query_one(
            "SELECT COALESCE(note, '') AS note FROM apply_runs WHERE change_set_id = ? AND kind = 'compensation'",
            (change_set,),
        )["note"]
    )


def test_a_failing_compensation_reverification_still_releases_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    inner = _BlockingAliasAdapter()
    adapter = FaultyAdapter(inner)
    prepared = build_world(adapter)
    prepared.initialize()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)

    def broken(*_: Any) -> Any:
        raise RuntimeError

    monkeypatch.setattr(prepared.engine, "_reverified_compensation", broken)
    prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)
    inner.release.set()

    assert _wait_until(lambda: not _running_rows(prepared))


@pytest.mark.parametrize("wait", [0, -1.0, float("nan"), float("inf"), 3601.0, True, "5"])
def test_the_handler_end_wait_must_be_a_positive_bounded_number(wait: Any) -> None:
    with pytest.raises(ValueError, match="handler_end_wait"):
        ApplyOptions(handler_end_wait=wait)


def test_the_handler_end_wait_defaults_to_60_seconds_and_accepts_a_short_value() -> None:
    assert ApplyOptions().handler_end_wait == pytest.approx(60)
    assert ApplyOptions(handler_end_wait=0.05).handler_end_wait == pytest.approx(0.05)


def test_a_partial_apply_is_detected_leaves_the_snapshot_alone_and_is_not_repeated() -> None:
    prepared, adapter = faulty_world()
    adapter.fail.add("set-alias")
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]})
    _, confirmation = prepared.review(change_set)
    before = prepared.snapshots()

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "partial"
    assert outcome.reconciliation_offer
    assert [(s.operation, s.status) for s in outcome.steps] == [
        ("set-quota-target", "verified"),
        ("set-alias", "failed"),
    ]
    assert adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == NEW_QUOTA
    assert prepared.snapshots() == before
    assert any(row["step"] == "refresh" for row in prepared.journal(change_set))
    adapter.fail.clear()
    with pytest.raises(ApplyError) as caught:
        prepared.engine.apply(ADMIN, change_set, confirmation)
    assert caught.value.code == "status_conflict"
    assert adapter.executed.count("set-quota-target") == 1


def test_an_apply_whose_first_step_fails_is_failed_not_partial() -> None:
    prepared, adapter = faulty_world()
    adapter.fail.add("set-quota-target")

    outcome = prepared.apply({QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]})

    assert outcome.status == "failed"
    assert [s.status for s in outcome.steps] == ["failed", "not_run"]
    assert adapter.state.aliases == {}
    assert len(prepared.snapshots()) == 1


def test_a_step_that_applied_but_does_not_verify_counts_as_partial() -> None:
    prepared, adapter = faulty_world()
    revert_alias_after_apply(adapter)
    outcome = prepared.apply({ALIAS_SALES: ["anna@example.org"]})

    assert outcome.status == "partial"
    assert outcome.steps[0].verification is Verification.MISMATCH
    assert len(prepared.snapshots()) == 1


def test_reverification_repeats_only_the_verify_phase() -> None:
    prepared, adapter = faulty_world()
    revert_alias_after_apply(adapter)
    outcome = prepared.apply({ALIAS_SALES: ["anna@example.org"]})
    assert outcome.status == "partial"
    executed = written(adapter)
    executions = [r for r in prepared.journal(outcome.change_set_id) if r["step"] == "execute"]

    first = prepared.engine.reverify(ADMIN, outcome.change_set_id)
    adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] = ["anna@example.org"]
    second = prepared.engine.reverify(ADMIN, outcome.change_set_id)

    assert not first.all_verified
    assert second.all_verified
    assert written(adapter) == executed
    assert [r for r in prepared.journal(outcome.change_set_id) if r["step"] == "execute"] == executions
    assert [r for r in prepared.journal(outcome.change_set_id) if r["step"] == "reverify"]
    assert prepared.status(outcome.change_set_id) == "partial"  # a repeated check alone does not complete the Apply


def _apply_two_aliases_failing_the_second(prepared: World, adapter: FaultyAdapter) -> int:
    """info@ is written and verified (step 0); the following set-alias for sales@ fails, so the Apply is partial."""

    def fail_from_now_on(operation: str) -> None:
        if operation == "set-alias":
            adapter.fail.add("set-alias")

    adapter.after_run = fail_from_now_on
    outcome = prepared.apply({ALIAS_INFO: ["anna@example.org"], ALIAS_SALES: ["anna@example.org"]})
    adapter.after_run = None
    assert outcome.status == "partial"
    return outcome.change_set_id


def test_a_safe_compensating_action_runs_only_after_confirmation() -> None:
    prepared, adapter = faulty_world()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)
    before = written(adapter)

    with pytest.raises(ApplyError) as caught:
        prepared.engine.compensate(ADMIN, change_set, 0, confirmed=False)
    assert caught.value.code == "confirmation_required"
    assert written(adapter) == before

    outcome = prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    assert outcome.status == STEP_DONE
    assert outcome.operation == "delete-alias"
    assert (AliasKind.ADDRESS.value, "info@example.org") not in adapter.state.aliases
    assert [r["result"] for r in prepared.journal(change_set) if r["step"] == "compensate"] == ["planned", STEP_DONE]


def test_a_compensating_action_is_refused_when_another_writer_changed_the_alias_since() -> None:
    prepared, adapter = faulty_world()
    change_set = _apply_two_aliases_failing_the_second(prepared, adapter)
    adapter.state.aliases[(AliasKind.ADDRESS.value, "info@example.org")] = ["bob@example.org"]
    executed = list(adapter.executed)

    with pytest.raises(ApplyError) as caught:
        prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    assert caught.value.code == "compensation_conflict"
    assert adapter.executed == executed
    assert adapter.state.aliases[(AliasKind.ADDRESS.value, "info@example.org")] == ["bob@example.org"]


def test_a_compensating_action_is_refused_when_the_alias_existed_before() -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter)
    seed_alias(adapter.inner, "sales@example.org", ["bob@example.org"])
    prepared.initialize()
    revert_alias_after_apply(adapter)
    change_set = prepared.apply({ALIAS_SALES: ["anna@example.org"]}).change_set_id

    with pytest.raises(ApplyError) as caught:
        prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    assert caught.value.code == "compensation_not_safe"
    assert (AliasKind.ADDRESS.value, "sales@example.org") in adapter.state.aliases


def test_a_step_that_never_ran_is_not_compensated_even_if_the_alias_now_exists() -> None:
    prepared, adapter = faulty_world()
    adapter.fail.add("set-alias")
    change_set = prepared.apply({ALIAS_SALES: ["anna@example.org"]}).change_set_id
    adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] = ["bob@example.org"]  # created externally
    executed = list(adapter.executed)

    with pytest.raises(ApplyError) as caught:
        prepared.engine.compensate(ADMIN, change_set, 0, confirmed=True)

    assert caught.value.code == "compensation_not_safe"
    assert adapter.executed == executed
    assert adapter.state.aliases[(AliasKind.ADDRESS.value, "sales@example.org")] == ["bob@example.org"]


def test_a_stored_unknown_key_is_rejected_as_unmanaged_instead_of_aborting_the_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared, _ = faulty_world()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    view = prepared.staging.get_change_set(ADMIN, change_set)
    ChangeSetRepository(prepared.database).add_item(change_set, "no.such.setting", 1, 2, "live_reload")
    # The staging view cannot render a foreign key; the assessment under test is the engine's own.
    monkeypatch.setattr(prepared.staging, "get_change_set", lambda _actor, _id: view)
    package = prepared.engine.prepare(ADMIN, change_set)
    assert (package.ready, package.plan) == (False, None)
    assert CODE_UNMANAGED in package.preflight.codes()


def test_a_value_that_became_unknown_is_a_conflict_not_an_overwrite(monkeypatch: pytest.MonkeyPatch) -> None:
    prepared, adapter = faulty_world()
    assert prepared.apply({QUOTA_ANNA: NEW_QUOTA}).status == "succeeded"
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA + 1})
    _, confirmation = prepared.review(change_set)
    writes_before = written(adapter)
    read = adapter.read_state

    def read_with_unknown_quota(keys: list[str]) -> dict[str, SettingValue]:
        answers = dict(read(keys))
        answers[QUOTA_ANNA] = SettingValue(key=QUOTA_ANNA, state=ObservationState.UNKNOWN)
        return answers

    monkeypatch.setattr(adapter, "read_state", read_with_unknown_quota)

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "conflicted"
    assert [row["result"] for row in prepared.journal(change_set) if row["step"] == "conflict_detection"] == [
        "unknown_actual_state"
    ]
    assert written(adapter) == writes_before
    assert adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == NEW_QUOTA


def test_a_crash_between_the_side_effect_and_its_result_is_recovered_at_the_next_start() -> None:
    prepared, adapter = faulty_world()
    adapter.crash_after.add("set-alias")
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]})
    _, confirmation = prepared.review(change_set)
    with pytest.raises(SimulatedCrashError):
        prepared.engine.apply(ADMIN, change_set, confirmation)
    prepared.database.execute("UPDATE apply_runs SET state = 'running', finished_at = NULL")
    other = prepared.stage({QUOTA_BOB: 5})
    _, other_confirmation = prepared.review(other)
    executed = list(adapter.executed)

    with pytest.raises(ApplyBusyError):
        prepared.engine.apply(ADMIN, other, other_confirmation)
    restarted = prepared.new_engine()
    recovered = restarted.recover_interrupted()

    assert recovered == [change_set]
    assert prepared.status(change_set) == "partial"  # the alias exists: the operation was executed
    assert [op for op in adapter.executed if op in CONFIGURATION_OPERATIONS] == [
        op for op in executed if op in CONFIGURATION_OPERATIONS
    ]  # recovery repeats nothing
    run = prepared.database.query_one("SELECT state FROM apply_runs WHERE change_set_id = ?", (change_set,))
    assert run["state"] == "interrupted"
    journal = prepared.journal(change_set)
    unconfirmed = [r for r in journal if r["operation"] == "01:set-alias" and r["result"] == "planned"]
    assert unconfirmed
    assert any(r["step"] == "refresh" for r in journal)
    assert len(prepared.snapshots()) == 1
    assert restarted.recover_interrupted() == []
    _, retry = prepared.review(other)
    assert restarted.apply(ADMIN, other, retry).status == "succeeded"  # the lock is free again


def test_a_crash_before_any_operation_ran_marks_the_apply_failed() -> None:
    prepared, adapter = faulty_world()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = prepared.review(change_set)
    adapter.on_run = lambda operation: (
        (_ for _ in ()).throw(SimulatedCrashError) if operation == "set-quota-target" else None
    )
    with pytest.raises(SimulatedCrashError):
        prepared.engine.apply(ADMIN, change_set, confirmation)
    prepared.database.execute("UPDATE apply_runs SET state = 'running', finished_at = NULL")

    assert prepared.new_engine().recover_interrupted() == [change_set]

    assert prepared.status(change_set) == "failed"
    assert adapter.state.mailboxes["anna@example.org"]["quota_bytes"] is None


def test_an_unexpected_exception_mid_apply_is_reconciled_instead_of_leaving_the_set_in_application() -> None:
    prepared, adapter = faulty_world()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = prepared.review(change_set)

    def explode(operation: str) -> None:
        if operation == "set-quota-target":
            raise RuntimeError

    adapter.on_run = explode
    executed = list(adapter.executed)

    with pytest.raises(RuntimeError):
        prepared.engine.apply(ADMIN, change_set, confirmation)

    assert prepared.status(change_set) == "failed"
    assert prepared.database.query_one("SELECT state FROM apply_runs")["state"] == "interrupted"
    assert len(prepared.snapshots()) == 1  # only the pre-apply configuration snapshot
    assert [op for op in adapter.executed if op in CONFIGURATION_OPERATIONS] == [
        op for op in executed if op in CONFIGURATION_OPERATIONS
    ]  # nothing is retried


def test_sigterm_stops_a_running_apply_after_the_current_operation_and_closes_sqlite(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    initialize_schema(database)
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    prepared = build_world(adapter, WorldOptions(database=database))
    prepared.initialize()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]})
    _, confirmation = prepared.review(change_set)
    adapter.on_run = lambda operation: prepared.engine.request_stop() if operation == "set-quota-target" else None

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "partial"
    assert "SIGTERM" in outcome.message
    assert [s.status for s in outcome.steps] == ["verified", "not_run"]
    assert adapter.state.aliases == {}
    later = prepared.stage({QUOTA_BOB: 5})
    with pytest.raises(ApplyError) as caught:
        prepared.engine.apply(ADMIN, later, confirmation_for(prepared.engine, later))
    assert caught.value.code == "shutting_down"
    assert prepared.engine.shutdown(close_database=True)
    reopened = sqlite3.connect(tmp_path / "state.db")
    assert reopened.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert reopened.execute("SELECT state FROM apply_runs").fetchone() == ("interrupted",)
    reopened.close()


def test_when_the_planned_entry_cannot_be_persisted_the_side_effect_does_not_happen() -> None:
    prepared = build_world()
    prepared.initialize()
    flaky = FlakyAudit(prepared.database, lambda event: event.action == "apply.operation")
    engine = ApplyEngine(replace(prepared.dependencies, audit=flaky), prepared.options)
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})

    outcome = engine.apply(ADMIN, change_set, confirmation_for(engine, change_set))

    assert flaky.failures == 1
    assert outcome.status == "failed"
    assert written(prepared.adapter) == []
    assert prepared.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] is None
    assert len(prepared.snapshots()) == 1


def test_a_journal_failure_before_the_side_effect_prevents_it(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    original = ExecutionJournalRepository.append

    def failing(self: ExecutionJournalRepository, entry: Any) -> int:
        if entry.result == "planned":
            message = "disk full"
            raise sqlite3.OperationalError(message)
        return original(self, entry)

    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = world.review(change_set)
    monkeypatch.setattr(ExecutionJournalRepository, "append", failing)

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "failed"
    assert written(world.adapter) == []
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] is None
    assert len(world.snapshots()) == 1


def test_a_journal_failure_after_the_side_effect_treats_the_apply_as_interrupted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = ExecutionJournalRepository.append

    def failing(self: ExecutionJournalRepository, entry: Any) -> int:
        if entry.result == STEP_DONE:
            message = "disk full"
            raise sqlite3.OperationalError(message)
        return original(self, entry)

    change_set = world.stage({QUOTA_ANNA: NEW_QUOTA, ALIAS_SALES: ["anna@example.org"]})
    _, confirmation = world.review(change_set)
    monkeypatch.setattr(ExecutionJournalRepository, "append", failing)

    outcome = world.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "partial"
    assert "interrupted" in outcome.message
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == NEW_QUOTA  # the effect happened
    assert written(world.adapter) == ["set-quota-target"]  # and nothing ran after the failed protocol write
    assert len(world.snapshots()) == 1
    assert world.database.query_one("SELECT state FROM apply_runs")["state"] == "interrupted"


def test_a_journal_failure_after_a_failed_operation_with_an_effect_re_reads_the_actual_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared, adapter = faulty_world()
    original = ExecutionJournalRepository.append

    def failing(self: ExecutionJournalRepository, entry: Any) -> int:
        if entry.result == STEP_FAILED:
            message = "disk full"
            raise sqlite3.OperationalError(message)
        return original(self, entry)

    def effect_despite_failure(operation: str) -> None:
        if operation == "set-quota-target":
            adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = NEW_QUOTA

    adapter.fail.add("set-quota-target")
    adapter.on_run = effect_despite_failure
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = prepared.review(change_set)
    monkeypatch.setattr(ExecutionJournalRepository, "append", failing)

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == "partial"  # the adapter said failed, the re-read shows the effect
    assert "interrupted" in outcome.message
    assert len(prepared.snapshots()) == 1


def test_an_audit_failure_while_finalizing_leaves_no_snapshot_and_an_interrupted_apply() -> None:
    prepared = build_world()
    prepared.initialize()
    flaky = FlakyAudit(prepared.database, lambda event: event.action == "apply.finalize")
    engine = ApplyEngine(replace(prepared.dependencies, audit=flaky), prepared.options)
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})

    outcome = engine.apply(ADMIN, change_set, confirmation_for(engine, change_set))

    assert outcome.status == "partial"
    assert len(prepared.snapshots()) == 1  # the snapshot was part of the failed transaction
    assert prepared.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == NEW_QUOTA
    assert prepared.database.query_one("SELECT state FROM apply_runs")["state"] == "interrupted"


def test_an_unreadable_mail_inventory_blocks_only_change_sets_with_mail_objects() -> None:
    prepared, adapter = faulty_world()
    settings_only = prepared.stage({"mail.message_size_limit": 5_000_000})
    mail_objects = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    adapter.fail.add("list-mailboxes")

    def codes(change_set: int) -> list[str]:
        return [finding.code for finding in prepared.engine.prepare(ADMIN, change_set).preflight.findings]

    assert "inventory_unavailable" not in codes(settings_only)
    assert "inventory_unavailable" in codes(mail_objects)


def test_apply_state_changes_are_logged_at_info_without_values(caplog: pytest.LogCaptureFixture) -> None:
    prepared, _ = faulty_world()
    change_set = prepared.stage({QUOTA_ANNA: NEW_QUOTA})
    _, confirmation = prepared.review(change_set)
    with caplog.at_level(logging.INFO, logger="app.apply.engine"):
        assert prepared.engine.apply(ADMIN, change_set, confirmation).status == "succeeded"
    lines = [record.getMessage() for record in caplog.records]
    assert any(line.startswith(f"apply lock acquired change_set_id={change_set} ") for line in lines)
    assert any(line.endswith("to=succeeded") for line in lines)
    assert all(
        "anna@example.org" not in line and str(NEW_QUOTA) not in line.split("change_set_id=")[-1] for line in lines
    )
