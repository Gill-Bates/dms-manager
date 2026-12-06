#!/usr/bin/env python3
#
# tests/apply/test_preflight.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Preflight_Validation: Property 4 (mixed Apply classes) and the rejection rules of Requirement 43.3 to 43.5."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.adapters.base import Availability, FunctionalError
from app.adapters.capability_detector import CapabilityDetector
from app.adapters.capability_matrix import FunctionSupport, load_matrix
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.version_declaration import REVIEWED_RELEASES
from app.apply.model import (
    CODE_BASELINE_UNKNOWN,
    CODE_CAPABILITY,
    CODE_CONSTRAINT,
    CODE_COUPLED_UNPROVEN,
    CODE_DEPENDENCY,
    CODE_EMPTY,
    CODE_INVALID_VALUE,
    CODE_MISSING_CREDENTIAL,
    CODE_MIXED,
    CODE_NO_SAFE_ORDER,
    CODE_NOT_INITIALIZED,
    CODE_NOT_TRANSLATABLE,
    CODE_PERMISSION,
    CODE_UNMANAGED,
    CODE_UNREADABLE_STATE,
    CODE_UNSUPPORTED,
    CODE_WRITES_LOCKED,
)
from app.apply.preflight import PreflightContext, coupled_start_batches_proven, run_preflight
from app.auth.roles import Role
from app.schemas.capabilities import Capability
from app.services.ports import Actor, PermissionDeniedError
from app.settings.registry import ApplyClass, SettingDefinition, SettingsRegistry, SettingType
from tests.apply.support import FaultyAdapter, World, WorldOptions, build_world
from tests.legacy_registry import legacy_registry
from tests.services.doubles import ADMIN
from tests.strategies import keys_for, values_for

EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
REGISTRY = legacy_registry()
MESSAGE_LIMIT = "mail.message_size_limit"
MAILBOX_LIMIT = "mail.mailbox_size_limit"
RUNTIME_DEFINITIONS = [
    d
    for d in REGISTRY.definitions
    if d.apply_class is ApplyClass.RUNTIME_CHANGE and not d.sensitive and not d.key.startswith("domain.")
]
RECREATE_DEFINITIONS = [
    d for d in REGISTRY.definitions if d.apply_class is ApplyClass.CONTAINER_RECREATE and d.key != "dkim.signing.engine"
]


def item(key: str, value: object) -> dict[str, Any]:
    return {"logical_key": key, "new_value": value, "old_value": None, "apply_class": "", "kind": "set"}


def context(adapter: SimulatedDmsAdapter | FaultyAdapter | None = None, **overrides: Any) -> PreflightContext:
    simulated = adapter or SimulatedDmsAdapter()
    base = PreflightContext(
        registry=REGISTRY,
        adapter=simulated,
        detection=CapabilityDetector(simulated, load_matrix()).detect(),
        desired_values={},
        desired_unknown=frozenset(),
        initialized=True,
        holds=lambda _permission: True,
        management_backup_available=True,
    )
    return replace(base, **overrides)


@st.composite
def changes(draw: st.DrawFn, definitions: list[Any], *, minimum: int) -> list[dict[str, Any]]:
    """Distinct valid changes of the given setting definitions."""
    picked: dict[str, object] = {}
    for definition in draw(st.lists(st.sampled_from(definitions), min_size=minimum, max_size=4)):
        picked[draw(keys_for(definition))] = draw(values_for(definition))
    return [item(key, value) for key, value in picked.items()]


@EXAMPLES
@given(recreate=changes(RECREATE_DEFINITIONS, minimum=1), runtime=changes(RUNTIME_DEFINITIONS, minimum=1))
@pytest.mark.usefixtures("legacy_container_recreate")
def test_property_4_a_change_set_mixing_container_recreate_with_another_class_is_rejected(
    recreate: list[dict[str, Any]], runtime: list[dict[str, Any]]
) -> None:
    adapter = SimulatedDmsAdapter()
    before = adapter.state.snapshot()
    result = run_preflight([*recreate, *runtime], context(adapter))

    assert not result.ok
    assert CODE_MIXED in result.codes()
    finding = next(f for f in result.findings if f.code == CODE_MIXED)
    assert set(finding.detail["classes"]) == {ApplyClass.CONTAINER_RECREATE.value, ApplyClass.RUNTIME_CHANGE.value}
    assert result.split_offer is not None
    assert {i["logical_key"] for i in recreate} <= set(result.split_offer.container_recreate_keys)
    assert {i["logical_key"] for i in runtime} <= set(result.split_offer.other_keys)
    assert adapter.state.snapshot() == before


