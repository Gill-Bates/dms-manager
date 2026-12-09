#!/usr/bin/env python3
#
# tools/spike/single-image/overlay/tests/test_overlay_apply_path.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Unit checks of the Spike_Overlay apply path (Requirements 5.1, 5.2, 9.6): evidence class unit.
The adapter derivation talks to the real executor code over a real Unix socket; supervisord, the wrappers and the
watched file system are replaced. The gate script proves the same path against the real image.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_overlay_lifecycle import SPIKE_ROOT, World, _load, check, check_equal, executor_module, spike_start

from app.adapters import registry
from app.adapters.base import (
    ApplyGrant,
    FunctionalError,
    OperationCall,
    TechnicalError,
)
from app.adapters.contract import (
    OperationStatus,
    ResetMarker,
    RestoreStartSettingsParams,
    Role,
    StartWriteState,
    VersionResult,
    WriteStartSettingsParams,
)
from app.adapters.v17.start_operations import APPLY_CHANGE_SET
from app.adapters.v17.start_set import MANAGED_START_VARIABLES, START_VALUE_DIR
from app.config.volume import ManagedVolume
from app.db.sqlite.repositories import GenerationTarget
from app.schemas.domain import Adoption
from app.services.actual_state import ObservationState, Observed
from app.settings.registry import KEY_MESSAGE_SIZE_LIMIT

adoption = _load("spike_overlay_start_adoption", SPIKE_ROOT / "overlay" / "app" / "services" / "start_adoption.py")

CLAMAV = "services.clamav.enabled"
CLAMAV_FILE = "ENABLE_CLAMAV"
SIZE_FILE = "POSTFIX_MESSAGE_SIZE_LIMIT"
START_FILES = tuple(f"{START_VALUE_DIR}/{name}" for name in MANAGED_START_VARIABLES)
SECOND_CALL = 2
CONFIRMED = VersionResult(version="17.0.0", confirmed=True)
ANTIVIRUS = "etc/rspamd/local.d/antivirus.conf"
BASE = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
RUNNING = "mailserver   RUNNING   pid 42, uptime 0:00:05\n"
CLAMAV_ON_PROGRAMS = (
    "clamav                           RUNNING   pid 9, uptime 0:00:02\n"
    "rspamd                           RUNNING   pid 8, uptime 0:01:00\n"
)


class StubWrappers:
    """The executor never starts a real wrapper in these tests."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def run(self, name: str) -> Any:
        self.calls.append(name)
        return executor_module.WrapperRun(0, "")


class Rig:
    """A world with a real executor, the volume of its managed directory and the spike operations on top."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.fs = world.root / "fs"
        (self.fs / "etc").mkdir(parents=True)
        (self.fs / "etc" / "group").write_text("clamav:x:110:\n")
        self.wrappers = StubWrappers()
        world.executor.wrappers = self.wrappers
        world.executor.monitor = executor_module.Monitor(root=self.fs)
        for name, text in (("ENABLE_CLAMAV", "0"), ("POSTFIX_MESSAGE_SIZE_LIMIT", "20000000")):
            (world.paths.active / name).write_text(text)
            (world.paths.active / name).chmod(0o644)
        self.volume = ManagedVolume(world.paths.managed_dir, START_FILES)
        self.operations = spike_start.SpikeStartSettingsOperations(self.volume, link=world.link)

    def active(self, name: str) -> str | None:
        path = self.world.paths.active / name
        return path.read_text() if path.exists() else None

    def staged(self) -> list[str]:
        return sorted(path.name for path in self.world.link.staging_dir.iterdir())

    def write(self, settings: dict[str, Any], before: dict[str, str | None]) -> Any:
        params = WriteStartSettingsParams(settings=settings, expected_before=before, order=list(settings))
        return self.operations.write(params)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    world = World(tmp_path)
    world.serve()
    try:
        yield Rig(world)
    finally:
        world.stop()


# --- write path (task 13.1) ---------------------------------------------------------------------------------


def test_the_write_stages_the_value_and_the_executor_activates_it(rig: Rig) -> None:
    seen: dict[str, Any] = {}

    def snapshot() -> None:
        seen["active"] = rig.active(SIZE_FILE)
        seen["staged"] = rig.staged()

    rig.world.executor.after_read = snapshot

    result = rig.write({KEY_MESSAGE_SIZE_LIMIT: 5_000_000}, {KEY_MESSAGE_SIZE_LIMIT: "20000000"})

    # Until the executor has read the staged file, the active file still holds the old text.
    check_equal(seen, {"active": "20000000", "staged": [SIZE_FILE]})
    check_equal(rig.active(SIZE_FILE), "5000000")
    check_equal((result.state, result.written, result.removed), (StartWriteState.APPLIED, [KEY_MESSAGE_SIZE_LIMIT], []))


