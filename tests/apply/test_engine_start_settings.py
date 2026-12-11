#!/usr/bin/env python3
#
# tests/apply/test_engine_start_settings.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Apply_Engine with start settings: verified Written_State, generation in T5, partial writes, concurrency.

All of it runs against the simulated adapter: it proves the engine's logic, not what DMS does.
"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from app.adapters.base import OperationCall, OperationResult
from app.adapters.contract import VersionResult
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17 import executor_start
from app.adapters.v17.start_set import MANAGED_START_VARIABLES, START_VALUE_DIR
from app.apply.engine import ApplyEngine
from app.apply.model import ApplyBusyError, ApplyConfirmation, ApplyOutcome, ExecutionPlan
from app.config.volume import ManagedVolume
from app.db.sqlite.repositories import StartGenerationRepository
from app.services.staging import STATUS_FAILED, STATUS_PARTIAL, STATUS_SUCCEEDED
from tests.apply.support import FaultyAdapter, FlakyAudit, SimulatedCrashError, World, WorldOptions, build_world
from tests.executor_world import ExecutorWorld, executor_module
from tests.services.doubles import ADMIN

SIZE = "mail.message_size_limit"
SIZE_FILE = "POSTFIX_MESSAGE_SIZE_LIMIT"
GREYLIST = "spam.greylisting.enabled"
GREYLIST_FILE = "RSPAMD_GREYLISTING"
NEW_SIZE = 52_428_800
OLD_SIZE = "20000000"
DEFAULT_SIZE = 10_240_000
STEP = timedelta(seconds=7)


def start_world(stored: dict[str, str] | None = None) -> tuple[World, FaultyAdapter]:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    adapter.state.start_values.update(stored or {})
    prepared = build_world(adapter, WorldOptions())
    prepared.initialize()
    return prepared, adapter


def generations(prepared: World, change_set: int) -> list[dict[str, Any]]:
    return StartGenerationRepository(prepared.database).for_change_set(change_set)


def stage_and_review(
    prepared: World, changes: dict[str, Any], resets: tuple[str, ...] = ()
) -> tuple[int, ExecutionPlan, ApplyConfirmation]:
    change_set = prepared.stage(changes)
    for key in resets:
        prepared.staging.stage_reset(ADMIN, change_set, key)
    package, confirmation = prepared.review(change_set, risk=True)
    assert package.plan is not None
    return change_set, package.plan, confirmation


def test_a_verified_write_records_one_generation_stamped_at_the_verification() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    started = prepared.clock.now
    adapter.inner.start.after_file_written = lambda _key: prepared.clock.advance(STEP)
    change_set, _plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE})

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == STATUS_SUCCEEDED
    assert adapter.state.start_values[SIZE_FILE] == str(NEW_SIZE)
    [generation] = generations(prepared, change_set)
    assert (generation["logical_key"], generation["present"], generation["value"]) == (SIZE, True, NEW_SIZE)
    assert generation["value_source"] == "user_override"
    assert generation["written_at"] == (started + STEP).isoformat()
    assert prepared.status(change_set) == STATUS_SUCCEEDED


def test_a_reset_and_a_value_equal_to_the_default_are_recorded_by_their_value_source() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE, GREYLIST_FILE: "1"})
    change_set, _plan, confirmation = stage_and_review(prepared, {}, resets=(GREYLIST,))
    assert prepared.engine.apply(ADMIN, change_set, confirmation).status == STATUS_SUCCEEDED
    assert GREYLIST_FILE not in adapter.state.start_values
    [reset] = generations(prepared, change_set)
    assert (reset["present"], reset["value"], reset["value_source"]) == (False, None, "never_set")

    explicit, _plan, confirmation = stage_and_review(prepared, {SIZE: DEFAULT_SIZE})
    assert prepared.engine.apply(ADMIN, explicit, confirmation).status == STATUS_SUCCEEDED
    [default] = generations(prepared, explicit)
    assert (default["present"], default["value"], default["value_source"]) == (True, DEFAULT_SIZE, "explicit_default")


def test_a_failure_in_t5_leaves_the_written_file_but_no_generation_and_no_success() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    flaky = FlakyAudit(prepared.database, lambda event: event.action == "apply.finalize")
    engine = ApplyEngine(replace(prepared.dependencies, audit=flaky), prepared.options)
    change_set = prepared.stage({SIZE: NEW_SIZE})
    package = engine.prepare(ADMIN, change_set)
    assert package.plan is not None
    confirmation = ApplyConfirmation(
        content_digest=package.change_set.content_digest,
        base_revision=package.change_set.base_revision,
        plan_id=package.plan.plan_id,
        risk_acknowledged=True,
    )

    outcome = engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status != STATUS_SUCCEEDED
    assert outcome.status == STATUS_PARTIAL
    assert adapter.state.start_values[SIZE_FILE] == str(NEW_SIZE)
    assert generations(prepared, change_set) == []
    assert len(prepared.snapshots()) == 1
    assert prepared.database.query_one("SELECT state FROM apply_runs")["state"] == "interrupted"