@EXAMPLES
@given(single=st.one_of(changes(RECREATE_DEFINITIONS, minimum=1), changes(RUNTIME_DEFINITIONS, minimum=1)))
@pytest.mark.usefixtures("legacy_container_recreate")
def test_property_4_a_change_set_with_one_class_is_not_rejected_as_mixed(single: list[dict[str, Any]]) -> None:
    result = run_preflight(single, context())

    assert CODE_MIXED not in result.codes()
    assert result.split_offer is None


@pytest.mark.usefixtures("legacy_container_recreate")
def test_the_rejection_of_a_mixed_change_set_leaves_the_simulated_dms_unchanged() -> None:
    world = build_world()
    world.initialize()
    change_set = world.stage({"services.fail2ban.enabled": False, "mailbox.anna@example.org.quota": 100})
    before = world.adapter.state.snapshot()
    executed_before = list(world.adapter.executed)

    package = world.engine.prepare(ADMIN, change_set)

    assert not package.ready
    assert package.plan is None
    assert package.preflight is not None
    assert CODE_MIXED in package.preflight.codes()
    assert "container_recreate" in package.preflight.findings[0].message
    assert world.adapter.state.snapshot() == before
    assert not {"set-quota-target", "export-deployment"} & set(world.adapter.executed[len(executed_before) :])
    assert world.status(change_set) == "staged"


def test_an_empty_change_set_and_an_uninitialized_state_are_rejected() -> None:
    result = run_preflight([], context(initialized=False))

    assert {CODE_EMPTY, CODE_NOT_INITIALIZED} <= result.codes()


@pytest.mark.usefixtures("legacy_container_recreate")
def test_unmanaged_unsupported_and_untranslatable_changes_are_rejected_before_any_effect() -> None:
    adapter = SimulatedDmsAdapter()
    before = adapter.state.snapshot()
    items = [
        item("made.up.key", True),
        item("domain.example.org.exists", True),
        item("dkim.signing.engine", "rspamd"),
        item("mailbox.anna@example.org.quota", "not a number"),
    ]

    result = run_preflight(items, context(adapter))

    assert {CODE_UNMANAGED, CODE_NOT_TRANSLATABLE, CODE_INVALID_VALUE} <= result.codes()
    untranslatable = {key for f in result.findings if f.code == CODE_NOT_TRANSLATABLE for key in f.keys}
    assert untranslatable == {"domain.example.org.exists", "dkim.signing.engine"}
    assert adapter.state.snapshot() == before


def test_a_domain_created_together_with_its_first_mailbox_is_translatable() -> None:
    items = [
        item("domain.fresh.example.org.exists", True),
        item("mailbox.postmaster@fresh.example.org.exists", True),
        item("mailbox.postmaster@fresh.example.org.password_hash", "{SHA512-CRYPT}$6$salt$" + "a" * 86),
    ]

    result = run_preflight(items, context())

    assert CODE_NOT_TRANSLATABLE not in result.codes()


def test_a_domain_removed_together_with_its_objects_is_translatable_but_never_on_its_own() -> None:
    together = run_preflight(
        [
            item("domain.example.org.exists", False),
            item("mailbox.anna@example.org.exists", False),
            item("alias.info@example.org.targets", []),
        ],
        context(),
    )
    alone = run_preflight([item("domain.example.org.exists", False)], context())

    assert CODE_NOT_TRANSLATABLE not in together.codes()
    assert CODE_NOT_TRANSLATABLE in alone.codes()


def test_a_missing_permission_and_an_unavailable_capability_are_named() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.set_capability(Capability.QUOTA_TARGET, Availability.UNAVAILABLE)

    denied = run_preflight(
        [item("mailbox.anna@example.org.quota", 5)], context(adapter, holds=lambda _permission: False)
    )

    assert {CODE_PERMISSION, CODE_CAPABILITY} <= denied.codes()
    capability = next(f for f in denied.findings if f.code == CODE_CAPABILITY)
    assert capability.detail == {"capability": "quota_target", "state": "unavailable"}


def test_a_capability_without_an_observation_counts_as_unknown_and_blocks() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.set_capability(Capability.ALIAS_MANAGEMENT, Availability.UNKNOWN)

    result = run_preflight([item("alias.sales@example.org.targets", ["anna@example.org"])], context(adapter))

    assert any(f.code == CODE_CAPABILITY and f.detail["state"] == "unknown" for f in result.findings)


