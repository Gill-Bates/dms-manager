#!/usr/bin/env python3
#
# tools/browser_coverage.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Prove from the Playwright reports which browser combinations really ran, and fail on every missing one.

Evidence is the JSON report of each CI job (primary) and its JUnit report (cross-check). A declared matrix, a
job name or a green job conclusion is never evidence. Two sets are compared with tools/browser_matrix.py:

- jobs: browser x suite x shard; each needs its artifact, a clean report and a JUnit report;
- responsive cases: browser x width x theme (System under both OS preferences). A case counts once per test
  that carries exactly one `dms-case` annotation `w=<width>;theme=<theme>[;os=<scheme>]`, the same text as
  title suffix `[w=.. theme=.. os=..]` and the tag `@matrix`, in a responsive-suite job, whose result is
  `expected` and whose last attempt passed. Skipped, failed, interrupted, timed-out and flaky tests do not count.

A missing case, a duplicate, an unexpected case, a malformed annotation or a JSON/JUnit disagreement fails. With
--incomplete (token-dependent run without the token) every combination is named as incomplete and the exit is 0.
Exit 1 on any problem; every line names the combination as browser/suite/shard or browser/width/theme/os.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple
from xml.parsers import expat

import browser_matrix as matrix
import browser_shards as shards

EXIT_INCOMPLETE = 1
ANNOTATION = "dms-case"
MATRIX_TAGS = frozenset({"matrix", "@matrix"})
JUNIT_GLOB = "junit-*.xml"
NOTE = re.compile(r"w=(\d+);theme=(light|dark|system)(?:;os=(light|dark))?")
TITLE_NOTE = re.compile(r"\[w=(\d+) theme=(light|dark|system)(?: os=(light|dark))?\]$")
UNSAFE = re.compile(r"[^A-Za-z0-9 _.\[\]=;/:,()'-]")
MAX_TEXT = 400


def label(case: matrix.Case) -> str:
    return f"{case.browser}/{case.width}/{case.theme}/{case.os_scheme or 'none'}"


def _clean(text: object) -> str:
    """Report text is data, never a workflow command: keep a safe alphabet and a bounded length."""
    return UNSAFE.sub("?", str(text))[:MAX_TEXT]


def _case(browser: str, groups: tuple[str | None, ...]) -> matrix.Case | None:
    width, theme, scheme = groups
    if theme is None or width is None or (theme == "system") != (scheme is not None):
        return None
    return matrix.Case(browser, int(width), theme, scheme)


