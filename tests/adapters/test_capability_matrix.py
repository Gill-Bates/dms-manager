#!/usr/bin/env python3
#
# tests/adapters/test_capability_matrix.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Capability_Matrix: exact version comparison and the gate state it records."""

from __future__ import annotations

import pytest

from app.adapters.capability_matrix import (
    CompatibilityStatus,
    Evidence,
    FunctionSupport,
    evaluate,
    function_support,
    load_matrix,
)
from app.adapters.contract import OPERATIONS
from app.schemas.capabilities import Capability

MATRIX = load_matrix()


def test_matrix_records_confirmed_version_detection_and_released_writes() -> None:
    assert MATRIX.version_detection.state == "confirmed"
    assert MATRIX.write_access.state == "released"


def test_missing_version_means_unknown_and_locks_writes() -> None:
    for missing in (None, ""):
        result = evaluate(MATRIX, missing)
        assert result.status is CompatibilityStatus.VERSION_UNKNOWN
        assert result.writes_enabled is False


@pytest.mark.parametrize("similar", ["17", "17.0", "17.0.1", "17.0.0-rc1", "v17.0.0", "18.0.0", " 17.0.0"])
def test_similar_version_numbers_are_not_supported(similar: str) -> None:
    result = evaluate(MATRIX, similar)
    assert result.status is CompatibilityStatus.UNSUPPORTED
    assert result.writes_enabled is False


def test_listed_version_is_restricted_with_writes_released() -> None:
    result = evaluate(MATRIX, "17.0.0")
    assert result.status is CompatibilityStatus.RESTRICTED
    assert result.writes_enabled is True


def test_only_proven_functions_can_be_supported_and_unproven_ones_stay_unverified() -> None:
    result = evaluate(MATRIX, "17.0.0")
    for entry in MATRIX.functions:
        support = result.functions[entry.id]
        if entry.evidence is Evidence.UNVERIFIED:
            assert support is FunctionSupport.UNVERIFIED, entry.id
        if entry.evidence is Evidence.NOT_FEASIBLE:
            assert support is FunctionSupport.UNSUPPORTED, entry.id
    assert result.functions[Capability.VERSION_DETECTION] is FunctionSupport.RESTRICTED
    assert result.functions[Capability.MAIL_QUEUE_WRITE] is FunctionSupport.UNSUPPORTED


def test_proven_functions_are_restricted_while_restrictions_or_unverified_parts_remain() -> None:
    result = evaluate(MATRIX, "17.0.0")
    proven = [entry for entry in MATRIX.functions if entry.evidence is Evidence.PROVEN]
    assert {entry.id for entry in proven} >= {Capability.SERVICE_STATUS, Capability.MAILBOX_MANAGEMENT}
    for entry in proven:
        assert "17.0.0" in entry.tested_versions, entry.id
        open_points = bool(entry.restrictions or entry.unverified_parts)
        expected = FunctionSupport.RESTRICTED if open_points else FunctionSupport.SUPPORTED
        assert result.functions[entry.id] is expected, entry.id
    assert result.functions[Capability.SERVICE_STATUS] is FunctionSupport.RESTRICTED


def test_every_proven_function_names_its_scope_and_gate_operations() -> None:
    for entry in MATRIX.functions:
        if entry.evidence is Evidence.PROVEN:
            assert entry.scope, entry.id
            assert entry.gate_operations, entry.id


def test_a_proven_function_is_unverified_for_a_version_it_was_not_tested_with() -> None:
    entry = next(e for e in MATRIX.functions if e.id is Capability.SERVICE_STATUS)
    assert function_support(entry, "17.0.1") is FunctionSupport.UNVERIFIED


def test_spam_statistics_does_not_claim_a_read_only_credential() -> None:
    entry = next(e for e in MATRIX.functions if e.id is Capability.SPAM_STATISTICS)
    text = " ".join(entry.restrictions).lower()
    assert "no separate read-only access was tested" in text
    assert "write commands" in text


def test_every_capability_has_exactly_one_entry() -> None:
    assert sorted(e.id for e in MATRIX.functions) == sorted(Capability)


def test_start_settings_name_exactly_the_contract_operations_and_are_proven_only_for_the_gated_version() -> None:
    entry = next(e for e in MATRIX.functions if e.id is Capability.START_SETTINGS)
    contract = {op.name for op in OPERATIONS if Capability.START_SETTINGS in op.capabilities}
    assert set(entry.operations) == contract
    assert entry.evidence is Evidence.PROVEN
    assert entry.tested_versions == ["17.0.0"]
    assert evaluate(MATRIX, "17.0.0").functions[Capability.START_SETTINGS] is FunctionSupport.RESTRICTED
    assert evaluate(MATRIX, "17.1.0").functions[Capability.START_SETTINGS] is FunctionSupport.UNVERIFIED