def test_a_capability_without_matrix_evidence_blocks_the_write_of_a_real_adapter() -> None:
    inner = SimulatedDmsAdapter()
    real_like = FaultyAdapter(inner, simulated=False)
    base = context(real_like)
    open_but_unproven = {
        capability: outcome.model_copy(update={"state": Availability.AVAILABLE, "support": FunctionSupport.UNVERIFIED})
        for capability, outcome in base.detection.capabilities.items()
    }
    detection = base.detection.model_copy(update={"writes_enabled": True, "capabilities": open_but_unproven})
    result = run_preflight([item("mailbox.anna@example.org.quota", 5)], replace(base, detection=detection))
    finding = next(f for f in result.findings if f.code == CODE_CAPABILITY)
    assert finding.detail["support"] == FunctionSupport.UNVERIFIED.value
    assert CODE_WRITES_LOCKED not in result.codes()


def test_writes_stay_locked_for_an_adapter_that_is_not_simulated() -> None:
    inner = SimulatedDmsAdapter()
    real_like = FaultyAdapter(inner, simulated=False)

    result = run_preflight([item("mailbox.anna@example.org.quota", 5)], context(real_like))

    assert CODE_WRITES_LOCKED in result.codes()
    assert inner.executed == []


def test_a_dependency_violation_names_the_dependency() -> None:
    result = run_preflight(
        [item("spam.greylisting.enabled", True)], context(desired_values={"services.rspamd.enabled": False})
    )

    finding = next(f for f in result.findings if f.code == CODE_DEPENDENCY)
    assert "services.rspamd.enabled" in finding.message
    assert finding.keys == ["spam.greylisting.enabled", "services.rspamd.enabled"]


def test_a_dependency_is_not_satisfied_by_a_registry_default() -> None:
    result = run_preflight([item("spam.greylisting.enabled", True)], context(desired_values={}))

    assert CODE_DEPENDENCY in result.codes()


def test_a_start_setting_passes_the_preflight_and_the_restart_class_stays_rejected() -> None:
    assert run_preflight([item(MESSAGE_LIMIT, 5242880)], context()).ok
    restart = SettingDefinition(
        key="mail.restart_probe",
        type=SettingType.INTEGER,
        description="probe",
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
    )
    registry = SettingsRegistry((*REGISTRY.definitions, restart))

    result = run_preflight(
        [item("mail.restart_probe", 1)], context(SimulatedDmsAdapter(registry=registry), registry=registry)
    )

    assert CODE_UNSUPPORTED in result.codes()


def test_a_start_size_pair_that_breaks_the_invariant_is_rejected_without_a_write_order_finding() -> None:
    result = run_preflight([item(MAILBOX_LIMIT, 1000)], context(desired_values={MESSAGE_LIMIT: 20_000_000}))

    finding = next(f for f in result.findings if f.code == CODE_CONSTRAINT)
    assert finding.keys == [MAILBOX_LIMIT, MESSAGE_LIMIT]
    assert CODE_NO_SAFE_ORDER not in result.codes()
    assert not result.ok


def test_a_reset_leaves_the_constraint_to_the_registry_default() -> None:
    reset = {**item(MESSAGE_LIMIT, None), "kind": "reset"}

    result = run_preflight([reset], context(desired_values={MESSAGE_LIMIT: 20_000_000, MAILBOX_LIMIT: 30_000_000}))

    assert CODE_CONSTRAINT not in result.codes()


@pytest.mark.parametrize("key", [MESSAGE_LIMIT, "spam.greylisting.enabled"])
def test_a_reset_carries_no_value_and_is_not_rejected_as_an_invalid_one(key: str) -> None:
    reset = {**item(key, None), "kind": "reset"}

    result = run_preflight([reset], context())

    assert result.ok, result.findings
    assert CODE_INVALID_VALUE not in result.codes()


def test_start_settings_that_depend_on_each_other_stay_blocked_until_ss_10_passed() -> None:
    pair = [item(MESSAGE_LIMIT, 20_000_000), item(MAILBOX_LIMIT, 30_000_000)]

    blocked = run_preflight(pair, context())
    released = run_preflight(pair, context(coupled_start_batches_proven=True))

    finding = next(f for f in blocked.findings if f.code == CODE_COUPLED_UNPROVEN)
    assert "SS-10" in finding.message
    assert finding.keys == [MAILBOX_LIMIT, MESSAGE_LIMIT]
    assert released.ok