@dataclass
class Evidence:
    """What one job's reports show: passed case tests, case tests seen without a pass, and problems."""

    executed: Counter[matrix.Case] = field(default_factory=Counter)
    not_run: dict[matrix.Case, list[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _walk(suites: Any, inherited: str = "") -> Iterator[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Yield (file, spec, test) of every test in a JSON report."""
    for suite in suites if isinstance(suites, list) else []:
        if not isinstance(suite, dict):
            continue
        file = suite["file"] if isinstance(suite.get("file"), str) else inherited
        for spec in suite.get("specs") or []:
            if not isinstance(spec, dict):
                continue
            spec_file = spec["file"] if isinstance(spec.get("file"), str) else file
            for test in spec.get("tests") or []:
                if isinstance(test, dict):
                    yield spec_file, spec, test
        yield from _walk(suite.get("suites"), file)


def _passed(test: dict[str, Any]) -> bool:
    """A test ran and passed: expected result, expected to pass, and the last attempt passed."""
    results = test.get("results")
    last = results[-1] if isinstance(results, list) and results else None
    return (
        test.get("status") == "expected"
        and test.get("expectedStatus") == "passed"
        and isinstance(last, dict)
        and last.get("status") == "passed"
    )


def _status(test: dict[str, Any]) -> str:
    return _clean(test.get("status") or "unknown")


class _Candidate(NamedTuple):
    spec: dict[str, Any]
    test: dict[str, Any]
    note: dict[str, Any]
    tagged: bool
    where: str


def json_evidence(report: dict[str, Any], job: matrix.Job) -> Evidence:
    evidence = Evidence()
    for file, spec, test in _walk(report.get("suites")):
        if test.get("projectName") != job.browser:
            continue
        notes = [
            note for note in test.get("annotations") or [] if isinstance(note, dict) and note.get("type") == ANNOTATION
        ]
        tagged = bool(MATRIX_TAGS & {str(tag) for tag in spec.get("tags") or []})
        if not notes and not tagged:
            continue
        where = f"{_clean(file)}: {_clean(spec.get('title'))}"
        if job.suite != matrix.RESPONSIVE:
            evidence.problems.append(f"case test outside the responsive suite: {where}")
        elif len(notes) != 1:
            evidence.problems.append(f"case test needs exactly one {ANNOTATION} annotation: {where}")
        else:
            _count_case(evidence, job, _Candidate(spec, test, notes[0], tagged, where))
    return evidence


def _count_case(evidence: Evidence, job: matrix.Job, found: _Candidate) -> None:
    match = NOTE.fullmatch(str(found.note.get("description")))
    case = _case(job.browser, match.groups()) if match else None
    if case is None or case not in matrix.responsive_cases((job.browser,)):
        evidence.problems.append(f"{ANNOTATION} annotation is not a required case: {found.where}")
        return
    suffix = TITLE_NOTE.search(str(found.spec.get("title")))
    if suffix is None or _case(job.browser, suffix.groups()) != case:
        evidence.problems.append(f"title suffix and {ANNOTATION} annotation differ or are missing: {found.where}")
    if not found.tagged:
        evidence.problems.append(f"case test lacks the @matrix tag: {found.where}")
    if _passed(found.test):
        evidence.executed[case] += 1
    else:
        evidence.not_run.setdefault(case, []).append(_status(found.test))


class _Junit:
    """Collects the root counters and, per testcase, the hostname, case annotations and result child tags."""

    OUTCOME_TAGS = frozenset({"failure", "error", "skipped"})

    def __init__(self) -> None:
        self.root: dict[str, str] = {}
        self.cases: list[tuple[str, list[str], set[str]]] = []
        self._host = ""
        self._current: tuple[str, list[str], set[str]] | None = None

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if name == "testsuites":
            self.root = dict(attrs)
        elif name == "testsuite":
            self._host = attrs.get("hostname", "")
        elif name == "testcase":
            self._current = (self._host, [], set())
            self.cases.append(self._current)
        elif self._current is not None and name == "property" and attrs.get("name") == ANNOTATION:
            self._current[1].append(attrs.get("value", ""))
        elif self._current is not None and name in self.OUTCOME_TAGS:
            self._current[2].add(name)

    def end(self, name: str) -> None:
        if name == "testcase":
            self._current = None


def junit_cases(path: Path, job: matrix.Job) -> tuple[Counter[matrix.Case], list[str]]:
    """Passed case tests of the job's project in a JUnit report (a failure, error or skip child means not passed)."""
    handler = _Junit()
    parser = expat.ParserCreate()
    parser.StartElementHandler, parser.EndElementHandler = handler.start, handler.end
    try:
        parser.Parse(path.read_bytes(), True)
    except (OSError, expat.ExpatError) as error:
        return Counter(), [f"JUnit report is unreadable: {error.__class__.__name__}"]
    problems = [
        f"JUnit report counts {attribute}={_clean(handler.root.get(attribute, '0'))}"
        for attribute in ("failures", "errors")
        if handler.root.get(attribute, "0") != "0"
    ]
    cases: Counter[matrix.Case] = Counter()
    for host, notes, outcomes in handler.cases:
        match = NOTE.fullmatch(notes[0]) if host == job.browser and len(notes) == 1 else None
        case = _case(job.browser, match.groups()) if match else None
        if case is not None and not outcomes:
            cases[case] += 1
    return cases, problems


def job_label(job: matrix.Job) -> str:
    return f"{job.browser}/{job.suite}/{job.shard}"


@dataclass
class Result:
    jobs_executed: int = 0
    cases_executed: int = 0
    lines: list[str] = field(default_factory=list)
    failed: bool = False


def _one_json(directory: Path) -> dict[str, Any] | None:
    reports = sorted(directory.rglob(shards.RESULT_GLOB))
    if len(reports) != 1:
        return None
    try:
        report = json.loads(reports[0].read_text(encoding="utf-8"))
    except shards.UNREADABLE_REPORT:
        return None
    return report if isinstance(report, dict) else None


def _job_evidence(directory: Path, job: matrix.Job) -> tuple[Evidence, list[str]]:
    """Job-level reasons first (shared checks of browser_shards), then the case evidence of the reports."""
    reasons = shards.check_shard(directory, job.browser, job.shard, job.total, job.suite)
    junit = sorted(directory.rglob(JUNIT_GLOB))
    if len(junit) != 1:
        reasons.append(f"expected exactly one {JUNIT_GLOB} report, found {len(junit)}")
    report = _one_json(directory)
    evidence = json_evidence(report, job) if report is not None else Evidence()
    if len(junit) == 1 and report is not None:
        from_junit, junit_problems = junit_cases(junit[0], job)
        reasons.extend(junit_problems)
        if from_junit != evidence.executed:
            only_json = sorted(label(c) for c in evidence.executed - from_junit)
            only_junit = sorted(label(c) for c in from_junit - evidence.executed)
            reasons.append(f"JSON and JUnit disagree on executed cases: only JSON {only_json}, only JUnit {only_junit}")
    reasons.extend(evidence.problems)
    return evidence, reasons


def check(results: Path, total: int) -> Result:
    required_jobs = matrix.jobs(total=total)
    required_cases = set(matrix.responsive_cases())
    executed: Counter[matrix.Case] = Counter()
    not_run: dict[matrix.Case, list[str]] = {}
    out = Result()
    for job in required_jobs:
        directory = results / job.name
        if not directory.is_dir():
            out.lines.append(f"MISSING job {job_label(job)}: result artifact {job.name} is missing")
            continue
        evidence, reasons = _job_evidence(directory, job)
        out.lines.extend(f"FAILED job {job_label(job)}: {_clean(reason)}" for reason in reasons)
        if not reasons:
            out.jobs_executed += 1
            executed.update(evidence.executed)
        for case, statuses in evidence.not_run.items():
            not_run.setdefault(case, []).extend(statuses)
    for case in sorted(required_cases - set(executed)):
        seen = f" (seen without a pass: {', '.join(sorted(set(not_run[case])))})" if case in not_run else ""
        out.lines.append(f"MISSING case {label(case)}{seen}")
    out.lines.extend(f"DUPLICATE case {label(c)} executed {n} times" for c, n in sorted(executed.items()) if n > 1)
    out.lines.extend(
        f"UNEXPECTED case {label(c)} is not in the required set" for c in sorted(set(executed) - required_cases)
    )
    if sum(executed.values()) != len(required_cases):
        out.lines.append(f"COUNT {sum(executed.values())} case test(s) executed, {len(required_cases)} required")
    out.cases_executed = len(required_cases & set(executed))
    out.failed = bool(out.lines)
    required = len(required_jobs) + len(required_cases)
    done = out.jobs_executed + out.cases_executed
    out.lines.append(
        f"SUMMARY required={required} executed={done} missing={required - done} "
        f"(jobs {out.jobs_executed}/{len(required_jobs)}, cases {out.cases_executed}/{len(required_cases)})"
    )
    return out


def incomplete(total: int) -> Result:
    """A token-dependent run without the token executed nothing: name every combination, fail none."""
    jobs, cases = matrix.jobs(total=total), matrix.responsive_cases()
    lines = [f"INCOMPLETE job {job_label(job)}: not executed without the private-library token" for job in jobs]
    lines += [f"INCOMPLETE case {label(case)}: not executed without the private-library token" for case in cases]
    lines.append(
        f"SUMMARY required={len(jobs) + len(cases)} executed=0 missing=0 incomplete={len(jobs) + len(cases)} "
        "(partial check, not a full acceptance)"
    )
    return Result(lines=lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prove from the Playwright reports which combinations ran.")
    parser.add_argument("results", type=Path, nargs="?", help="directory holding one downloaded artifact per job")
    parser.add_argument("--shards", type=int, default=matrix.SHARDS, help="shards per engine and suite")
    parser.add_argument("--incomplete", action="store_true", help="name every combination as incomplete, exit 0")
    parser.add_argument("--summary", type=Path, help="append the output as a fenced block to this file")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.shards < 1 or (not args.incomplete and (args.results is None or not args.results.is_dir())):
        print("ERROR: the gate needs an existing RESULTS directory and --shards of at least 1", file=sys.stderr)
        return EXIT_INCOMPLETE
    result = incomplete(args.shards) if args.incomplete else check(args.results, args.shards)
    text = "\n".join(result.lines)
    print(text)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(f"### Browser coverage\n```\n{text}\n```\n")
    return EXIT_INCOMPLETE if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
