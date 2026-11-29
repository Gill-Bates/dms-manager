#!/usr/bin/env python3
#
# tests/apply/test_deployment_export.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Deployment_Export: reference syntax and invalid stored values (Requirement 43, 45)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.adapters.base import OperationCall
from app.adapters.simulated import SimulatedDmsAdapter
from app.apply.deployment_export import (
    SERVICE_PREFIX,
    DeploymentExportError,
    build_export,
    build_variables,
    export_settings,
)
from app.apply.engine import SYSTEM_ACTOR
from app.apply.model import ApplyConfirmation, ApplyError, ApplyOutcome
from app.auth.roles import Role
from app.db.sqlite.connection import Database
from app.services.backup import BackupService
from app.services.ports import Actor, PermissionDeniedError
from app.services.staging import StagingError
from app.settings.registry import ApplyClass, default_registry
from tests.apply.support import FaultyAdapter, World, WorldOptions, build_world
from tests.services.doubles import ADMIN

PROBE = "not-a-valid-value-4711"


@pytest.mark.parametrize("reference", ["ref\nUNAUTHORIZED=1", "ref\rX=1", "", "a b", "ref#x"])
def test_reference_with_line_break_or_free_text_is_rejected(reference: str) -> None:
    with pytest.raises(DeploymentExportError):
        build_export(reference, [])


def test_reference_of_the_simulated_adapter_is_accepted() -> None:
    export = build_export("simulated-export-1", [])
    assert "\n" not in export.reference
    assert export.env_text.splitlines() == ["# DMS Manager Deployment_Export", f"# Referenz: {export.reference}"]


def test_invalid_stored_desired_value_becomes_an_export_error_without_the_value() -> None:
    registry = default_registry()
    key = next(
        definition.key
        for definition in registry.definitions
        if definition.key.startswith(SERVICE_PREFIX) and definition.apply_class is ApplyClass.CONTAINER_RECREATE
    )
    with pytest.raises(DeploymentExportError) as raised:
        export_settings([], {key: PROBE}, registry)
    assert PROBE not in str(raised.value)


# ---------------------------------------------------------------------------------------------
# Container_Recreate in v1: the export, AwaitingExternalApply and the verification (Requirement 42.13 to 42.16, 45)
# ---------------------------------------------------------------------------------------------

GREYLISTING = "spam.greylisting.enabled"
CLAMAV = "services.clamav.enabled"
WAIT_EXCEEDED = timedelta(hours=25)
EXPECTED_SERVICES = 14


@pytest.fixture
def exported(backup_service: BackupService, database: Database) -> tuple[World, ApplyOutcome]:
    """A Change_Set that was exported and waits for the operator; the Management_Backup ran before Execute."""
    prepared = build_world(
        options=WorldOptions(database=database, management_backup=backup_service.create_management_backup)
    )
    prepared.initialize()
    outcome = prepared.apply({GREYLISTING: False, CLAMAV: True}, risk=True)
    return prepared, outcome


def test_the_export_creates_no_snapshot_and_the_change_set_waits(exported: tuple[World, ApplyOutcome]) -> None:
    world, outcome = exported

    assert outcome.status == "awaiting_external_apply"
    assert len(world.snapshots()) == 1
    assert world.status(outcome.change_set_id) == "awaiting_external_apply"
    assert world.adapter.state.running_env["RSPAMD_GREYLISTING"] == "1"  # the running container is not touched


def test_the_export_sets_every_profile_service_explicitly_and_changes_nothing_else(
    exported: tuple[World, ApplyOutcome],
) -> None:
    _, outcome = exported
    assert outcome.deployment_export is not None
    export = outcome.deployment_export

    names = {variable.key: variable for variable in export.variables}
    services = [key for key in names if key.startswith("services.")]
    assert len(services) == EXPECTED_SERVICES
    assert set(names) == {*services, GREYLISTING}
    assert "RSPAMD_GREYLISTING=0" in export.env_text
    assert "ENABLE_CLAMAV=1" in export.env_text
    assert 'RSPAMD_GREYLISTING: "0"' in export.compose_text
    assert names[GREYLISTING].source == "festgelegt_im_change_set"
    assert names["services.rspamd.enabled"].source == "zuletzt_freigegeben"
    assert any("Sicherung" in line for line in export.instructions)
    assert any("Rückweg" in line for line in export.instructions)