def test_the_manager_cannot_create_a_file_in_the_active_directory(rig: Rig) -> None:
    rig.world.executor.after_read = lambda: check_equal(rig.active(CLAMAV_FILE), "0")

    rig.write({CLAMAV: True}, {CLAMAV: "0"})

    check_equal(rig.active(CLAMAV_FILE), "1")
    check_equal(rig.wrappers.calls, [])


def test_the_write_is_refused_when_the_active_file_changed_after_the_plan(rig: Rig) -> None:
    (rig.world.paths.active / SIZE_FILE).write_text("30000000")
    (rig.world.paths.active / SIZE_FILE).chmod(0o644)

    with pytest.raises(FunctionalError, match="differs from the state observed before"):
        rig.write({KEY_MESSAGE_SIZE_LIMIT: 5_000_000}, {KEY_MESSAGE_SIZE_LIMIT: "20000000"})

    check_equal(rig.staged(), [])
    check_equal(rig.active(SIZE_FILE), "30000000")


def test_a_reset_is_refused_without_staging_anything(rig: Rig) -> None:
    with pytest.raises(FunctionalError, match="cannot be reset"):
        rig.write({CLAMAV: ResetMarker(reset=True)}, {CLAMAV: "0"})

    check_equal(rig.staged(), [])


def test_a_refusal_of_the_executor_fails_the_write_and_puts_the_earlier_key_back(rig: Rig) -> None:
    calls: list[int] = []

    def refuse_second() -> None:
        calls.append(1)
        if len(calls) == SECOND_CALL:
            message = "refused by the test"
            raise executor_module.RefusedError(message)

    rig.world.executor.after_read = refuse_second

    with pytest.raises(TechnicalError) as caught:
        rig.write(
            {KEY_MESSAGE_SIZE_LIMIT: 5_000_000, CLAMAV: True},
            {KEY_MESSAGE_SIZE_LIMIT: "20000000", CLAMAV: "0"},
        )

    check_equal(caught.value.data.state, StartWriteState.ROLLED_BACK)
    check_equal(rig.active(SIZE_FILE), "20000000")
    check_equal(rig.active(CLAMAV_FILE), "0")


def test_a_failed_write_is_a_failed_operation_of_the_adapter_not_a_success(rig: Rig) -> None:
    rig.world.executor.allowed_uids = frozenset()
    adapter = spike_start.SpikeAdapterV17(rig.volume, version=lambda: CONFIRMED, link=rig.world.link)
    call = OperationCall(
        operation="write-start-settings",
        parameters={"settings": {CLAMAV: True}, "expected_before": {CLAMAV: "0"}, "order": [CLAMAV]},
        role=Role.ADMINISTRATOR,
        grant=ApplyGrant(change_set_id=1, plan_id="plan-1"),
    )

    result = adapter.run_operation(call)

    check(result.status is not OperationStatus.SUCCEEDED, f"a refused write ended as {result.status}")
    check_equal(rig.active(CLAMAV_FILE), "0")


def test_restore_activates_the_text_each_file_had_before_the_change_set(rig: Rig) -> None:
    token = APPLY_CHANGE_SET.set(7)
    try:
        rig.write({KEY_MESSAGE_SIZE_LIMIT: 5_000_000}, {KEY_MESSAGE_SIZE_LIMIT: "20000000"})
        result = rig.operations.restore(RestoreStartSettingsParams(keys=[KEY_MESSAGE_SIZE_LIMIT]))
    finally:
        APPLY_CHANGE_SET.reset(token)

    check_equal(result.rolled_back, [KEY_MESSAGE_SIZE_LIMIT])
    check_equal(rig.active(SIZE_FILE), "20000000")


def test_restore_without_a_journal_entry_is_unclear_and_changes_nothing(rig: Rig) -> None:
    token = APPLY_CHANGE_SET.set(8)
    try:
        with pytest.raises(FunctionalError) as caught:
            rig.operations.restore(RestoreStartSettingsParams(keys=[KEY_MESSAGE_SIZE_LIMIT]))
    finally:
        APPLY_CHANGE_SET.reset(token)

    check_equal(caught.value.data.unclear, [KEY_MESSAGE_SIZE_LIMIT])
    check_equal(rig.staged(), [])


def test_the_spike_adapter_is_registered_for_the_exact_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(registry.REAL_ADAPTERS, "17.0.0", registry.REAL_ADAPTERS["17.0.0"])
    spike_start.register_spike_adapter()

    spec = registry.REAL_ADAPTERS["17.0.0"]
    adapter = spec.create(ManagedVolume(Path("/nonexistent"), START_FILES), version=lambda: CONFIRMED, probe=None)

    check(isinstance(adapter, spike_start.SpikeAdapterV17), f"the registered adapter is {type(adapter).__name__}")


# --- running observation (task 13.2) ------------------------------------------------------------------------


