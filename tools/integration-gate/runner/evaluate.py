#!/usr/bin/env python3
#
# tools/integration-gate/runner/evaluate.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Gate verdict from a runner report (requirement 47.5).

Usage: PYTHONPATH=tools/integration-gate python3 -m runner.evaluate report.json
Exit codes: 0 passed, with or without limitation; 1 not passed; 2 invalid input.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from runner.report import SCHEMA_VERSION, Evidence, Status

PASSED = "bestanden"
PASSED_LIMITED = "bestanden mit Einschränkung"
NOT_PASSED = "nicht bestanden"

# Every listed variant needs its own proof, so a successful variant cannot hide a missing one.
CENTRAL_CASES: dict[str, tuple[str | None, ...]] = {
    "1": (None,),
    "2": (None,),
    "3": (None,),
    "4": (None,),
    "5": ("single-target", "multiple-recipients", "nested", "catch-all", "regex"),
    "6": (None,),
    "8": ("quota-change", "domain-first-entry", "crlf", "hook-protection", "symlink-confinement"),
    "9": ("reparse-and-probe", "quota-substring-collision", "alias-substring-collision"),
    "10": ("external-append", "concurrent-write", "external-update"),
}

# Requirement 47.12: these lock their own function and do not decide the gate.
CAPABILITY_ONLY = frozenset({("8", "domain-without-entries")})

NON_CENTRAL = ("7", "log-access")

CRITERIA: dict[str, tuple[tuple[str, str | None], ...]] = {
    "rights-limitation": (("8", "hook-protection"), ("8", "symlink-confinement")),
    "atomic-replacement": (
        ("3", None),
        ("4", None),
        ("6", None),
        ("8", "quota-change"),
        ("10", "external-update"),
    ),
    "write-coordination": (("10", "concurrent-write"), ("10", "external-update")),
}


def _alternative(affects: tuple[str, ...], measure: str, risk: str, changes: str) -> dict:
    return {
        "affects": affects,
        "measure": measure,
        "residual_risk": risk,
        "requirement_changes": changes,
        "tested": False,
    }


ALTERNATIVES = (
    _alternative(
        ("1",),
        "Operator declares the DMS version in the deployment export; behaviour probes check it",
        "A wrong or stale declaration selects the wrong adapter",
        "13.1, 45.6, 47.2",
    ),
    _alternative(
        ("1",),
        "Read-only access to the Docker log API through a filtering proxy",
        "Additional privileged component; the welcome line is a banner, not a version interface",
        "4.4, 12.3; design A.4",
    ),
    _alternative(
        ("8", "rights-limitation"),
        "Narrow restricted execution channel into DMS instead of shared files",
        "Needs a service or privilege on the DMS side",
        "3.5, 12.4",
    ),
    _alternative(
        ("8", "rights-limitation", "atomic-replacement"),
        "Different mount model, for example single-file bind mounts",
        "Stale inode or no atomic rename; DMS may still follow links",
        "none if proven (12.11)",
    ),
    _alternative(
        ("9",),
        "Reject mailbox addresses and aliases that are substrings of other addresses",
        "Entries written outside the manager can still collide",
        "limits 16 to 18",
    ),
    _alternative(
        ("10", "write-coordination", "atomic-replacement"),
        "Exclusive write window: only the manager changes the configuration",
        "Not technically enforced; a violation loses changes silently",
        "none for the window itself (14.13); 44 drift handling stays",
    ),
)


def _text(value: object) -> str | None:
    """The value if it is a string, else None, so an unhashable value cannot raise."""
    return value if isinstance(value, str) else None


def _open_window(result: dict) -> bool:
    """A limitation starting with 'open window' names a risk that keeps its criterion unproven."""
    return any(str(text).lower().startswith("open window") for text in result.get("limitations") or ())


def _proven(result: dict) -> bool:
    return (
        result.get("status") == Status.SUCCEEDED
        and result.get("evidence") == Evidence.PROVEN
        and any(str(text).strip() for text in result.get("observations") or ())
    )


