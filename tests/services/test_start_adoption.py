#!/usr/bin/env python3
#
# tests/services/test_start_adoption.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Adoption evaluation: Property 6 on the pure function, then the service on the simulated adapter.

The simulated adapter proves the logic only. It is no evidence of what a real DMS does after a restart or
a recreation.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.adapters.base import OperationCall, OperationResult
from app.adapters.simulated import SimulatedDmsAdapter
from app.db.sqlite.repositories import AuditLogRepository, GenerationTarget, StartGenerationRepository
from app.schemas.domain import Adoption, ObservationState
from app.services import start_adoption
from app.services.actual_state import Observed
from app.services.ports import Actor, PermissionDeniedError
from app.services.staging import PERMISSION_APPLY, PERMISSION_VIEW
from app.services.start_adoption import (
    AUDIT_RECREATE_REPORTED,
    MEASUREMENT_INTERVAL,
    NOTE_PENDING,
    NOTE_REPORTED,
    NOTE_UNCONFIRMED,
    AdoptionDependencies,
    AdoptionOptions,
    Generation,
    Observation,
    ObservationContract,
    StartAdoptionService,
    evaluate_adoption,
)
from app.settings.registry import KEY_MAILBOX_SIZE_LIMIT, KEY_MESSAGE_SIZE_LIMIT, default_registry
from tests.apply.support import World, WorldOptions, build_world
from tests.services.doubles import ADMIN, ScriptedPermissions


