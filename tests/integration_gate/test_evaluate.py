#!/usr/bin/env python3
#
# tests/integration_gate/test_evaluate.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "tools" / "integration-gate"))

from runner import evaluate as gate

# Exit status of main() for an unreadable or rejected report.
_EXIT_ERROR = 2


def _result(operation, variant=None, status="erfolgreich", evidence="nachgewiesen", seen=("seen",)):
    return {
        "operation": operation,
        "variant": variant,
        "status": status,
        "evidence": evidence,
        "observations": list(seen),
        "cause": None,
    }


def _complete():
    results = [_result(op, v) for op, variants in gate.CENTRAL_CASES.items() for v in variants]
    return [*results, _result("7"), _result("log-access", "shared-volume")]


def _evaluate(results):
    return gate.evaluate({"schema_version": 1, "requested_dms_version": "17.0.0", "results": results})


def _without(operation, variant=None):
    return [r for r in _complete() if (r["operation"], r["variant"]) != (operation, variant)]


def test_all_proofs_pass():
    result = _evaluate(_complete())
    assert result["verdict"] == gate.PASSED
    assert not result["alternatives"]


@pytest.mark.parametrize(
    ("operation", "variant"),
    [(op, v) for op, variants in gate.CENTRAL_CASES.items() for v in variants],
)
def test_missing_central_case_fails(operation, variant):
    result = _evaluate(_without(operation, variant))
    assert result["verdict"] == gate.NOT_PASSED
    assert result["affected_operations"] == [operation]
    assert result["adr_001"] == "vorläufig"


@pytest.mark.parametrize(
    ("criterion", "operation", "variant"),
    [
        ("rights-limitation", "8", "hook-protection"),
        ("rights-limitation", "8", "symlink-confinement"),
        ("atomic-replacement", "8", "quota-change"),
        ("write-coordination", "10", "concurrent-write"),
    ],
)
def test_missing_safety_proof_fails(criterion, operation, variant):
    result = _evaluate(_without(operation, variant))
    assert result["verdict"] == gate.NOT_PASSED
    assert not result["criteria"][criterion]["proven"]
    assert result["alternatives"]


@pytest.mark.parametrize("variant", ["alias-substring-collision", "not-yet-listed"])
def test_successful_variant_does_not_mask_a_failed_one(variant):
    failed = _result("9", variant, status="fehlgeschlagen", evidence="nicht verifiziert")
    result = _evaluate([*_without("9", variant), failed])
    assert result["verdict"] == gate.NOT_PASSED
    assert [f["variant"] for f in result["findings"]] == [variant]


@pytest.mark.parametrize("operation", ["7", "log-access"])
def test_missing_non_central_operation_is_a_limitation(operation):
    results = [r for r in _complete() if r["operation"] != operation]
    result = _evaluate(results)
    assert result["verdict"] == gate.PASSED_LIMITED
    assert [f["operation"] for f in result["limitations"]] == [operation]


def test_empty_domain_only_limits_its_capability():
    empty = _result("8", "domain-without-entries", "nicht unterstützt", "nicht realisierbar")
    assert _evaluate([*_complete(), empty])["verdict"] == gate.PASSED_LIMITED


@pytest.mark.parametrize(
    "unproven",
    [
        _result("3", evidence="nicht verifiziert"),
        _result("3", seen=()),
        _result("3", status="nicht unterstützt"),
    ],
)
def test_existence_without_observed_proof_does_not_count(unproven):
    command = _result("channels", "setup")
    result = _evaluate([*_without("3"), unproven, command])
    assert result["verdict"] == gate.NOT_PASSED
    assert result["affected_operations"] == ["3"]


def test_cli_writes_result_and_signals_verdict(tmp_path):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"schema_version": 1, "requested_dms_version": "17.0.0", "results": []}))
    assert gate.main([str(report), "--output-dir", str(tmp_path)]) == 1
    written = json.loads((tmp_path / "gate-result-17.0.0.json").read_text(encoding="utf-8"))
    assert written["verdict"] == gate.NOT_PASSED


def test_cli_rejects_a_version_that_would_leave_the_output_directory(tmp_path):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"schema_version": 1, "requested_dms_version": "../x", "results": []}))
    assert gate.main([str(report), "--output-dir", str(tmp_path)]) == _EXIT_ERROR


@pytest.mark.parametrize("bad", [["1"], {"a": 1}, 7])
def test_unhashable_operation_or_variant_is_not_a_crash(bad):
    results = [*_complete(), _result(bad), _result("8", bad)]
    assert _evaluate(results)["verdict"] in {gate.PASSED, gate.PASSED_LIMITED, gate.NOT_PASSED}


def test_an_open_window_keeps_the_criterion_unproven():
    results = _complete()
    for result in results:
        if (result["operation"], result["variant"]) == ("10", "concurrent-write"):
            result["limitations"] = ["Open window: a foreign write between compare and rename is lost"]
    outcome = _evaluate(results)
    assert not outcome["criteria"]["write-coordination"]["proven"]
    assert outcome["verdict"] == gate.NOT_PASSED
