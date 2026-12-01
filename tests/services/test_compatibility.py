#!/usr/bin/env python3
#
# tests/services/test_compatibility.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Compatibility check and diagnostic data (Requirement 29.2, 29.3, 29.7)."""

from __future__ import annotations

import pytest

from app.adapters.base import OperationResult
from app.adapters.capability_matrix import CompatibilityStatus, FunctionSupport, load_matrix
from app.adapters.contract import OperationStatus
from app.adapters.registry import REAL_ADAPTERS
from app.schemas.capabilities import Capability
from app.services.compatibility import (
    RSPAMD_LEARNING_TOPIC,
    CompatibilityService,
    MigrationNeed,
    StateMigrationRule,
)

MATRIX = load_matrix()
LISTED = MATRIX.tested_versions[0].version


def failed(operation: str = "create-mailbox", message: str = "boom", *, simulated: bool = False) -> OperationResult:
    return OperationResult(
        operation=operation,
        status=OperationStatus.FAILED,
        duration_ms=5,
        message=message,
        technical_error="interface_unreachable",
        simulated=simulated,
    )


def test_a_version_that_is_not_listed_is_unsupported_and_lists_every_function_as_affected() -> None:
    report = CompatibilityService(MATRIX).check("17.0.1", LISTED)
    assert report.status is CompatibilityStatus.UNSUPPORTED
    assert report.writes_enabled is False
    assert len(report.affected_functions) == len(Capability)
    assert all(f.support is FunctionSupport.UNVERIFIED for f in report.affected_functions)
    assert all("not in the capability matrix" in f.reasons[0] for f in report.affected_functions)


def test_the_listed_version_is_restricted_and_names_what_is_not_proven() -> None:
    report = CompatibilityService(MATRIX).check(LISTED, LISTED)
    assert report.status is CompatibilityStatus.RESTRICTED
    assert report.writes_enabled is True
    by_capability = {f.capability: f for f in report.affected_functions}
    assert by_capability[Capability.MAIL_QUEUE_WRITE].support is FunctionSupport.UNSUPPORTED
    assert Capability.VERSION_DETECTION in by_capability
    assert all(f.reasons for f in report.affected_functions)


def test_an_explicit_adapter_mapping_overrides_the_registry() -> None:
    report = CompatibilityService(MATRIX, adapter_versions={"simulated": frozenset()}).check("99.0.0")
    assert report.adapter.real_adapter_for_target is False
    assert report.adapter.implementations == ["simulated"]
    covered = CompatibilityService(MATRIX, adapter_versions={"adapter-17": frozenset({LISTED})}).check(LISTED)
    assert covered.adapter.real_adapter_for_target is True


def test_an_empty_target_version_counts_as_unknown() -> None:
    assert CompatibilityService(MATRIX).check("").status is CompatibilityStatus.VERSION_UNKNOWN


def test_a_state_migration_is_not_claimed_without_a_documented_rule() -> None:
    (migration,) = CompatibilityService(MATRIX).check("18.0.0", LISTED).state_migrations
    assert migration.topic == RSPAMD_LEARNING_TOPIC
    assert migration.description == "Rspamd learning data (for example Redis to Valkey)"
    assert migration.need is MigrationNeed.NOT_VERIFIED


def test_a_documented_rule_decides_the_migration_need() -> None:
    rule = StateMigrationRule(
        topic=RSPAMD_LEARNING_TOPIC,
        from_version=LISTED,
        to_version="18.0.0",
        need=MigrationNeed.REQUIRED,
        source="DMS documentation, upgrade notes",
    )
    service = CompatibilityService(MATRIX, migration_rules=[rule])
    assert service.check("18.0.0", LISTED).state_migrations[0].need is MigrationNeed.REQUIRED
    assert service.check("18.0.0", None).state_migrations[0].need is MigrationNeed.NOT_VERIFIED


def test_diagnostics_hold_operation_version_interface_and_a_sanitized_message() -> None:
    service = CompatibilityService(MATRIX)
    entry = service.record_failure(failed(message="failed for $6$salt$hashvalue"), None)
    assert entry is not None
    assert entry.operation == "create-mailbox"
    assert entry.dms_version == "unknown"
    assert entry.backend_interface != "unverified"
    assert "hashvalue" not in entry.message
    assert entry.error_code == "interface_unreachable"


def test_diagnostics_skip_successes_mark_simulation_and_stay_bounded() -> None:
    service = CompatibilityService(MATRIX, diagnostics_capacity=2)
    ok = OperationResult(operation="list-mailboxes", status=OperationStatus.SUCCEEDED, duration_ms=1, simulated=True)
    assert service.record_failure(ok, LISTED) is None
    service.record_failure(failed("list-queue"), LISTED)
    service.record_failure(failed("create-mailbox", simulated=True), LISTED)
    service.record_failure(failed("delete-mailbox"), LISTED)
    entries = service.diagnostics()
    assert [e.operation for e in entries] == ["delete-mailbox", "create-mailbox"]
    assert entries[1].simulated is True
    assert entries[0].dms_version == LISTED


def test_an_operation_outside_the_matrix_reports_an_unverified_interface() -> None:
    entry = CompatibilityService(MATRIX).record_failure(failed("no-such-operation"), LISTED)
    assert entry is not None
    assert entry.backend_interface == "unverified"
    queue = CompatibilityService(MATRIX).record_failure(failed("list-queue"), LISTED)
    assert queue is not None
    assert queue.backend_interface == next(
        f.backend_interface for f in MATRIX.functions if f.id is Capability.MAIL_QUEUE_READ
    )


@pytest.mark.parametrize("version", ["", "18"])
def test_unlisted_targets_never_enable_writes(version: str) -> None:
    assert CompatibilityService(MATRIX).check(version).writes_enabled is False


def test_the_default_adapter_registry_knows_the_real_adapter_of_the_released_version() -> None:
    released = next(iter(REAL_ADAPTERS))
    report = CompatibilityService(MATRIX).check(released)

    assert report.adapter.real_adapter_for_target is True
    assert CompatibilityService(MATRIX).check("17.9.9").adapter.real_adapter_for_target is False
