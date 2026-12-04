#!/usr/bin/env python3
#
# tests/adapters/test_contract.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS_Adapter_Contract: completeness of each operation definition and parameter validation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.adapters.contract import (
    OPERATIONS,
    TECHNICAL_ERRORS,
    Classification,
    ParameterError,
    Role,
    UnknownOperationError,
    export_operations,
    operation,
)
from app.schemas.capabilities import Capability
from app.schemas.domain import Alias, AliasKind
from app.settings.registry import ApplyClass


def test_operation_names_are_unique() -> None:
    names = [op.name for op in OPERATIONS]
    assert names and len(set(names)) == len(names)


def test_every_operation_defines_all_contract_attributes() -> None:
    for op in OPERATIONS:
        exported = op.export()
        assert exported["semantics"], op.name
        assert exported["capabilities"], op.name
        assert exported["security"], op.name
        assert exported["timeout_seconds"] > 0, op.name
        assert exported["parameters"]["additionalProperties"] is False, op.name
        assert exported["errors"]["technical"] == list(TECHNICAL_ERRORS), op.name


def test_configuration_operations_need_the_administrator_and_a_runtime_or_recreate_class() -> None:
    for op in OPERATIONS:
        if op.classification is Classification.CONFIGURATION:
            assert op.required_role is Role.ADMINISTRATOR, op.name
            allowed = {ApplyClass.RUNTIME_CHANGE, ApplyClass.CONTAINER_RECREATE, ApplyClass.MAIL_SERVER_RECREATE}
            assert op.apply_class in allowed, op.name


def test_channels_without_proof_are_unsupported() -> None:
    unsupported = {op.name for op in OPERATIONS if op.apply_class is ApplyClass.UNSUPPORTED}
    assert unsupported == {"read-quota-usage", "train-spam", "delete-queue-entries"}


def test_compensating_actions_refer_to_existing_operations_and_are_marked() -> None:
    names = {op.name for op in OPERATIONS}
    for op in OPERATIONS:
        for action in op.compensating_actions:
            assert action["operation"] in names
            assert isinstance(action["safe"], bool)


def test_the_start_operations_form_one_recreate_class_capability_with_a_safe_restore() -> None:
    start = {op.name: op for op in OPERATIONS if Capability.START_SETTINGS in op.capabilities}
    assert set(start) == {
        "write-start-settings",
        "restore-start-settings",
        "read-start-settings",
        "read-running-settings",
    }
    for name in ("write-start-settings", "restore-start-settings"):
        assert start[name].classification is Classification.CONFIGURATION, name
        assert start[name].apply_class is ApplyClass.MAIL_SERVER_RECREATE, name
        assert start[name].required_role is Role.ADMINISTRATOR, name
        assert "unsafe_target" in start[name].functional_errors, name
    for name in ("read-start-settings", "read-running-settings"):
        assert start[name].classification is Classification.READ, name
    assert not start["write-start-settings"].idempotent
    assert start["restore-start-settings"].idempotent
    assert start["write-start-settings"].compensating_actions == [
        {
            "operation": "restore-start-settings",
            "safe": True,
            "condition": "a write failed after it changed at least one stored value",
        }
    ]
    assert not start["restore-start-settings"].compensating_actions


def test_parameter_error_names_the_parameter() -> None:
    create = operation("create-mailbox")
    with pytest.raises(ParameterError) as caught:
        create.validate_parameters({"address": "not-an-address", "password_hash": "x"})
    assert caught.value.parameter == "address"
    with pytest.raises(ParameterError) as extra:
        create.validate_parameters({"address": "a@example.org", "password_hash": "x", "shell": "rm"})
    assert extra.value.parameter == "shell"
    assert create.validate_parameters({"address": "a@example.org", "password_hash": "x"}).address == "a@example.org"


def test_unknown_operation_is_rejected() -> None:
    with pytest.raises(UnknownOperationError):
        operation("run-shell")


def test_password_hash_is_not_shown_in_a_representation() -> None:
    params = operation("set-mailbox-password").validate_parameters(
        {"address": "a@example.org", "password_hash": "secret-hash"}
    )
    assert "secret-hash" not in repr(params)


def test_export_uses_one_file_per_operation() -> None:
    assert sorted(export_operations()) == sorted(f"{op.name}.json" for op in OPERATIONS)


@pytest.mark.parametrize(
    ("kind", "source"),
    [
        ("address", "@example.org"),
        ("catch_all", "a@example.org"),
        ("regex", "(["),
        ("regex", "(?P<name>a)"),
        ("regex", "(?:a)"),
        ("regex", "a{256}"),
    ],
)
def test_alias_source_must_fit_its_kind(kind: str, source: str) -> None:
    with pytest.raises(ValidationError):
        Alias(source=source, kind=AliasKind(kind), targets=["t@example.org"])
    for name in ("set-alias", "delete-alias"):
        raw = {"source": source, "kind": kind, "targets": ["t@example.org"]}
        if name == "delete-alias":
            raw.pop("targets")
        with pytest.raises(ParameterError):
            operation(name).validate_parameters(raw)


@pytest.mark.parametrize("source", ["[[:alpha:]]+", "[]a]", "[^]a]x", "a{2,}", "^sales-.*@example\\.org$"])
def test_canonical_aliases_and_adapter_parameters_accept_the_posix_core(source: str) -> None:
    alias = Alias(source=source, kind=AliasKind.REGEX, targets=["t@example.org"])
    params = operation("set-alias").validate_parameters(alias.model_dump())
    assert params.source == source


@pytest.mark.parametrize("target", ["$1@example.org", "user-${2}@$1.example.org", "$9@example.org"])
def test_a_regex_alias_accepts_postfix_back_references_in_its_targets(target: str) -> None:
    alias = Alias(source="^user-(.*)@example\\.org$", kind=AliasKind.REGEX, targets=[target])
    assert alias.targets == [target]


@pytest.mark.parametrize("target", ["$0@example.org", "$@example.org", "${1@example.org", "${10}@example.org", "$1"])
def test_a_regex_alias_rejects_invalid_back_references(target: str) -> None:
    with pytest.raises(ValidationError):
        Alias(source="^a$", kind=AliasKind.REGEX, targets=[target])


@pytest.mark.parametrize("kind", [AliasKind.ADDRESS, AliasKind.CATCH_ALL])
def test_back_references_stay_invalid_for_normal_aliases(kind: AliasKind) -> None:
    source = "a@example.org" if kind is AliasKind.ADDRESS else "@example.org"
    with pytest.raises(ValidationError):
        Alias(source=source, kind=kind, targets=["$1@example.org"])
