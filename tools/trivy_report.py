#!/usr/bin/env python3
#
# tools/trivy_report.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Prove from a Trivy JSON report that a scan covered its expected target before it may count as clean.
A missing, empty or malformed report, a vulnerability without a valid severity, an unexpected artifact,
missing scanner classes, targets or packages, and HIGH or CRITICAL findings all fail.
Exit 1 reports findings, exit 2 reports unproven coverage.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

SUPPORTED_SCHEMA_VERSIONS = frozenset({2})
GATED_SEVERITIES = frozenset({"HIGH", "CRITICAL"})
KNOWN_SEVERITIES = GATED_SEVERITIES | {"UNKNOWN", "LOW", "MEDIUM"}
EXIT_FINDINGS = 1
EXIT_COVERAGE = 2
EXIT_CONFIG = 3


class CoverageError(ValueError):
    """The report cannot prove that the scan covered what the gate claims."""


class FindingsError(ValueError):
    """The scan covered its target and found gated vulnerabilities."""


def _unproven(message: str) -> NoReturn:
    raise CoverageError(message)


def _found(message: str) -> NoReturn:
    raise FindingsError(message)


def _object_list(value: Any, what: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        _unproven(f"{what} must be a list of objects")
    return value


def load_report(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        _unproven(f"cannot read report {path.name}: {error.__class__.__name__}")
    try:
        report = json.loads(text)
    except json.JSONDecodeError as error:
        _unproven(f"report {path.name} is not valid JSON: {error.msg}")
    if not isinstance(report, dict):
        _unproven("report root must be an object")
    schema = report.get("SchemaVersion")
    if type(schema) is not int or schema not in SUPPORTED_SCHEMA_VERSIONS:
        _unproven(f"unsupported or missing Trivy SchemaVersion: {schema!r}")
    if not _object_list(report.get("Results"), "Results"):
        _unproven("report has no Results; the scanner processed no verifiable target")
    return report


@dataclass(frozen=True)
class Expectation:
    """What the gate claims the scan covered."""

    classes: frozenset[str] = field(default_factory=frozenset)
    targets: frozenset[str] = field(default_factory=frozenset)
    packages: frozenset[str] = field(default_factory=frozenset)
    artifact_type: str | None = None
    artifact_name: str | None = None
    image_id: str | None = None


def _check_artifact(report: dict[str, Any], expect: Expectation) -> None:
    metadata = report.get("Metadata") or {}
    if not isinstance(metadata, dict):
        _unproven("Metadata must be an object")
    if expect.artifact_type and report.get("ArtifactType") != expect.artifact_type:
        _unproven(f"artifact type is {report.get('ArtifactType')!r}, expected {expect.artifact_type!r}")
    if expect.artifact_name:
        names = [report.get("ArtifactName"), *(metadata.get("RepoTags") or [])]
        if expect.artifact_name not in names:
            _unproven(f"report does not identify expected artifact {expect.artifact_name!r}")
    if expect.image_id and metadata.get("ImageID") != expect.image_id:
        _unproven(f"report ImageID {metadata.get('ImageID')!r} differs from the built image {expect.image_id!r}")


def validate(report: dict[str, Any], expect: Expectation) -> tuple[int, int]:
    """Return (result count, package count) of a covered, finding-free report; raise otherwise."""
    _check_artifact(report, expect)
    seen_classes: dict[str, int] = {}
    seen_targets: set[str] = set()
    seen_packages: set[str] = set()
    findings = 0
    total_packages = 0
    results = _object_list(report.get("Results"), "Results")
    for result in results:
        scanner_class, target = result.get("Class"), result.get("Target")
        if not isinstance(scanner_class, str) or not scanner_class or not isinstance(target, str) or not target:
            _unproven("each result requires a scanner Class and a Target")
        listed = _object_list(result.get("Packages"), f"Packages of {target!r}")
        seen_targets.add(target)
        seen_classes[scanner_class] = seen_classes.get(scanner_class, 0) + len(listed)
        seen_packages.update(item["Name"] for item in listed if isinstance(item.get("Name"), str))
        total_packages += len(listed)
        vulnerabilities = _object_list(result.get("Vulnerabilities"), f"Vulnerabilities of {target!r}")
        if any(item.get("Severity") not in KNOWN_SEVERITIES for item in vulnerabilities):
            _unproven(f"Vulnerabilities of {target!r} hold an entry without a valid Severity")
        findings += sum(1 for item in vulnerabilities if item["Severity"] in GATED_SEVERITIES)
    missing_classes = sorted(expect.classes - seen_classes.keys())
    if missing_classes:
        _unproven(f"missing expected scanner classes: {', '.join(missing_classes)}")
    empty_classes = sorted(name for name in expect.classes if seen_classes[name] == 0)
    if empty_classes:
        _unproven(f"no packages recognized for scanner classes: {', '.join(empty_classes)}")
    if expect.targets - seen_targets:
        _unproven(f"missing expected scan targets: {', '.join(sorted(expect.targets - seen_targets))}")
    if total_packages == 0:
        _unproven("no packages were recognized; scan coverage is unproven")
    if expect.packages - seen_packages:
        _unproven(f"missing expected packages: {', '.join(sorted(expect.packages - seen_packages))}")
    if findings:
        _found(f"{findings} HIGH or CRITICAL vulnerabilities in the report")
    return len(results), total_packages


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument(
        "--class", dest="classes", action="append", default=[], help="expected scanner class (repeatable)"
    )
    parser.add_argument("--target", action="append", default=[], help="expected result target (repeatable)")
    parser.add_argument("--package", action="append", default=[], help="package name that must be listed (repeatable)")
    parser.add_argument("--artifact-type", help="expected ArtifactType, for example container_image")
    parser.add_argument("--artifact-name", help="expected image reference, matched exactly")
    parser.add_argument("--image-id", help="expected image ID of the artifact that was built in this run")
    parser.add_argument("--scan-status", type=int, default=0, help="exit status of the Trivy invocation")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.classes or not args.package:
        print("ERROR: configuration: at least one --class and one --package expectation is required", file=sys.stderr)
        return EXIT_CONFIG
    try:
        results, packages = validate(
            load_report(args.report),
            Expectation(
                classes=frozenset(args.classes),
                targets=frozenset(args.target),
                packages=frozenset(args.package),
                artifact_type=args.artifact_type,
                artifact_name=args.artifact_name,
                image_id=args.image_id,
            ),
        )
    except CoverageError as error:
        print(f"ERROR: Trivy coverage is not proven: {error}", file=sys.stderr)
        return EXIT_COVERAGE
    except FindingsError as error:
        print(f"ERROR: Trivy found vulnerabilities: {error}", file=sys.stderr)
        return EXIT_FINDINGS
    if args.scan_status != 0:
        print(
            f"ERROR: Trivy exited with status {args.scan_status} although the report shows no gated findings",
            file=sys.stderr,
        )
        return EXIT_COVERAGE
    print(f"Trivy scan covered {results} results and {packages} packages; no HIGH or CRITICAL vulnerabilities")
    return 0


if __name__ == "__main__":
    sys.exit(main())
