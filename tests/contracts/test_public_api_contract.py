#!/usr/bin/env python3
#
# tests/contracts/test_public_api_contract.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Contract exports: no DMS vocabulary in the versioned contracts and agreement with the stored artifacts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app import contract_export

CONTRACTS = Path(__file__).resolve().parents[2] / ".agents" / "contracts"
# DMS environment variable names, file formats, paths and commands must not appear in these contracts.
_DMS_ENV_NAME = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
_DMS_WORDS = re.compile(
    r"postfix|dovecot|doveadm|postqueue|postsuper|docker-mailserver|user-patches"
    r"|\.cf\b|/tmp/|/etc/|setup (email|alias|config)",
    re.IGNORECASE,
)


def _strings(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for key, value in node.items() for text in (*_strings(key), *_strings(value))]
    if isinstance(node, list):
        return [text for item in node for text in _strings(item)]
    return []


def _dms_vocabulary(document: Any) -> list[str]:
    return sorted({text for text in _strings(document) if _DMS_ENV_NAME.search(text) or _DMS_WORDS.search(text)})


def test_canonical_model_export_names_no_dms_parameter_path_or_command() -> None:
    assert _dms_vocabulary(contract_export.generated_artifacts()[contract_export.CANONICAL_MODEL_PATH]) == []


def test_settings_schema_and_adapter_contracts_name_no_dms_vocabulary() -> None:
    artifacts = contract_export.generated_artifacts()
    assert artifacts, "no artifact was generated: the check would pass without looking at anything"
    offenders = {path: _dms_vocabulary(data) for path, data in artifacts.items() if _dms_vocabulary(data)}
    assert offenders == {}


def test_vocabulary_check_detects_dms_names() -> None:
    assert _dms_vocabulary({"a": "set ENABLE_RSPAMD=1", "b": "run doveadm quota", "c": "ok"}) == [
        "run doveadm quota",
        "set ENABLE_RSPAMD=1",
    ]


@pytest.mark.parametrize("relative", sorted(contract_export.generated_artifacts()))
def test_stored_artifact_matches_the_export(relative: str) -> None:
    stored = json.loads((CONTRACTS / relative).read_text(encoding="utf-8"))
    assert stored == json.loads(contract_export.dumps(contract_export.generated_artifacts()[relative]))


def test_no_stored_adapter_contract_without_operation() -> None:
    expected = {Path(rel).name for rel in contract_export.generated_artifacts() if rel.startswith("dms-adapter/")}
    stored = {path.name for path in (CONTRACTS / contract_export.ADAPTER_DIR).glob("*.json")}
    assert stored == expected


def test_openapi_document_names_no_dms_parameter_path_or_command() -> None:
    document = contract_export.openapi_document()

    assert document["paths"], "the document has no endpoint: the check would pass without looking at anything"
    assert _dms_vocabulary(document) == []


def test_every_endpoint_of_the_openapi_document_lies_under_the_version_prefix() -> None:
    paths = contract_export.openapi_document()["paths"]

    assert all(path.startswith("/api/v1/") for path in paths)


def test_the_first_start_wizard_and_its_generated_artifact_stay_outside_the_versioned_contracts() -> None:
    # The wizard is a web surface over the Apply path; a public route or contract field would be a second channel.
    artifacts = {
        **contract_export.generated_artifacts(),
        contract_export.OPENAPI_PATH: contract_export.openapi_document(),
    }
    paths = contract_export.openapi_document()["paths"]

    assert not [path for path in paths if re.search(r"setup|onboarding|activat", path)]
    assert not [text for text in _strings(artifacts) if "dms.env" in text]


def test_the_openapi_document_describes_errors_and_security_procedures() -> None:
    document = contract_export.openapi_document()

    assert {"session", "api_key"} <= set(document["components"]["securitySchemes"])
    assert {"code", "message", "correlation_id"} <= set(document["components"]["schemas"]["ErrorBody"]["properties"])


def test_stored_openapi_document_matches_the_export() -> None:
    stored = json.loads((CONTRACTS / contract_export.OPENAPI_PATH).read_text(encoding="utf-8"))

    assert stored == json.loads(contract_export.dumps(contract_export.openapi_document()))


def test_the_openapi_export_is_reproducible() -> None:
    first = contract_export.dumps(contract_export.openapi_document())

    assert first == contract_export.dumps(contract_export.openapi_document())


def test_the_openapi_document_lists_the_mail_server_routes_and_the_recreate_apply_classes() -> None:
    document = contract_export.openapi_document()
    schemas = document["components"]["schemas"]

    assert {"/api/v1/mail-server/settings", "/api/v1/mail-server/adoption"} <= set(document["paths"])
    assert "post" in document["paths"]["/api/v1/mail-server/adoption/report-recreated"]
    assert {"mail_server_recreate", "mail_server_restart"} <= set(schemas["ApplyClass"]["enum"])
    assert {"value", "reset_to_default"} <= set(schemas["StageChange"]["properties"])