def test_the_plan_names_the_recreation_and_the_missing_dms_backup_and_needs_a_risk_confirmation(
    exported: tuple[World, ApplyOutcome],
) -> None:
    world, _ = exported
    second = world.stage({GREYLISTING: True})

    package = world.engine.prepare(ADMIN, second)

    assert package.plan is not None
    assert package.plan.recreations
    assert package.plan.interruption_expected
    assert package.plan.last_verified_dms_backup is None
    assert package.plan.requires_risk_confirmation


def test_without_the_risk_confirmation_nothing_is_exported_and_no_backup_is_made(
    backup_service: BackupService, database: Database, backup_dir: Path
) -> None:
    world = build_world(
        options=WorldOptions(database=database, management_backup=backup_service.create_management_backup)
    )
    world.initialize()
    change_set = world.stage({GREYLISTING: False})
    _, confirmation = world.review(change_set, risk=False)
    before = world.adapter.state.snapshot()

    with pytest.raises(ApplyError) as caught:
        world.engine.apply(ADMIN, change_set, confirmation)

    assert caught.value.code == "risk_confirmation_required"
    assert world.adapter.state.snapshot() == before
    assert world.status(change_set) == "in_pruefung"
    assert not list(backup_dir.glob("*.dmsbak"))


def test_the_management_backup_is_created_before_the_export(
    exported: tuple[World, ApplyOutcome], backup_dir: Path
) -> None:
    world, outcome = exported

    assert len(list(backup_dir.glob("*.dmsbak"))) == 1
    entries = [row for row in world.journal(outcome.change_set_id) if row["step"] in {"backup", "execute", "export"}]
    assert [row["step"] for row in entries] == ["backup", "execute", "execute", "export"]
    assert entries[0]["result"].endswith(".dmsbak")


def test_a_failing_management_backup_stops_the_apply_before_the_export(database: Database) -> None:
    def broken() -> None:
        message = "no key"
        raise RuntimeError(message)

    world = build_world(options=WorldOptions(database=database, management_backup=broken))
    world.initialize()
    change_set = world.stage({GREYLISTING: False})
    _, confirmation = world.review(change_set, risk=True)
    before = world.adapter.state.snapshot()

    with pytest.raises(ApplyError) as caught:
        world.engine.apply(ADMIN, change_set, confirmation)

    assert caught.value.code == "management_backup_failed"
    assert world.adapter.state.snapshot() == before
    assert world.status(change_set) == "in_pruefung"


def test_only_the_defined_transitions_leave_awaiting_external_apply(exported: tuple[World, ApplyOutcome]) -> None:
    world, outcome = exported
    for target in ("vorgemerkt", "in_pruefung", "in_anwendung"):
        with pytest.raises(StagingError) as caught:
            world.staging.transition(ADMIN, outcome.change_set_id, target)
        assert caught.value.code == "invalid_transition"
    assert world.status(outcome.change_set_id) == "awaiting_external_apply"
    with pytest.raises(ApplyError):
        world.engine.apply(
            ADMIN, outcome.change_set_id, ApplyConfirmation(content_digest="x", base_revision=1, plan_id="y")
        )


def test_a_discard_needs_the_apply_permission_and_ends_in_discarded(
    database: Database, backup_service: BackupService
) -> None:
    world = build_world(
        options=WorldOptions(
            database=database,
            users={"operator": Role.OPERATOR},
            management_backup=backup_service.create_management_backup,
        )
    )
    world.initialize()
    outcome = world.apply({GREYLISTING: False}, risk=True)

    with pytest.raises(PermissionDeniedError):
        world.staging.discard_change_set(Actor("operator"), outcome.change_set_id)
    assert world.status(outcome.change_set_id) == "awaiting_external_apply"
    world.staging.discard_change_set(ADMIN, outcome.change_set_id)

    assert world.status(outcome.change_set_id) == "verworfen"
    assert len(world.snapshots()) == 1


