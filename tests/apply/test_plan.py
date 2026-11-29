#!/usr/bin/env python3
#
# tests/apply/test_plan.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Execution plan: Property 7 (determinism) and the fixed order of operations (Requirement 43.6, 43.7, 45.3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.apply.model import ApplyError
from app.apply.plan import PlanInputs, build_plan
from app.db.sqlite.repositories import Record
from app.schemas.domain import ObservationState
from app.services.actual_state import ActualState, Observed
from app.services.staging import content_digest
from app.settings.registry import ApplyClass, default_registry
from tests.apply.support import PHRASE, build_world
from tests.services.doubles import ADMIN
from tests.strategies import keys_for, values_for

EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
QUOTA_FOR_NEW_MAILBOX = 5
REGISTRY = default_registry()
READ_AT = datetime(2026, 11, 28, tzinfo=UTC)
ADAPTER_STATE = {"simulated": True, "version": "unbekannt", "writes_allowed": True, "capabilities": {}}
PLANNABLE = [
    d
    for d in REGISTRY.definitions
    if not d.sensitive and not d.key.startswith("domain.") and d.key != "dkim.signing.engine"
]


def record(key: str, value: object) -> Record:
    return {"id": 0, "logical_key": key, "new_value": value, "old_value": None, "apply_class": ""}


def inputs(items: list[Record], actual: ActualState | None = None) -> PlanInputs:
    return PlanInputs(
        change_set_id=1,
        base_revision=1,
        content_digest=content_digest(1, items),
        items=items,
        registry=REGISTRY,
        actual=actual or ActualState(READ_AT, {}, simulated=True),
        desired_values={},
        adapter_state=ADAPTER_STATE,
        simulated=True,
    )


@st.composite
def staged_items(draw: st.DrawFn) -> list[Record]:
    """Distinct valid items of one Apply class: a runtime-only or a recreate-only Change_Set."""
    recreate = draw(st.booleans())
    classes = {ApplyClass.CONTAINER_RECREATE} if recreate else {ApplyClass.RUNTIME_CHANGE}
    definitions = [d for d in PLANNABLE if d.apply_class in classes]
    picked: dict[str, object] = {}
    for definition in draw(st.lists(st.sampled_from(definitions), min_size=1, max_size=6)):
        picked[draw(keys_for(definition))] = draw(values_for(definition))
    return [record(key, value) for key, value in picked.items()]


# ---------------------------------------------------------------------------------------------
# Property 7: Determinismus des Ausführungsplans
# ---------------------------------------------------------------------------------------------


@EXAMPLES
@given(items=staged_items(), data=st.data())
def test_property_7_the_plan_is_the_same_for_the_same_change_set_and_actual_state(
    items: list[Record], data: st.DataObject
) -> None:
    shuffled = data.draw(st.permutations(items))

    first = build_plan(inputs(items))
    again = build_plan(inputs(items))
    reordered = build_plan(inputs(list(shuffled)))

    assert first == again
    assert first.plan_id == again.plan_id
    assert [step.model_dump() for step in first.steps] == [step.model_dump() for step in reordered.steps]
    assert first.plan_id == reordered.plan_id


@EXAMPLES
@given(items=staged_items())
def test_property_7_the_time_of_the_reading_does_not_change_the_plan(items: list[Record]) -> None:
    later = ActualState(datetime(2027, 1, 1, tzinfo=UTC), {}, simulated=True)

    assert build_plan(inputs(items)).plan_id == build_plan(inputs(items, later)).plan_id


def test_a_different_actual_state_gives_a_different_plan() -> None:
    items = [record("mailbox.anna@example.org.quota", 5)]
    seen = ActualState(READ_AT, {"mailbox.anna@example.org.quota": Observed(ObservationState.KNOWN, 3)}, simulated=True)

    assert build_plan(inputs(items)).plan_id != build_plan(inputs(items, seen)).plan_id
    assert build_plan(inputs(items, seen)).steps[0].before == {"mailbox.anna@example.org.quota": 3}


def test_operations_run_in_a_fixed_order_whatever_the_staging_order() -> None:
    items = [
        record("alias.sales@example.org.targets", ["anna@example.org"]),
        record("mailbox.anna@example.org.quota", 5),
        record("mailbox.carl@example.org.exists", True),
        record("mailbox.carl@example.org.password_hash", "$6$x$y"),
        record("mailbox.old@example.org.exists", False),
        record("alias.gone@example.org.targets", []),
        record("mailbox.bob@example.org.password_hash", "$6$a$b"),
    ]

    plan = build_plan(inputs(items))

    assert [step.operation for step in plan.steps] == [
        "delete-alias",
        "delete-mailbox",
        "create-mailbox",
        "set-mailbox-password",
        "set-quota-target",
        "set-alias",
    ]
    assert [step.index for step in plan.steps] == list(range(6))
    assert plan.apply_classes == ["runtime_change"]