def test_the_ss_10_evidence_comes_from_the_gate_result_of_the_detected_version(tmp_path: Path) -> None:
    gate = tmp_path / "integration"
    gate.mkdir()
    environ = {"DMS_MANAGER_CONTRACTS_DIR": str(tmp_path)}
    reviewed = f"ghcr.io/docker-mailserver/docker-mailserver:17.0.0@{REVIEWED_RELEASES['17.0.0']}"

    def record(check: str, image: str | None = reviewed, revision: object = "a1b2c3d") -> None:
        document: dict[str, Any] = {"dms_version": "17.0.0", "checks": [{"id": check, "status": "passed"}]}
        if image is not None:
            document["image"] = image
        if revision is not None:
            document["manager_revision"] = revision
        (gate / "start-settings-gate-17.0.0.json").write_text(json.dumps(document), encoding="utf-8")

    record("SS-01")
    assert not coupled_start_batches_proven("17.0.0", environ)
    record("SS-10")
    assert coupled_start_batches_proven("17.0.0", environ)
    assert not coupled_start_batches_proven("17.1.0", environ)
    assert not coupled_start_batches_proven(None, environ)
    record("SS-10", image=f"ghcr.io/docker-mailserver/docker-mailserver:17.0.0@sha256:{'0' * 64}")
    assert not coupled_start_batches_proven("17.0.0", environ)
    record("SS-10", image=None)
    assert not coupled_start_batches_proven("17.0.0", environ)
    record("SS-10", revision="00b142a" + "f" * 33)
    assert coupled_start_batches_proven("17.0.0", environ)
    for revision in (None, "", "  ", "unknown", "None", "00b142a+uncommitted", "A1B2C3D", "abc12", 7):
        record("SS-10", revision=revision)
        assert not coupled_start_batches_proven("17.0.0", environ)
    document = json.loads((gate / "start-settings-gate-17.0.0.json").read_text(encoding="utf-8"))
    document["manager_revision"] = None
    (gate / "start-settings-gate-17.0.0.json").write_text(json.dumps(document), encoding="utf-8")
    assert not coupled_start_batches_proven("17.0.0", environ)


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        ("no_safe_write_order", CODE_NO_SAFE_ORDER),
        ("invalid_value", CODE_INVALID_VALUE),
        ("baseline_unknown", CODE_BASELINE_UNKNOWN),
        ("setting_not_managed", CODE_UNMANAGED),
    ],
)
def test_a_refusal_of_the_adapter_planner_becomes_a_finding(raised: str, expected: str) -> None:
    class Refusing(FaultyAdapter):
        def prepare_start_write(self, _target: Any) -> Any:
            raise FunctionalError(raised, "refused by the planner")

    adapter = Refusing(SimulatedDmsAdapter())
    result = run_preflight([item(MESSAGE_LIMIT, 5242880)], context(adapter))

    finding = next(f for f in result.findings if f.code == expected)
    assert finding.keys == [MESSAGE_LIMIT]
    assert not result.ok


def test_a_start_value_outside_the_registry_range_is_an_invalid_value() -> None:
    result = run_preflight([item(MESSAGE_LIMIT, -1)], context())

    assert CODE_INVALID_VALUE in result.codes()
    assert not result.ok


def test_a_start_change_without_a_safe_write_order_is_named_by_the_preflight() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.state.start_values.update(
        {"POSTFIX_MESSAGE_SIZE_LIMIT": "20000000", "POSTFIX_MAILBOX_SIZE_LIMIT": "20000000"}
    )

    result = run_preflight(
        [item(MAILBOX_LIMIT, 5_000_000)], context(adapter, desired_values={MESSAGE_LIMIT: 1_000_000})
    )

    assert CODE_NO_SAFE_ORDER in result.codes()
    assert not result.ok


def test_a_stored_start_file_that_holds_no_value_blocks_the_change() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.state.start_values["POSTFIX_MESSAGE_SIZE_LIMIT"] = "not-a-number"

    result = run_preflight([item(MAILBOX_LIMIT, 0)], context(adapter))

    assert CODE_BASELINE_UNKNOWN in result.codes()