@pytest.fixture(autouse=True, scope="module")
def _size_keys_wait_for_a_recreation() -> Iterator[None]:
    """The size keys are the stand-in for a start value that still needs the operator step (no runtime handler)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(start_adoption, "RUNTIME_HANDLER_KEYS", start_adoption.RUNTIME_HANDLER_KEYS - {SIZE, MAILBOX})
        yield


EXAMPLES = settings(max_examples=150, deadline=None)
BASE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
SIZE = KEY_MESSAGE_SIZE_LIMIT
MAILBOX = KEY_MAILBOX_SIZE_LIMIT
DEFAULT_SIZE = 10_240_000
OTHER_VALUE = 7
CALLS_AFTER_FAILURE = 2
CONTRACTS = {
    SIZE: ObservationContract("ehlo_size", "the SMTP greeting", DEFAULT_SIZE, frozenset({0})),
    MAILBOX: ObservationContract("none", None, 0),
}


def at(seconds: float) -> datetime:
    return BASE + timedelta(seconds=seconds)


@dataclass(frozen=True)
class KeyCase:
    generation: Generation
    written: Observed | None
    observations: tuple[Observation, ...]


def expected_of(case: KeyCase, contract: ObservationContract) -> Any:
    target = case.generation.target
    return target.value if target.present else contract.default


@st.composite
def observations_of(draw: st.DrawFn) -> Observation:
    state = draw(st.sampled_from(["known", "known", "unknown", "not_observable"]))
    started = draw(st.integers(-20, 60))
    observed = started + draw(st.integers(0, 5))
    value = draw(st.sampled_from([0, 1_000_000, DEFAULT_SIZE, 52_428_800])) if state == "known" else None
    return Observation(state, value, at(started), at(observed))


@st.composite
def key_cases(draw: st.DrawFn, key: str) -> KeyCase:
    present = draw(st.booleans())
    value = draw(st.sampled_from([0, 1_000_000, DEFAULT_SIZE, 52_428_800])) if present else None
    source = "never_set" if not present else "user_override"
    generation = Generation(
        key, draw(st.integers(1, 50)), at(draw(st.integers(0, 30))), GenerationTarget(present, value, source)
    )
    match draw(st.sampled_from(["matches", "matches", "differs", "unknown", "missing"])):
        case "matches":
            written: Observed | None = Observed(ObservationState.KNOWN, value, present=present)
        case "differs":
            written = Observed(ObservationState.KNOWN, OTHER_VALUE, present=True)
        case "unknown":
            written = Observed(ObservationState.UNKNOWN)
        case _:
            written = None
    return KeyCase(generation, written, tuple(draw(st.lists(observations_of(), max_size=4))))


def evaluate(cases: dict[str, KeyCase], now: datetime) -> dict[str, Any]:
    return evaluate_adoption(
        {key: case.generation for key, case in cases.items()},
        {key: case.written for key, case in cases.items() if case.written is not None},
        {key: case.observations for key, case in cases.items()},
        CONTRACTS,
        now=now,
    )


def evidence_exists(case: KeyCase, contract: ObservationContract, now: datetime) -> bool:
    timed = [o for o in case.observations if o.observed_at is not None]
    if not timed:
        return False
    newest = max(timed, key=lambda o: o.observed_at)
    expected = expected_of(case, contract)
    return (
        newest.state == "known"
        and newest.started_at > case.generation.written_at
        and newest.observed_at > newest.started_at
        and now - newest.observed_at <= MEASUREMENT_INTERVAL
        and newest.value == expected
        and type(newest.value) is type(expected)
        and expected not in contract.unobservable
    )


@EXAMPLES
@given(size=key_cases(SIZE), mailbox=key_cases(MAILBOX), later=st.integers(0, 120))
def test_property_6_an_adoption_state_needs_an_observation_and_never_assumes_a_recreation(
    size: KeyCase, mailbox: KeyCase, later: int
) -> None:
    cases = {SIZE: size, MAILBOX: mailbox}
    now = at(later)
    views = evaluate(cases, now)

    assert set(views) == set(cases)
    for key, case in cases.items():
        view = views[key]
        matches = case.written is not None and case.written.known
        if matches:
            target = case.generation.target
            matches = (
                (not case.written.present)
                if not target.present
                else case.written.present
                and (case.written.value == target.value and type(case.written.value) is type(target.value))
            )
        if not matches:
            assert view is None
            continue
        assert view is not None
        assert view.written_at == case.generation.written_at
        assert "recreated" not in view.note.lower()
        if view.operator_step is not None:
            assert "recreated" not in view.operator_step.note.lower()
        if CONTRACTS[key].observation == "none":
            assert view.state is Adoption.APPLIED_UNVERIFIED
            assert view.note.startswith(NOTE_UNCONFIRMED)
        elif view.state is Adoption.EFFECTIVE:
            assert evidence_exists(case, CONTRACTS[key], now)
            assert view.operator_step is None
            assert view.observed_at is not None
        else:
            assert not evidence_exists(case, CONTRACTS[key], now)
            assert view.operator_step is not None


@EXAMPLES
@given(size=key_cases(SIZE), mailbox=key_cases(MAILBOX), other=key_cases(MAILBOX), later=st.integers(0, 120))
def test_property_6_a_key_does_not_depend_on_another_key(
    size: KeyCase, mailbox: KeyCase, other: KeyCase, later: int
) -> None:
    now = at(later)
    alone = evaluate({SIZE: size}, now)[SIZE]
    together = evaluate({SIZE: size, MAILBOX: other}, now)[SIZE]
    assert alone == together
    assert evaluate({SIZE: size, MAILBOX: mailbox}, now)[SIZE] == alone


@EXAMPLES
@given(case=key_cases(SIZE), later=st.integers(0, 120), data=st.data())
def test_property_6_noise_never_turns_pending_into_another_state(
    case: KeyCase, later: int, data: st.DataObject
) -> None:
    now = at(later)
    base = evaluate({SIZE: case}, now)[SIZE]
    if base is None or base.state is not Adoption.RECREATE_PENDING:
        return
    written_at = case.generation.written_at
    expected = expected_of(case, CONTRACTS[SIZE])
    noise = data.draw(
        st.sampled_from(
            [
                Observation("known", expected, written_at - timedelta(seconds=2), written_at - timedelta(seconds=1)),
                Observation("known", expected, written_at, written_at + timedelta(seconds=1)),
                Observation("unknown", None, at(later - 1), at(later)),
                Observation("not_observable", None, None, None),
                Observation("known", expected, at(later - 90), at(later - 80)),
            ]
        )
    )
    # A fresh Known observation before the write cannot be the newest evidence either, so it joins the noise.
    noisy = KeyCase(case.generation, case.written, (*case.observations, noise))
    assert evaluate({SIZE: noisy}, now)[SIZE].state is Adoption.RECREATE_PENDING


def case_with(value: int, observations: tuple[Observation, ...], written_at: float = 10) -> KeyCase:
    generation = Generation(SIZE, 1, at(written_at), GenerationTarget(True, value, "user_override"))
    return KeyCase(generation, Observed(ObservationState.KNOWN, value), observations)


def test_a_value_of_zero_is_never_effective_from_a_missing_number() -> None:
    # DMS announces a bare SIZE for 0; the reader maps that to Unknown, so no observation can prove it.
    unknown = Observation("unknown", None, at(20), at(21))
    view = evaluate({SIZE: case_with(0, (unknown,))}, at(25))[SIZE]
    assert view is not None
    assert view.state is Adoption.APPLIED_UNVERIFIED
    assert view.note.startswith(NOTE_UNCONFIRMED)
    assert view.operator_step is not None
    zero = Observation("known", 0, at(20), at(21))
    assert evaluate({SIZE: case_with(0, (zero,))}, at(25))[SIZE].state is Adoption.APPLIED_UNVERIFIED


def test_a_known_observation_after_the_write_is_effective_and_names_what_it_covers() -> None:
    known = Observation("known", 52_428_800, at(20), at(21))
    view = evaluate({SIZE: case_with(52_428_800, (known,))}, at(25))[SIZE]
    assert view is not None
    assert (view.state, view.covers, view.observed_at, view.operator_step) == (
        Adoption.EFFECTIVE,
        "the SMTP greeting",
        at(21),
        None,
    )


@pytest.mark.parametrize(
    "observation",
    [
        Observation("known", 52_428_800, at(5), at(11)),
        Observation("known", 52_428_800, at(10), at(11)),
        Observation("known", 52_428_800, at(20), at(20)),
        Observation("known", 52_428_800, at(20), at(21)),
    ],
    ids=["began-before-the-write", "began-at-the-write", "no-later-observed-at", "expired"],
)
def test_an_observation_that_is_old_or_began_too_early_is_no_evidence(observation: Observation) -> None:
    now = at(100) if observation.observed_at == at(21) else at(25)
    view = evaluate({SIZE: case_with(52_428_800, (observation,))}, now)[SIZE]
    assert view is not None
    assert view.state is Adoption.RECREATE_PENDING


def test_a_later_unknown_observation_removes_the_earlier_known_evidence() -> None:
    known = Observation("known", 52_428_800, at(20), at(21))
    failed = Observation("unknown", None, at(30), at(31))
    view = evaluate({SIZE: case_with(52_428_800, (known, failed))}, at(35))[SIZE]
    assert view is not None
    assert view.state is Adoption.RECREATE_PENDING


def test_a_reset_is_compared_with_the_registry_default() -> None:
    generation = Generation(SIZE, 1, at(10), GenerationTarget(False, None, "never_set"))
    written = Observed(ObservationState.KNOWN, None, present=False)
    default = Observation("known", DEFAULT_SIZE, at(20), at(21))
    other = Observation("known", 52_428_800, at(20), at(21))

    def state(observation: Observation) -> Adoption:
        views = evaluate_adoption({SIZE: generation}, {SIZE: written}, {SIZE: (observation,)}, CONTRACTS, now=at(25))
        assert views[SIZE] is not None
        return views[SIZE].state

    assert state(default) is Adoption.EFFECTIVE
    assert state(other) is Adoption.RECREATE_PENDING


# --- the service ---------------------------------------------------------------------------------------------


class Clock:
    """Real time plus an offset: the simulated adapter stamps its measurements with the real clock."""

    def __init__(self) -> None:
        self.offset = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset

    def advance(self, delta: timedelta) -> None:
        self.offset += delta


class CountingAdapter:
    """Counts the operations that reach the adapter; everything else is the simulated adapter."""

    def __init__(self, inner: SimulatedDmsAdapter) -> None:
        self.inner = inner
        self.calls: list[str] = []
        self.fail_running = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def run_operation(self, call: OperationCall) -> OperationResult:
        self.calls.append(call.operation)
        if self.fail_running and call.operation == "read-running-settings":
            message = "probe failed"
            raise OSError(message)
        return self.inner.run_operation(call)


@dataclass
class Rig:
    world: World
    adapter: CountingAdapter
    service: StartAdoptionService
    clock: Clock
    writing: list[bool]


def build_rig(permissions: ScriptedPermissions | None = None, interval: timedelta = MEASUREMENT_INTERVAL) -> Rig:
    inner = SimulatedDmsAdapter()
    adapter = CountingAdapter(inner)
    world = build_world(inner, WorldOptions())
    world.initialize()
    clock = Clock()
    world.clock.now = clock() - timedelta(seconds=5)
    writing = [False]
    dependencies = AdoptionDependencies(
        database=world.database,
        registry=default_registry(),
        adapter=adapter,
        permissions=permissions or world.dependencies.permissions,
        audit=world.dependencies.audit,
        writing=lambda: writing[0],
    )
    service = StartAdoptionService(dependencies, AdoptionOptions(clock=clock, interval=interval))
    return Rig(world, adapter, service, clock, writing)


NEW_SIZE = 52_428_800


def apply_size(rig: Rig, value: int = NEW_SIZE) -> int:
    change_set = rig.world.stage({SIZE: value})
    _, confirmation = rig.world.review(change_set, risk=True)
    outcome = rig.world.engine.apply(ADMIN, change_set, confirmation)
    assert outcome.status == "succeeded"
    return change_set


def test_restart_leaves_the_state_pending_and_recreate_makes_it_effective() -> None:
    rig = build_rig(interval=timedelta())
    apply_size(rig)
    rig.clock.advance(timedelta(seconds=1))

    pending = rig.service.summary(ADMIN).settings[SIZE]
    assert pending is not None
    assert pending.state is Adoption.RECREATE_PENDING
    assert pending.operator_step is not None
    assert pending.operator_step.working_directory == "docker/"

    rig.adapter.inner.restart()
    assert rig.service.summary(ADMIN).settings[SIZE].state is Adoption.RECREATE_PENDING

    rig.adapter.inner.recreate()
    summary = rig.service.summary(ADMIN)
    effective = summary.settings[SIZE]
    assert effective is not None
    assert effective.state is Adoption.EFFECTIVE
    assert effective.operator_step is None
    assert summary.operator_step is None
    assert summary.recreate_evidence is None


def test_a_limit_of_zero_stays_unconfirmed_even_after_a_recreate() -> None:
    rig = build_rig()
    apply_size(rig, 0)
    rig.adapter.inner.recreate()
    rig.clock.advance(timedelta(seconds=1))
    view = rig.service.summary(ADMIN).settings[SIZE]
    assert view is not None
    assert view.state is Adoption.APPLIED_UNVERIFIED
    assert view.note.startswith(NOTE_UNCONFIRMED)


def test_a_key_without_a_running_value_is_unconfirmed_with_the_operator_step() -> None:
    rig = build_rig()
    change_set = rig.world.stage({MAILBOX: 2_000_000_000})
    _, confirmation = rig.world.review(change_set, risk=True)
    assert rig.world.engine.apply(ADMIN, change_set, confirmation).status == "succeeded"
    rig.clock.advance(timedelta(seconds=1))
    view = rig.service.summary(ADMIN).settings[MAILBOX]
    assert view is not None
    assert view.state is Adoption.APPLIED_UNVERIFIED
    assert view.operator_step is not None
    assert "after" in view.operator_step.note
    assert view.operator_step.note.endswith("shows no value for this setting.")


def test_a_changed_stored_value_gives_no_state_and_is_listed_as_differing() -> None:
    rig = build_rig()
    apply_size(rig)
    rig.adapter.inner.state.start_values["POSTFIX_MESSAGE_SIZE_LIMIT"] = "1"
    summary = rig.service.summary(ADMIN)
    assert summary.settings[SIZE] is None
    assert summary.differing == [SIZE]


def test_one_measurement_per_interval_is_shared_and_a_failed_one_drops_the_evidence() -> None:
    rig = build_rig()
    apply_size(rig)
    rig.adapter.inner.recreate()
    rig.clock.advance(timedelta(seconds=1))
    assert rig.service.summary(ADMIN).settings[SIZE].state is Adoption.EFFECTIVE
    rig.service.summary(ADMIN)
    rig.clock.advance(MEASUREMENT_INTERVAL - timedelta(seconds=2))
    rig.service.summary(ADMIN)
    assert rig.adapter.calls.count("read-running-settings") == 1

    rig.adapter.fail_running = True
    rig.clock.advance(timedelta(seconds=2))
    failed = rig.service.summary(ADMIN).settings[SIZE]
    assert failed.state is Adoption.APPLIED_UNVERIFIED
    assert failed.note != NOTE_PENDING
    assert failed.operator_step is not None
    assert "could not be read" in failed.operator_step.note
    assert rig.adapter.calls.count("read-running-settings") == CALLS_AFTER_FAILURE


def test_a_new_generation_discards_the_cached_measurement() -> None:
    rig = build_rig()
    apply_size(rig)
    rig.adapter.inner.recreate()
    rig.clock.advance(timedelta(seconds=1))
    assert rig.service.summary(ADMIN).settings[SIZE].state is Adoption.EFFECTIVE

    rig.world.clock.now = rig.clock()
    apply_size(rig, 20_000_000)
    rig.clock.advance(timedelta(seconds=1))
    assert rig.service.summary(ADMIN).settings[SIZE].state is Adoption.RECREATE_PENDING
    assert rig.adapter.calls.count("read-running-settings") == CALLS_AFTER_FAILURE


def test_while_a_start_write_runs_the_summary_reports_writing_without_a_step_or_a_read() -> None:
    rig = build_rig()
    apply_size(rig)
    rig.adapter.calls.clear()
    rig.writing[0] = True
    summary = rig.service.summary(ADMIN)
    assert summary.writing is True
    assert summary.operator_step is None
    assert summary.settings == {}
    assert rig.adapter.calls == []


def test_a_denied_actor_triggers_no_read_and_no_audit_entry() -> None:
    nobody = Actor("nobody")
    rig = build_rig(ScriptedPermissions())
    apply_size(rig)
    rig.adapter.calls.clear()
    with pytest.raises(PermissionDeniedError) as view_denied:
        rig.service.summary(nobody)
    assert view_denied.value.permission == PERMISSION_VIEW
    with pytest.raises(PermissionDeniedError) as report_denied:
        rig.service.report_recreated(Actor("viewer"))
    assert report_denied.value.permission == PERMISSION_APPLY
    assert rig.adapter.calls == []
    assert AuditLogRepository(rig.world.database).query(action=AUDIT_RECREATE_REPORTED) == []


def test_the_operator_report_writes_one_audit_entry_and_changes_no_state() -> None:
    rig = build_rig()
    apply_size(rig)
    rig.clock.advance(timedelta(seconds=1))
    before = rig.service.summary(ADMIN)
    assert before.reported_recreate is None
    generations_before = StartGenerationRepository(rig.world.database).latest_per_key()
    stored_before = dict(rig.adapter.inner.state.start_values)

    reported = rig.service.report_recreated(ADMIN)

    rows = AuditLogRepository(rig.world.database).query(action=AUDIT_RECREATE_REPORTED)
    assert [(row["actor"], row["result"]) for row in rows] == [("admin", "reported")]
    assert reported.note == NOTE_REPORTED
    after = rig.service.summary(ADMIN)
    assert after.reported_recreate is not None
    assert after.reported_recreate.actor == "admin"
    assert after.settings == before.settings
    assert after.recreate_evidence is None
    assert StartGenerationRepository(rig.world.database).latest_per_key() == generations_before
    assert rig.adapter.inner.state.start_values == stored_before
    assert rig.adapter.inner.state.running[SIZE] != NEW_SIZE


CLAMAV = "services.clamav.enabled"


def _runtime_view(observation: Observation | None, *, contract: ObservationContract | None = None) -> Any:
    target = GenerationTarget(present=True, value=True, value_source="user_override")
    generation = Generation(CLAMAV, 1, BASE, target)
    views = evaluate_adoption(
        {CLAMAV: generation},
        {CLAMAV: Observed(ObservationState.KNOWN, True)},
        {CLAMAV: [] if observation is None else [observation]},
        {CLAMAV: contract or ObservationContract("executor", None, False)},
        now=at(5),
    )
    return views[CLAMAV]


def test_a_confirming_observation_makes_a_runtime_key_effective_without_a_recreate_step() -> None:
    view = _runtime_view(Observation("known", True, at(2), at(3)))
    assert view.state is Adoption.EFFECTIVE
    assert view.operator_step is None


@pytest.mark.parametrize(
    ("observation", "contract"),
    [
        (None, None),
        (Observation("unknown", None, at(2), at(3)), None),
        (Observation("known", False, at(2), at(3)), None),
        (Observation("known", True, at(-9), at(-8)), None),
        (None, ObservationContract("unreadable", None, False)),
        (None, ObservationContract("none", None, False)),
    ],
    ids=["no observation", "unknown reading", "other value", "older than the write", "unreadable", "no contract"],
)
def test_without_a_confirmation_a_runtime_key_stays_unconfirmed_and_asks_for_no_recreate(
    observation: Observation | None, contract: ObservationContract | None
) -> None:
    view = _runtime_view(observation, contract=contract)
    assert view.state is Adoption.APPLIED_UNVERIFIED
    assert view.operator_step is None