def test_creating_a_mailbox_with_a_quota_applies_the_quota_as_part_of_creation() -> None:
    items = [
        record("mailbox.carl@example.org.quota", QUOTA_FOR_NEW_MAILBOX),
        record("mailbox.carl@example.org.exists", True),
    ]

    plan = build_plan(inputs(items))

    assert [step.operation for step in plan.steps] == ["create-mailbox"]
    assert plan.steps[0].parameters["quota_bytes"] == QUOTA_FOR_NEW_MAILBOX
    assert plan.steps[0].logical_keys == [
        "mailbox.carl@example.org.exists",
        "mailbox.carl@example.org.quota",
    ]


def test_a_plan_never_carries_a_secret() -> None:
    items = [
        record("mailbox.carl@example.org.exists", True),
        record("mailbox.carl@example.org.password_hash", "$6$salt$SECRETHASHVALUE"),
    ]

    plan = build_plan(inputs(items))

    assert "SECRETHASHVALUE" not in plan.model_dump_json()
    assert plan.steps[0].secret_parameters == ["password_hash"]


def test_a_container_recreate_plan_names_the_recreation_the_interruption_and_the_risk() -> None:
    plan = build_plan(inputs([record("spam.greylisting.enabled", False)]))

    assert plan.recreations == ["DMS_Container (Neuerstellung)"]
    assert plan.interruption_expected
    assert plan.requires_management_backup
    assert plan.last_verified_dms_backup is None
    assert plan.requires_risk_confirmation
    assert any("DMS_Backup" in reason for reason in plan.risk_reasons)
    (step,) = plan.steps
    assert step.operation == "export-deployment"
    assert step.parameters["settings"]["spam.greylisting.enabled"] is False
    assert "services.rspamd.enabled" in step.parameters["settings"]  # every service of the profile is explicit


def test_the_plan_id_covers_the_backup_and_risks_the_confirmation_shows() -> None:
    items = [record("spam.greylisting.enabled", False)]
    without = build_plan(inputs(items))
    older = build_plan(replace(inputs(items), last_verified_dms_backup="2026-01-01T00:00:00+00:00"))
    newer = build_plan(replace(inputs(items), last_verified_dms_backup="2026-02-01T00:00:00+00:00"))

    assert without.risk_reasons != older.risk_reasons
    assert newer.plan_id not in {without.plan_id, older.plan_id}
    assert without.plan_id != older.plan_id


def test_the_steps_do_not_depend_on_the_staging_order_and_a_plan_is_bound_to_its_change_set() -> None:
    world = build_world()
    world.initialize()
    first = world.stage({"mailbox.anna@example.org.quota": 5, "alias.sales@example.org.targets": ["bob@example.org"]})
    other = world.stage({"alias.sales@example.org.targets": ["bob@example.org"], "mailbox.anna@example.org.quota": 5})

    plan_a = world.engine.prepare(ADMIN, first).plan
    plan_b = world.engine.prepare(ADMIN, other).plan
    again = world.engine.prepare(ADMIN, first).plan

    assert plan_a is not None
    assert plan_b is not None
    assert again is not None
    assert [step.model_dump() for step in plan_a.steps] == [step.model_dump() for step in plan_b.steps]
    assert plan_a.plan_id == again.plan_id
    assert plan_a.plan_id != plan_b.plan_id  # a confirmation never carries over to another Change_Set


def test_the_same_change_set_id_and_content_give_the_same_plan_id() -> None:
    items = [record("mailbox.anna@example.org.quota", 5)]
    assert build_plan(inputs(items)).plan_id == build_plan(inputs(items)).plan_id
    other = replace(inputs(items), change_set_id=2)
    assert build_plan(inputs(items)).plan_id != build_plan(other).plan_id
    assert build_plan(inputs(items)).steps == build_plan(other).steps


def test_a_password_step_reads_the_hash_from_the_change_set_not_the_plan() -> None:
    world = build_world()
    world.initialize()
    change_set = world.stage({}, {"anna@example.org": PHRASE})

    plan = world.engine.prepare(ADMIN, change_set).plan

    assert plan is not None
    assert PHRASE not in plan.model_dump_json()
    assert plan.steps[0].credential_address == "anna@example.org"


def test_a_key_without_an_execution_step_is_rejected_instead_of_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    original = REGISTRY.lookup

    def lookup(key: str):
        definition, placeholders = original(key)
        return definition.model_copy(update={"key": "unplanned.key"}), placeholders

    monkeypatch.setattr(REGISTRY, "lookup", lookup)
    with pytest.raises(ApplyError) as caught:
        build_plan(inputs([record("mailbox.anna@example.org.quota", 5)]))
    assert caught.value.code == "unplannable_key"