def _clamav_on(rig: Rig) -> None:
    rig.world.supervisor.state = RUNNING
    rig.fs.joinpath("etc/rspamd/local.d").mkdir(parents=True)
    (rig.fs / ANTIVIRUS).write_text("enabled = true;\n")
    (rig.fs / "etc/amavis/conf.d").mkdir(parents=True)
    (rig.fs / "etc/amavis/conf.d/61-dms_auto_generated").write_text("use strict;\n1;  # ensure a defined return\n")
    (rig.fs / "etc/cron.d").mkdir(parents=True)
    (rig.fs / "etc/cron.d/clamav-freshclam").write_text("17 1 * * * clamav freshclam\n")
    (rig.fs / "etc/logrotate.d").mkdir(parents=True)
    (rig.fs / "etc/logrotate.d/clamav-daemon").write_text("{}\n")
    (rig.fs / "etc/group").write_text("clamav:x:110:_rspamd\n")
    original = rig.world.supervisor.status
    rig.world.supervisor.status = lambda program=None: (
        original(program) + (CLAMAV_ON_PROGRAMS if program is None else "")
    )


def test_the_clamav_reading_is_known_only_with_a_confirmed_target_state(rig: Rig) -> None:
    [unknown] = rig.operations.running([CLAMAV])
    check_equal((unknown.state, unknown.value), ("unknown", None))

    _clamav_on(rig)
    [known] = rig.operations.running([CLAMAV])

    check_equal((known.state, known.value, known.source), ("known", True, "executor"))
    check(known.started_at is not None and known.observed_at is not None and known.started_at <= known.observed_at)


def test_an_unreachable_executor_gives_an_unknown_reading_not_an_error(rig: Rig) -> None:
    rig.world.stop()

    [reading] = rig.operations.running([CLAMAV])

    check_equal((reading.state, reading.value), ("unknown", None))


def test_the_message_size_reading_comes_from_the_executor_observation(rig: Rig) -> None:
    now = datetime.now(UTC)
    rig.world.executor.observe_size = lambda: executor_module.RunningObservation(
        KEY_MESSAGE_SIZE_LIMIT, "known", 52_428_800, now, now, "ehlo_size"
    )

    [reading] = rig.operations.running([KEY_MESSAGE_SIZE_LIMIT])

    check_equal((reading.state, reading.value, reading.source), ("known", 52_428_800, "executor"))


# --- adoption state (task 13.2) -----------------------------------------------------------------------------


def _contract(key: str, observation: str = "executor") -> Any:
    return adoption.ObservationContract(observation, None, False if key == CLAMAV else 10_240_000)


def _adopt(key: str, target: Any, observation: Any | None, *, contract: Any | None = None, now_after: int = 5) -> Any:
    generation = adoption.Generation(
        key, 1, BASE, GenerationTarget(present=True, value=target, value_source="user_override")
    )
    written = Observed(ObservationState.KNOWN, target)
    observations = {key: [] if observation is None else [observation]}
    views = adoption.evaluate_adoption(
        {key: generation},
        {key: written},
        observations,
        {key: contract or _contract(key)},
        now=BASE + timedelta(seconds=now_after),
    )
    return views[key]


def _seen(value: Any, *, state: str = "known") -> Any:
    return adoption.Observation(state, value, BASE + timedelta(seconds=2), BASE + timedelta(seconds=3))


def test_a_confirming_observation_makes_the_runtime_key_effective_without_a_recreate_step() -> None:
    view = _adopt(CLAMAV, True, _seen(True))

    check_equal(view.state, Adoption.EFFECTIVE)
    check(view.operator_step is None, "an effective runtime key carries a step")


@pytest.mark.parametrize(
    ("observation", "contract"),
    [
        (None, None),
        (_seen(None, state="unknown"), None),
        (_seen(False), None),
        (None, _contract(CLAMAV, "unreadable")),
        (None, _contract(CLAMAV, "none")),
    ],
    ids=["no observation", "unknown reading", "other value", "unreadable executor", "no observation contract"],
)
def test_without_a_confirmation_the_runtime_key_stays_unconfirmed_and_asks_for_no_recreate(
    observation: Any, contract: Any
) -> None:
    view = _adopt(CLAMAV, True, observation, contract=contract)

    check_equal(view.state, Adoption.APPLIED_UNVERIFIED)
    check(view.operator_step is None, "a runtime key shows a recreate step")


def test_an_observation_older_than_the_write_does_not_confirm() -> None:
    stale = adoption.Observation("known", True, BASE - timedelta(seconds=9), BASE - timedelta(seconds=8))

    check_equal(_adopt(CLAMAV, True, stale).state, Adoption.APPLIED_UNVERIFIED)


def test_a_key_without_a_runtime_handler_keeps_its_recreate_step() -> None:
    view = _adopt(KEY_MESSAGE_SIZE_LIMIT, 52_428_800, _seen(10_240_000))

    check_equal(view.state, Adoption.RECREATE_PENDING)
    check(view.operator_step is not None, "the original behaviour for other keys changed")