def test_a_write_that_fails_and_is_restored_is_no_success_and_leaves_no_generation() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    change_set, plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE, GREYLIST: True})
    first, second = plan.steps[0].parameters["order"]

    def fail_at_second(key: str) -> None:
        if key == first:
            return
        message = "simulated write failure"
        raise OSError(message)

    adapter.inner.start.after_file_written = fail_at_second
    before = dict(adapter.state.start_values)

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert second != first
    assert outcome.status == STATUS_FAILED
    assert outcome.affected_keys == []
    assert adapter.state.start_values == before
    assert generations(prepared, change_set) == []
    [step] = outcome.steps
    assert step.effect is not None
    assert step.effect.state == "rolled_back"


def test_a_proven_partial_effect_stays_visible_with_the_affected_keys_and_the_recovery_path() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    change_set, plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE, GREYLIST: True})
    first = plan.steps[0].parameters["order"][0]
    file_of_first = SIZE_FILE if first == SIZE else GREYLIST_FILE

    def external_write_then_fail(key: str) -> None:
        if key == first:
            adapter.state.start_values[file_of_first] = "7"
            message = "simulated write failure"
            raise OSError(message)

    adapter.inner.start.after_file_written = external_write_then_fail

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == STATUS_PARTIAL
    assert outcome.affected_keys == [first]
    assert first in outcome.message
    assert "apply again" in outcome.message
    assert generations(prepared, change_set) == []
    [step] = outcome.steps
    assert step.effect is not None
    assert step.effect.affected_keys == [first]


def test_a_restart_in_the_middle_of_the_write_keeps_the_written_prefix_visible_as_partial() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    change_set, plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE, GREYLIST: True})
    first = plan.steps[0].parameters["order"][0]

    def die_with_a_prefix_on_disk(operation: str) -> None:
        if operation == "write-start-settings":
            adapter.state.start_values[SIZE_FILE if first == SIZE else GREYLIST_FILE] = "7"
            raise SimulatedCrashError

    adapter.on_run = die_with_a_prefix_on_disk
    with pytest.raises(SimulatedCrashError):
        prepared.engine.apply(ADMIN, change_set, confirmation)
    prepared.database.execute("UPDATE apply_runs SET state = 'running', finished_at = NULL")

    assert prepared.new_engine().recover_interrupted() == [change_set]

    assert prepared.status(change_set) == STATUS_PARTIAL
    assert generations(prepared, change_set) == []


def test_a_second_apply_during_the_write_gets_apply_busy_and_the_writing_flag_is_set() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    other = prepared.stage({"mailbox.anna@example.org.quota": 4096})
    _, other_confirmation = prepared.review(other, risk=True)
    change_set, _plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE})
    seen: list[Any] = []

    def probe(_key: str) -> None:
        seen.append(prepared.engine.start_write_running())
        with pytest.raises(ApplyBusyError):
            prepared.engine.apply(ADMIN, other, other_confirmation)

    adapter.inner.start.after_file_written = probe
    assert not prepared.engine.start_write_running()

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == STATUS_SUCCEEDED
    assert seen == [True]
    assert not prepared.engine.start_write_running()


def test_writing_stays_set_while_a_handler_is_held_back_and_ends_with_the_run() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    change_set, _plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE})
    adapter.gate = "write-start-settings"
    done: list[ApplyOutcome] = []
    thread = threading.Thread(target=lambda: done.append(prepared.engine.apply(ADMIN, change_set, confirmation)))
    thread.start()
    try:
        assert adapter.entered.wait(10)
        assert prepared.engine.start_write_running()
    finally:
        adapter.release.set()
        thread.join(10)

    assert done[0].status == STATUS_SUCCEEDED
    assert not prepared.engine.start_write_running()


def test_a_change_between_planning_and_writing_ends_in_external_change_without_a_write() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    change_set, _plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE})

    def external(operation: str) -> None:
        if operation == "write-start-settings":
            adapter.state.start_values[SIZE_FILE] = "30000000"

    adapter.on_run = external

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == STATUS_FAILED
    assert "external_change" in outcome.message
    assert adapter.state.start_values[SIZE_FILE] == "30000000"
    assert generations(prepared, change_set) == []