def test_a_start_setting_mixed_with_another_class_is_rejected_and_split() -> None:
    items = [item(MESSAGE_LIMIT, 5242880), item("mailbox.anna@example.org.quota", 5)]

    result = run_preflight(items, context())

    assert CODE_MIXED in result.codes()
    assert result.split_offer is not None
    assert result.split_offer.mail_server_recreate_keys == [MESSAGE_LIMIT]
    assert result.split_offer.other_keys == ["mailbox.anna@example.org.quota"]
    assert result.split_offer.container_recreate_keys == []
    assert "Mail_Server_Recreate" in result.split_offer.message


@pytest.mark.usefixtures("legacy_container_recreate")
def test_a_start_setting_and_a_container_recreate_setting_are_mixed() -> None:
    items = [item(MESSAGE_LIMIT, 5242880), item("services.fail2ban.enabled", False)]

    result = run_preflight(items, context(desired_values={"services.rspamd.enabled": True}))

    assert CODE_MIXED in result.codes()
    assert result.split_offer is not None
    assert result.split_offer.other_keys == []


def test_prepare_plans_a_start_setting_through_the_adapter_planner(world: World) -> None:
    change_set = world.stage({MESSAGE_LIMIT: 5242880})

    package = world.engine.prepare(ADMIN, change_set)

    assert package.ready
    assert package.plan is not None
    assert [step.operation for step in package.plan.steps] == ["write-start-settings"]


def test_a_baseline_value_marked_unknown_blocks_the_change() -> None:
    result = run_preflight(
        [item("services.clamav.enabled", True)],
        context(
            desired_values={"services.rspamd.enabled": True}, desired_unknown=frozenset({"services.clamav.enabled"})
        ),
    )

    assert CODE_BASELINE_UNKNOWN in result.codes()


def test_a_new_mailbox_without_a_staged_password_is_rejected() -> None:
    result = run_preflight([item("mailbox.carl@example.org.exists", True)], context())

    assert CODE_MISSING_CREDENTIAL in result.codes()


def test_an_actual_state_that_cannot_be_read_blocks_the_apply() -> None:
    result = run_preflight([item("mailbox.anna@example.org.quota", 5)], context(actual_complete=False))

    assert CODE_UNREADABLE_STATE in result.codes()


@pytest.mark.usefixtures("legacy_container_recreate")
def test_a_container_recreate_change_needs_a_possible_management_backup() -> None:
    result = run_preflight(
        [item("services.fail2ban.enabled", False)],
        context(desired_values={"services.rspamd.enabled": True}, management_backup_available=False),
    )

    assert "management_backup_unavailable" in result.codes()


@pytest.fixture
def world() -> World:
    prepared = build_world()
    prepared.initialize()
    return prepared


def test_prepare_needs_the_apply_permission_and_audits_the_denial() -> None:
    restricted = build_world(options=WorldOptions(users={"guest": Role.READ_ONLY}))
    restricted.initialize()
    change_set = restricted.stage({"mailbox.anna@example.org.quota": 5})

    with pytest.raises(PermissionDeniedError):
        restricted.engine.prepare(Actor("guest"), change_set)

    rows = restricted.database.query_all("SELECT * FROM audit_log WHERE action = 'apply.prepare'")
    assert [row["result"] for row in rows] == ["denied"]


def test_a_clean_change_set_moves_to_review_and_a_changed_one_returns(world: World) -> None:
    change_set = world.stage({"mailbox.anna@example.org.quota": 5})

    package = world.engine.prepare(ADMIN, change_set)

    assert package.ready
    assert package.plan is not None
    assert world.status(change_set) == "in_review"
    world.staging.stage_change(ADMIN, change_set, "mailbox.bob@example.org.quota", 7)
    assert world.status(change_set) == "staged"


def test_a_manager_internal_setting_is_not_blocked_by_the_dms_write_lock() -> None:
    real_like = FaultyAdapter(SimulatedDmsAdapter(), simulated=False)

    result = run_preflight([item("metrics.retention.raw_days", 60)], context(real_like))

    assert CODE_WRITES_LOCKED not in result.codes()
    assert result.ok


def test_a_manager_internal_setting_does_not_release_the_lock_for_a_dms_setting_in_the_same_change_set() -> None:
    real_like = FaultyAdapter(SimulatedDmsAdapter(), simulated=False)

    result = run_preflight(
        [item("metrics.retention.raw_days", 60), item("mailbox.anna@example.org.quota", 5)], context(real_like)
    )

    assert CODE_WRITES_LOCKED in result.codes()