def test_a_verified_external_application_completes_the_change_set_with_exactly_one_snapshot(
    exported: tuple[World, ApplyOutcome],
) -> None:
    world, outcome = exported
    waiting = world.engine.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR)
    assert waiting.status == "awaiting_external_apply"
    assert len(world.snapshots()) == 1

    world.adapter.simulate_recreate()
    done = world.engine.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR)

    assert done.status == "erfolgreich"
    with pytest.raises(ApplyError) as again:
        world.engine.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR)
    assert again.value.code == "status_conflict"
    snapshots = world.snapshots()
    assert [row["origin"] for row in snapshots] == ["bootstrap", "apply"]
    assert snapshots[-1]["change_set_id"] == outcome.change_set_id
    values = json.loads(snapshots[-1]["payload"])["values"]
    assert values[GREYLISTING] is False
    assert values[CLAMAV] is True


def test_a_reported_application_with_a_deviation_is_partial_or_failed_without_a_snapshot(
    exported: tuple[World, ApplyOutcome],
) -> None:
    world, outcome = exported
    world.adapter.state.running_env["ENABLE_CLAMAV"] = "1"  # one of the two exported values arrived

    partial = world.engine.verify_external_apply(outcome.change_set_id, actor=ADMIN, reported_applied=True)

    assert partial.status == "teilweise"
    assert partial.reconciliation_offer
    assert len(world.snapshots()) == 1


def test_a_reported_application_that_changed_nothing_is_failed(exported: tuple[World, ApplyOutcome]) -> None:
    world, outcome = exported

    failed = world.engine.verify_external_apply(outcome.change_set_id, actor=ADMIN, reported_applied=True)

    assert failed.status == "fehlgeschlagen"
    assert len(world.snapshots()) == 1


def test_an_unobservable_running_configuration_keeps_the_change_set_waiting_even_when_reported_applied(
    backup_service: BackupService, database: Database
) -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    world = build_world(
        adapter, WorldOptions(database=database, management_backup=backup_service.create_management_backup)
    )
    world.initialize()
    outcome = world.apply({GREYLISTING: False, CLAMAV: True}, risk=True)
    assert outcome.status == "awaiting_external_apply"
    adapter.unsupported.add("read-deployment-state")
    reported = world.engine.verify_external_apply(outcome.change_set_id, actor=ADMIN, reported_applied=True)
    assert reported.status == "awaiting_external_apply"
    assert "nicht beobachtbar" in reported.message
    assert len(world.snapshots()) == 1


def test_a_changed_base_revision_turns_the_waiting_change_set_into_a_conflict(
    exported: tuple[World, ApplyOutcome],
) -> None:
    world, outcome = exported
    world.adapter.state.mailboxes["bob@example.org"]["quota_bytes"] = 9
    world.drift.adopt_actual_state(ADMIN, world.drift.preview_baseline(ADMIN).digest)

    result = world.engine.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR)

    assert result.status == "konfliktbehaftet"
    assert [row["origin"] for row in world.snapshots()] == ["bootstrap", "adopt"]


def test_drift_and_an_exceeded_wait_are_shown_without_a_status_change(exported: tuple[World, ApplyOutcome]) -> None:
    world, outcome = exported
    world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = 5  # outside the exported settings
    world.clock.advance(WAIT_EXCEEDED)

    view = world.engine.awaiting_view(outcome.change_set_id)
    report = world.drift.check("view")

    assert view.wait_exceeded
    assert view.drift_outside_export == ["mailbox.anna@example.org.quota"]
    assert view.running_matches_export is False
    assert report is not None
    causes = {item.key: item.cause for item in report.configuration_drift}
    assert causes[GREYLISTING] == "Deployment_Export wartet auf die externe Anwendung"
    assert causes["mailbox.anna@example.org.quota"] is None
    assert world.status(outcome.change_set_id) == "awaiting_external_apply"
    assert len(world.snapshots()) == 1