def test_a_recreate_between_two_files_sees_a_prefix_and_no_observation_of_the_write_counts() -> None:
    prepared, adapter = start_world({SIZE_FILE: OLD_SIZE})
    change_set, _plan, confirmation = stage_and_review(prepared, {SIZE: NEW_SIZE, GREYLIST: True})
    seen: list[tuple[Any, Any]] = []

    def recreate_in_between(_key: str) -> None:
        prepared.clock.advance(STEP)
        adapter.inner.recreate()
        seen.append((adapter.state.running[SIZE], adapter.state.running[GREYLIST]))

    adapter.inner.start.after_file_written = recreate_in_between

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == STATUS_SUCCEEDED
    assert seen[0] != (NEW_SIZE, True)
    assert seen[-1] == (NEW_SIZE, True)
    stamps = {generation["written_at"] for generation in generations(prepared, change_set)}
    assert stamps == {prepared.clock.now.isoformat()}


def _rspamd_file_absent() -> tuple[World, FaultyAdapter]:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    adapter.state.wizard_files.pop("ENABLE_RSPAMD")
    prepared = build_world(adapter, WorldOptions())
    prepared.initialize()
    return prepared, adapter


def test_the_baseline_holds_the_service_switch_the_wizard_wrote_so_a_dependent_setting_is_ready() -> None:
    prepared, _ = start_world()
    values = json.loads(prepared.snapshots()[-1]["payload"])["values"]
    assert values["services.rspamd.enabled"] is True
    package = prepared.engine.prepare(ADMIN, prepared.stage({GREYLIST: True}))
    assert package.preflight.ok, package.preflight.findings


def test_a_dependency_missing_in_the_baseline_is_met_by_the_written_value_not_by_the_default() -> None:
    prepared, adapter = _rspamd_file_absent()
    assert "services.rspamd.enabled" not in json.loads(prepared.snapshots()[-1]["payload"])["values"]
    unreadable = prepared.engine.prepare(ADMIN, prepared.stage({GREYLIST: True}))
    assert [f.code for f in unreadable.preflight.findings] == ["dependency_violated"]
    adapter.state.wizard_files["ENABLE_RSPAMD"] = "1"
    met = prepared.engine.prepare(ADMIN, prepared.stage({"spam.learning.auto.enabled": True}))
    assert met.preflight.ok, met.preflight.findings
    adapter.state.wizard_files["ENABLE_RSPAMD"] = "0"
    off = prepared.engine.prepare(ADMIN, prepared.stage({GREYLIST: True}))
    assert [f.code for f in off.preflight.findings] == ["dependency_violated"]


class _ExecutorWrites(FaultyAdapter):
    """The simulated world, but start values are written and restored by the real executor adapter."""

    def __init__(self, inner: SimulatedDmsAdapter, executor_adapter: executor_start.ExecutorAdapterV17) -> None:
        super().__init__(inner)
        self.executor_adapter = executor_adapter

    def run_operation(self, call: OperationCall) -> OperationResult:
        if call.operation in {"write-start-settings", "restore-start-settings"}:
            return self.executor_adapter.run_operation(call)
        return super().run_operation(call)


def test_a_wrapper_that_exits_zero_with_a_measured_deviation_leaves_the_change_set_failed(
    executor_world: ExecutorWorld,
) -> None:
    fs = executor_world.root / "fs"
    (fs / "etc").mkdir(parents=True)
    (fs / "etc" / "group").write_text("clamav:x:110:\n")
    executor_world.executor.monitor = executor_module.Monitor(root=fs)
    executor_world.paths.setup_marker.write_text("")
    (executor_world.paths.active / "ENABLE_CLAMAV").write_text("0")
    (executor_world.paths.active / "ENABLE_CLAMAV").chmod(0o644)

    class StrayWrappers:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def run(self, name: str) -> object:
            self.calls.append(name)
            (fs / "etc" / "postfix").mkdir(exist_ok=True)
            (fs / "etc" / "postfix" / "main.cf").write_text("mydestination =\n")
            return executor_module.WrapperRun(0, "")

    wrappers = StrayWrappers()
    executor_world.executor.wrappers = wrappers
    volume = ManagedVolume(
        executor_world.paths.managed_dir, tuple(f"{START_VALUE_DIR}/{name}" for name in MANAGED_START_VARIABLES)
    )
    confirmed = VersionResult(version="17.0.0", confirmed=True)
    real = executor_start.ExecutorAdapterV17(volume, version=lambda: confirmed, link=executor_world.link)
    adapter = _ExecutorWrites(SimulatedDmsAdapter(), real)
    adapter.state.start_values["ENABLE_CLAMAV"] = "0"
    prepared = build_world(adapter, WorldOptions())
    prepared.initialize()
    change_set, _plan, confirmation = stage_and_review(prepared, {"services.clamav.enabled": True})

    outcome = prepared.engine.apply(ADMIN, change_set, confirmation)

    assert outcome.status == STATUS_FAILED
    [step] = outcome.steps
    assert step.status == "failed"
    assert "deviations: unexpected change of /etc/postfix/main.cf" in (step.message or "")
    assert wrappers.calls == ["clamav-on", "clamav-off"]
    assert (executor_world.paths.active / "ENABLE_CLAMAV").read_text() == "0"
    assert generations(prepared, change_set) == []
