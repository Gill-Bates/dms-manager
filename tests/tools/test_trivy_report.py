#!/usr/bin/env python3
#
# tests/tools/test_trivy_report.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/trivy_report.py: a Trivy scan is clean only with proven coverage."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from trivy_report import EXIT_CONFIG, EXIT_COVERAGE, EXIT_FINDINGS, main

IMAGE_ID = "sha256:" + "a" * 64
IMAGE_ARGS = ["--class", "os-pkgs", "--class", "lang-pkgs", "--package", "libc6", "--package", "fastapi"]
IDENTITY_ARGS = ["--artifact-type", "container_image", "--artifact-name", "dms-manager:scan", "--image-id", IMAGE_ID]


def image_report() -> dict[str, Any]:
    return {
        "SchemaVersion": 2,
        "ArtifactName": "dms-manager:scan",
        "ArtifactType": "container_image",
        "Metadata": {"ImageID": IMAGE_ID, "RepoTags": ["dms-manager:scan"]},
        "Results": [
            {"Target": "dms-manager:scan (debian 13.0)", "Class": "os-pkgs", "Packages": [{"Name": "libc6"}]},
            {"Target": "Python", "Class": "lang-pkgs", "Packages": [{"Name": "fastapi"}]},
        ],
    }


def lock_report() -> dict[str, Any]:
    return {
        "SchemaVersion": 2,
        "Results": [{"Target": "uv.lock", "Class": "lang-pkgs", "Packages": [{"Name": "fastapi"}]}],
    }


def run(tmp_path: Path, report: Any, args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    path = tmp_path / "report.json"
    path.write_text(report if isinstance(report, str) else json.dumps(report), encoding="utf-8")
    defaults = [] if "--class" in args else ["--class", "lang-pkgs"]
    defaults += [] if "--package" in args else ["--package", "fastapi"]
    code = main([str(path), *args, *defaults])
    return code, capsys.readouterr().err


def test_covered_clean_image_report_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(image_report()), encoding="utf-8")
    assert main([str(path), *IMAGE_ARGS, *IDENTITY_ARGS]) == 0
    assert "no HIGH or CRITICAL" in capsys.readouterr().out


def test_covered_clean_lock_report_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _ = run(
        tmp_path, lock_report(), ["--class", "lang-pkgs", "--target", "uv.lock", "--package", "fastapi"], capsys
    )
    assert code == 0


def test_missing_report_fails_as_unproven_coverage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "absent.json"), "--class", "lang-pkgs", "--package", "fastapi"]) == EXIT_COVERAGE
    assert "cannot read report" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "not valid JSON"),
        ("{", "not valid JSON"),
        ("[]", "root must be an object"),
        ("null", "root must be an object"),
        ('{"SchemaVersion": 99, "Results": [{}]}', "SchemaVersion"),
        ('{"Results": [{}]}', "SchemaVersion"),
        ('{"SchemaVersion": true, "Results": [{}]}', "SchemaVersion"),
    ],
)
def test_unusable_reports_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str, message: str) -> None:
    code, error = run(tmp_path, content, [], capsys)
    assert code == EXIT_COVERAGE
    assert message in error


@pytest.mark.parametrize("results", [None, [], {}, ["text"]])
def test_reports_without_usable_results_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str], results: Any) -> None:
    code, error = run(tmp_path, {"SchemaVersion": 2, "Results": results}, [], capsys)
    assert code == EXIT_COVERAGE
    assert "Results" in error


def test_results_without_class_or_target_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, error = run(tmp_path, {"SchemaVersion": 2, "Results": [{"Class": "lang-pkgs"}]}, [], capsys)
    assert code == EXIT_COVERAGE
    assert "requires a scanner Class and a Target" in error


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (
            lambda r: r.update(ArtifactName="other:tag", Metadata={"ImageID": IMAGE_ID, "RepoTags": ["other:tag"]}),
            "expected artifact",
        ),
        (lambda r: r.update(ArtifactType="filesystem"), "artifact type"),
        (lambda r: r["Metadata"].update(ImageID="sha256:" + "b" * 64), "ImageID"),
        (lambda r: r["Metadata"].pop("ImageID"), "ImageID"),
        (lambda r: r["Results"].pop(1), "scanner classes: lang-pkgs"),
        (lambda r: r["Results"][1].update(Packages=[]), "no packages recognized for scanner classes: lang-pkgs"),
        (lambda r: r["Results"][1].update(Packages=[{"Name": "other"}]), "missing expected packages: fastapi"),
    ],
)
def test_wrong_or_uncovered_image_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mutation: Any, message: str
) -> None:
    report = copy.deepcopy(image_report())
    mutation(report)
    code, error = run(tmp_path, report, IMAGE_ARGS + IDENTITY_ARGS, capsys)
    assert code == EXIT_COVERAGE
    assert message in error


def test_empty_package_lists_never_count_as_clean(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = {"SchemaVersion": 2, "Results": [{"Target": "uv.lock", "Class": "lang-pkgs", "Packages": []}]}
    code, error = run(tmp_path, report, [], capsys)
    assert code == EXIT_COVERAGE
    assert "no packages" in error


def test_wrong_scan_target_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, error = run(tmp_path, lock_report(), ["--target", "requirements.txt"], capsys)
    assert code == EXIT_COVERAGE
    assert "requirements.txt" in error


@pytest.mark.parametrize("severity", ["HIGH", "CRITICAL"])
def test_gated_findings_fail_with_their_own_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], severity: str
) -> None:
    report = lock_report()
    report["Results"][0]["Vulnerabilities"] = [{"VulnerabilityID": "CVE-2000-0001", "Severity": severity}]
    code, error = run(tmp_path, report, ["--class", "lang-pkgs"], capsys)
    assert code == EXIT_FINDINGS
    assert "found vulnerabilities" in error


def test_findings_outside_the_gate_do_not_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = lock_report()
    report["Results"][0]["Vulnerabilities"] = [{"Severity": "MEDIUM"}]
    assert run(tmp_path, report, [], capsys)[0] == 0


@pytest.mark.parametrize(
    "vulnerability", [{"VulnerabilityID": "CVE-2000-0001"}, {"Severity": "SEVERE"}, {"Severity": None}]
)
def test_a_vulnerability_without_a_valid_severity_is_unproven(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], vulnerability: dict[str, str | None]
) -> None:
    report = lock_report()
    report["Results"][0]["Vulnerabilities"] = [{"Severity": "LOW"}, vulnerability]
    code, error = run(tmp_path, report, [], capsys)
    assert code == EXIT_COVERAGE
    assert "valid Severity" in error


def test_failed_scan_with_clean_report_still_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, error = run(tmp_path, lock_report(), ["--scan-status", "1"], capsys)
    assert code == EXIT_COVERAGE
    assert "exited with status 1" in error


def test_malformed_vulnerability_list_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = lock_report()
    report["Results"][0]["Vulnerabilities"] = "none"
    code, error = run(tmp_path, report, [], capsys)
    assert code == EXIT_COVERAGE
    assert "Vulnerabilities" in error


@pytest.mark.parametrize("args", [[], ["--class", "lang-pkgs"], ["--package", "fastapi"]])
def test_missing_coverage_expectations_are_a_configuration_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(lock_report()), encoding="utf-8")
    assert main([str(path), *args]) == EXIT_CONFIG
    assert "configuration" in capsys.readouterr().err