def test_an_environment_variable_is_not_active_before_the_running_configuration_confirms_it(
    exported: tuple[World, ApplyOutcome],
) -> None:
    world, outcome = exported

    before = {status.key: status for status in world.engine.environment_status(outcome.change_set_id)}
    world.adapter.simulate_recreate()
    after = {status.key: status for status in world.engine.environment_status(outcome.change_set_id)}

    assert before[GREYLISTING].exported_value == "0"
    assert before[GREYLISTING].in_container == "abweichend"
    assert not before[GREYLISTING].active
    assert before[CLAMAV].adopted_by_service in {"nicht übernommen", "unbekannt"}
    assert after[GREYLISTING].in_container == "bestätigt"
    assert after[GREYLISTING].active
    assert after[CLAMAV].adopted_by_service == "übernommen"
    assert after[GREYLISTING].adopted_by_service == "nicht beobachtbar"


def test_the_export_can_be_rebuilt_from_the_stored_manifest(exported: tuple[World, ApplyOutcome]) -> None:
    world, outcome = exported

    rebuilt = world.engine.export_of(outcome.change_set_id)

    assert rebuilt is not None
    assert outcome.deployment_export is not None
    assert rebuilt.env_text == outcome.deployment_export.env_text
    assert world.engine.export_of(999) is None


def test_the_export_validation_rejects_keys_outside_the_registry_and_secrets() -> None:
    registry = default_registry()
    adapter = SimulatedDmsAdapter()

    with pytest.raises(DeploymentExportError):
        build_variables(adapter, {"made.up.key": True}, {}, registry)
    with pytest.raises(DeploymentExportError):
        build_variables(adapter, {"mailbox.anna@example.org.password_hash": "$6$a$b"}, {}, registry)
    with pytest.raises(DeploymentExportError):
        build_variables(adapter, {"mailbox.anna@example.org.quota": 5}, {}, registry)
    with pytest.raises(DeploymentExportError):
        build_variables(adapter, {GREYLISTING: False}, {}, registry)  # the services are not all set explicitly


def test_a_concurrent_completion_is_rejected_in_a_controlled_way(
    exported: tuple[World, ApplyOutcome], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, outcome = exported
    world.adapter.simulate_recreate()
    winner = world.new_engine()
    original = world.adapter.run_operation
    started: list[bool] = []
    finished: list[ApplyOutcome] = []

    def read_then_lose_the_race(call: OperationCall) -> object:
        result = original(call)
        if call.operation == "read-deployment-state" and not started:
            started.append(True)
            finished.append(winner.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR))
        return result

    monkeypatch.setattr(world.adapter, "run_operation", read_then_lose_the_race)

    with pytest.raises(ApplyError) as caught:
        world.engine.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR)

    assert finished[0].status == "erfolgreich"
    assert caught.value.code == "status_conflict"
    assert [row["origin"] for row in world.snapshots()] == ["bootstrap", "apply"]
    assert world.status(outcome.change_set_id) == "erfolgreich"


def test_a_stale_failure_report_does_not_overwrite_a_concurrent_success(
    exported: tuple[World, ApplyOutcome], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, outcome = exported
    winner = world.new_engine()
    original = world.adapter.run_operation
    started: list[bool] = []

    def succeed_while_the_loser_holds_a_stale_reading(call: OperationCall) -> object:
        result = original(call)
        if call.operation == "read-deployment-state" and not started:
            started.append(True)
            world.adapter.simulate_recreate()
            assert winner.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR).status == "erfolgreich"
        return result

    monkeypatch.setattr(world.adapter, "run_operation", succeed_while_the_loser_holds_a_stale_reading)
    with pytest.raises(ApplyError) as caught:
        world.engine.verify_external_apply(outcome.change_set_id, actor=SYSTEM_ACTOR, reported_applied=True)
    assert caught.value.code == "status_conflict"
    assert world.status(outcome.change_set_id) == "erfolgreich"