def _finding(key: tuple[str, str | None], results: Sequence[dict]) -> dict | None:
    """The gap for one required case, or None if every matching result is proven."""
    matching = [r for r in results if (r.get("operation"), r.get("variant")) == key]
    if matching and all(map(_proven, matching)):
        return None
    result = next((r for r in matching if not _proven(r)), {})
    return {
        "operation": key[0],
        "variant": key[1],
        "status": result.get("status", "fehlt"),
        "evidence": result.get("evidence", Evidence.UNVERIFIED),
        "cause": result.get("cause") or "no proof in the report",
    }


class UnsupportedSchemaError(ValueError):
    def __init__(self) -> None:
        super().__init__("unsupported report schema")


class InvalidVersionError(ValueError):
    def __init__(self) -> None:
        super().__init__("invalid DMS version in report")


class MissingResultsError(ValueError):
    def __init__(self) -> None:
        super().__init__("report has no result list")


def evaluate(report: dict) -> dict:
    """Derive the gate verdict.

    Raises:
        ValueError: the report does not follow the runner's schema.
    """
    if not isinstance(report, dict) or report.get("schema_version") != SCHEMA_VERSION:
        raise UnsupportedSchemaError
    version, results = report.get("requested_dms_version"), report.get("results")
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise InvalidVersionError
    if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
        raise MissingResultsError

    # A non-string operation or variant must not reach the hashing below.
    results = [{**r, "operation": _text(r.get("operation")), "variant": _text(r.get("variant"))} for r in results]
    required = [(op, variant) for op, variants in CENTRAL_CASES.items() for variant in variants]
    # Variants the list does not know yet count as well.
    required += sorted(
        {
            key
            for r in results
            if (key := (r.get("operation"), r.get("variant")))[0] in CENTRAL_CASES
            and key not in required
            and key not in CAPABILITY_ONLY
        },
        key=str,
    )
    affected = [f for key in required if (f := _finding(key, results))]
    criteria = {}
    for name, keys in CRITERIA.items():
        gaps = [
            f"{op}/{variant or '-'}"
            for op, variant in keys
            if _finding((op, variant), results)
            or any(_open_window(r) for r in results if (r.get("operation"), r.get("variant")) == (op, variant))
        ]
        criteria[name] = {"proven": not gaps, "unproven_cases": gaps}

    limitations = [
        f
        for r in results
        if (r.get("operation"), r.get("variant")) in CAPABILITY_ONLY
        if (f := _finding((r["operation"], r.get("variant")), [r]))
    ]
    for operation in NON_CENTRAL:
        variants = [r.get("variant") for r in results if r.get("operation") == operation]
        limitations += [f for variant in variants or [None] if (f := _finding((operation, variant), results))]
    limitations += [
        f for r in results if r.get("operation") == "channels" if (f := _finding(("channels", r.get("variant")), [r]))
    ]

    passed = not affected and all(c["proven"] for c in criteria.values())
    verdict = NOT_PASSED if not passed else PASSED_LIMITED if limitations else PASSED
    open_items = {f["operation"] for f in affected} | {
        name for name, criterion in criteria.items() if not criterion["proven"]
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "dms_version": version,
        "verdict": verdict,
        "adr_001": "bestätigbar" if passed else "vorläufig",
        "affected_operations": sorted({f["operation"] for f in affected}, key=int),
        "findings": affected,
        "criteria": criteria,
        "limitations": limitations,
        "alternatives": [a for a in ALTERNATIVES if open_items & set(a["affects"])],
        "results": results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate an integration gate report.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path(".agents/contracts/integration"))
    parser.add_argument("--note", action="append", default=[], help="how the run was produced")
    args = parser.parse_args(argv)
    try:
        result = evaluate(json.loads(args.report.read_text(encoding="utf-8")))
        result["run_notes"] = args.note
        args.output_dir.mkdir(parents=True, exist_ok=True)
        target = args.output_dir / f"gate-result-{result['dms_version']}.json"
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        print(f"gate: evaluation error: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(f"gate: {result['verdict']}; result written to {target}")
    return int(result["verdict"] == NOT_PASSED)


if __name__ == "__main__":
    sys.exit(main())
