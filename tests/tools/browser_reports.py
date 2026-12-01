#!/usr/bin/env python3
#
# tests/tools/browser_reports.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Build a synthetic Playwright report directory for tools/browser_coverage.py (demonstration and tests).

python3 tests/tools/browser_reports.py OUTDIR [--omit CASE] [--skip CASE] [--fail CASE] [--duplicate CASE]
    [--flaky CASE] [--drop-job JOB] [--no-junit JOB] [--junit-skip CASE]
A CASE is browser/width/theme/os-or-none (for example chromium/320/system/dark); a JOB is browser/suite/shard.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import quoteattr

import browser_matrix as matrix

OUTCOMES = {"skip": ("skipped", "skipped"), "fail": ("unexpected", "failed"), "flaky": ("flaky", "passed")}


def label(case: matrix.Case) -> str:
    return f"{case.browser}/{case.width}/{case.theme}/{case.os_scheme or 'none'}"


def note(case: matrix.Case) -> str:
    return f"w={case.width};theme={case.theme}" + (f";os={case.os_scheme}" if case.os_scheme else "")


def title(case: matrix.Case) -> str:
    return f"no overflow [w={case.width} theme={case.theme}" + (f" os={case.os_scheme}]" if case.os_scheme else "]")


def _test(browser: str, status: str, result: str, annotations: list[dict[str, str]]) -> dict:
    return {
        "annotations": annotations,
        "expectedStatus": "skipped" if status == "skipped" else "passed",
        "projectName": browser,
        "results": [{"status": result, "retry": 0}],
        "status": status,
    }


def _spec(file: str, name: str, tags: list[str], test: dict) -> dict:
    return {"title": name, "file": file, "tags": tags, "tests": [test]}


def _case_entries(case: matrix.Case, flags: dict[str, set[str]]) -> tuple[list[dict], list[str]]:
    """Playwright specs and JUnit testcases of one case under the requested defects."""
    tag = label(case)
    status, result = "expected", "passed"
    for flag, outcome in OUTCOMES.items():
        if tag in flags.get(flag, set()):
            status, result = outcome
    annotation = [{"type": "dms-case", "description": note(case)}]
    spec = _spec(
        "design-contract/matrix.spec.mjs", title(case), ["matrix"], _test(case.browser, status, result, annotation)
    )
    child = "<failure></failure>" if status == "unexpected" else ""
    if status == "skipped" or tag in flags.get("junit_skip", set()):
        child = "<skipped></skipped>"
    props = f'<properties><property name="dms-case" value="{note(case)}"></property></properties>'
    case_xml = f"<testcase name={quoteattr(title(case))}>{props}{child}</testcase>"
    copies = 2 if tag in flags.get("duplicate", set()) else 1
    return [spec] * copies, [case_xml] * copies


def _job_content(job: matrix.Job, cases: list[matrix.Case], flags: dict[str, set[str]]) -> tuple[list[dict], list[str]]:
    if job.suite == matrix.FUNCTIONAL:
        spec = _spec("login.spec.mjs", "login works", [], _test(job.browser, "expected", "passed", []))
        return [spec], ['<testcase name="login works" classname="login.spec.mjs"></testcase>']
    specs: list[dict] = []
    xml: list[str] = []
    for case in cases:
        if label(case) not in flags.get("omit", set()):
            more_specs, more_xml = _case_entries(case, flags)
            specs += more_specs
            xml += more_xml
    return specs, xml


def _write_job(directory: Path, job: matrix.Job, specs: list[dict], xml: list[str], with_junit: bool) -> None:
    directory.mkdir(parents=True)
    setup = _spec("auth.setup.mjs", "sign in", [], _test(f"setup-{job.browser}", "expected", "passed", []))
    stats = {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0}
    for spec in specs:
        stats[spec["tests"][0]["status"]] += 1
    report = {
        "config": {
            "projects": [{"name": job.browser}, {"name": f"setup-{job.browser}"}],
            "shard": {"current": job.shard, "total": job.total},
        },
        "stats": stats,
        "errors": [],
        "suites": [{"title": "s", "file": "auth.setup.mjs", "specs": [setup]}, {"title": "t", "specs": specs}],
    }
    (directory / "results-8765.json").write_text(json.dumps(report), encoding="utf-8")
    if with_junit:
        failures = sum("<failure>" in entry for entry in xml)
        suite = f'<testsuite name="x" hostname="{job.browser}">{"".join(xml)}</testsuite>'
        junit = f'<testsuites tests="{len(xml)}" failures="{failures}" errors="0">{suite}</testsuites>'
        (directory / "junit-8765.xml").write_text(junit, encoding="utf-8")


def build(out: Path, **flags: set[str]) -> None:
    by_job: dict[tuple[str, int], list[matrix.Case]] = defaultdict(list)
    for index, case in enumerate(matrix.responsive_cases()):
        by_job[(case.browser, index % matrix.SHARDS + 1)].append(case)
    for job in matrix.jobs():
        name = f"{job.browser}/{job.suite}/{job.shard}"
        if name in flags.get("drop_job", set()):
            continue
        specs, xml = _job_content(job, by_job[(job.browser, job.shard)], flags)
        _write_job(out / job.name / "playwright-report", job, specs, xml, name not in flags.get("no_junit", set()))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    for flag in ("omit", "skip", "fail", "duplicate", "flaky", "drop-job", "no-junit", "junit-skip"):
        parser.add_argument(f"--{flag}", action="append", default=[])
    args = parser.parse_args()
    build(args.out, **{key: set(value) for key, value in vars(args).items() if key != "out"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
