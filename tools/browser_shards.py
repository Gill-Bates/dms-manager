#!/usr/bin/env python3
#
# tools/browser_shards.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Prove that every required Playwright shard delivered a clean result before the browser gate may pass.
A missing shard directory, a missing, duplicate or unreadable JSON report, run-level errors, no executed
tests, and failed or flaky tests all fail, as does any skipped test except the engine skips declared in
tools/browser_matrix.py. Exit 1 lists every problem found.

A layer (a directory of specs below the test root, for example visual/) additionally needs an executed test
for each engine it is required on, summed over all shards. A skipped test of a layer, or a layer test on an
engine the layer is not required on, fails too.

With --suite the required jobs are engine x suite x shard (tools/browser_matrix.py): a shard report holding no
test at all, or a test of another suite, fails. --emit prints the required job combinations and the required
responsive cases for the coverage gate, --spec-args the Playwright file filters of one suite and --plan checks
by a Playwright dry run that no required shard is empty.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import browser_matrix as matrix

EXIT_INCOMPLETE = 1
RESULT_GLOB = "results-*.json"
# A tuple instead of `except A, B:`: the CI steps that run these tools may use a Python older than 3.14.
UNREADABLE_REPORT = (OSError, UnicodeError, json.JSONDecodeError)
LAYER_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def shard_name(browser: str, index: int, total: int, suite: str | None = None) -> str:
    if suite is None:
        return f"playwright-{browser}-shard-{index}-of-{total}"
    return matrix.Job(browser, suite, index, total).name


def _required(browsers: list[str], total: int, suites: list[str]) -> Iterator[tuple[str, str, int, str | None]]:
    """Yield (artifact name, engine, shard index, suite) of every required shard."""
    for browser in browsers:
        for suite in suites or [None]:
            if suite is not None and (browser, suite) in matrix.ABSENT_JOBS:
                continue
            for index in range(1, total + 1):
                yield shard_name(browser, index, total, suite), browser, index, suite


def _count(stats: dict[str, Any], key: str) -> int:
    value = stats.get(key)
    return value if type(value) is int else -1


def walk_tests(suites: Any, inherited: str = "") -> Iterator[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Yield (spec file below the test root, spec, test) of every test in a JSON report."""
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
        yield from walk_tests(suite.get("suites"), file)


def _project_names(suites: Any) -> set[str]:
    """Names of the projects whose tests ran, collected from the nested suites of a JSON report."""
    return {test["projectName"] for _, _, test in walk_tests(suites) if isinstance(test.get("projectName"), str)}


def _identity_problems(report: dict[str, Any], browser: str, index: int, total: int) -> list[str]:
    """Check that the report belongs to this engine and shard, not only that it is clean."""
    config = report.get("config")
    config = config if isinstance(config, dict) else {}
    problems: list[str] = []
    setup = f"setup-{browser}"
    configured = {p.get("name") for p in config.get("projects") or [] if isinstance(p, dict)}
    if configured != {browser, setup}:
        problems.append(f"report projects are {sorted(map(str, configured))}, expected [{setup!r}, {browser!r}]")
    shard = config.get("shard")
    if not isinstance(shard, dict) or (shard.get("current"), shard.get("total")) != (index, total):
        problems.append(f"report shard is {shard!r}, expected {index} of {total}")
    if browser not in _project_names(report.get("suites")):
        problems.append(f"report holds no executed test of project {browser!r}")
    return problems


def _suite_problems(report: dict[str, Any], suite: str, browser: str) -> list[str]:
    """A required shard must not be empty and must hold only tests of its suite; the sign-in setup is no suite test."""
    files = {file for file, project, _, _ in _tests(report.get("suites")) if project == browser}
    if not files:
        return [f"empty required shard: the report holds no test of suite {suite!r}"]
    foreign = sorted(file for file in files if matrix.suite_of(file) != suite)
    return [f"report holds tests of another suite than {suite!r}: {', '.join(foreign)}"] if foreign else []


def check_shard(directory: Path, browser: str, index: int, total: int, suite: str | None = None) -> list[str]:
    reports = sorted(directory.rglob(RESULT_GLOB))
    if len(reports) != 1:
        return [f"expected exactly one {RESULT_GLOB} report, found {len(reports)}"]
    try:
        report = json.loads(reports[0].read_text(encoding="utf-8"))
    except UNREADABLE_REPORT as error:
        return [f"report {reports[0].name} is unreadable: {error.__class__.__name__}"]
    stats = report.get("stats") if isinstance(report, dict) else None
    if not isinstance(stats, dict):
        return [f"report {reports[0].name} has no stats object"]
    problems = _identity_problems(report, browser, index, total)
    if suite is not None:
        problems.extend(_suite_problems(report, suite, browser))
    if report.get("errors"):
        problems.append(f"run-level errors reported: {len(report['errors'])}")
    if _count(stats, "expected") < 1:
        problems.append("no test passed or the pass count is invalid")
    problems.extend(f"{key} tests: {stats.get(key)!r}" for key in ("unexpected", "flaky") if _count(stats, key) != 0)
    undeclared = sorted(
        {
            file
            for file, project, status, title in _tests(report.get("suites"))
            if status == "skipped" and not matrix.is_declared_skip(file, project, title)
        }
    )
    if undeclared:
        problems.append(f"skipped tests outside the declared engine skips: {', '.join(undeclared)}")
    return problems


def check_shards(results: Path, browsers: list[str], total: int, suites: list[str] | None = None) -> list[str]:
    problems: list[str] = []
    for name, browser, index, suite in _required(browsers, total, suites or []):
        directory = results / name
        if not directory.is_dir():
            problems.append(f"{name}: result artifact is missing")
            continue
        problems.extend(f"{name}: {problem}" for problem in check_shard(directory, browser, index, total, suite))
    return problems


def _tests(suites: Any) -> Iterator[tuple[str, str, str, str]]:
    """Yield (spec file below the test root, project name, status, test title) of every test in a JSON report."""
    for file, spec, test in walk_tests(suites):
        if isinstance(test.get("projectName"), str):
            yield file, test["projectName"], str(test.get("status")), str(spec.get("title"))


def check_layers(
    results: Path, layers: dict[str, list[str]], browsers: list[str], total: int, suites: list[str] | None = None
) -> list[str]:
    """Count executed and skipped layer tests per engine over all shards; check_shard reports unreadable files."""
    executed: Counter[tuple[str, str]] = Counter()
    skipped: Counter[tuple[str, str]] = Counter()
    for name, _, _, _ in _required(browsers, total, suites or []):
        for path in sorted((results / name).rglob(RESULT_GLOB)):
            try:
                report = json.loads(path.read_text(encoding="utf-8"))
            except UNREADABLE_REPORT:
                continue
            for file, project, status, title in _tests(report.get("suites") if isinstance(report, dict) else None):
                for layer in layers:
                    if status == "skipped" and matrix.is_declared_skip(file, project, title):
                        continue
                    if project in browsers and matrix.in_dir(file, layer):
                        (skipped if status == "skipped" else executed)[(layer, project)] += 1
    problems: list[str] = []
    for layer, required in layers.items():
        for browser in browsers:
            ran, skips = executed[(layer, browser)], skipped[(layer, browser)]
            if browser in required and ran < 1:
                problems.append(f"layer {layer}: no executed test on {browser}")
            if browser not in required and ran + skips > 0:
                problems.append(
                    f"layer {layer}: {ran + skips} test(s) reported on {browser}, which the layer does not run on"
                )
            if skips:
                problems.append(f"layer {layer}: {skips} skipped test(s) on {browser}; a skip is not proof")
    return problems


def present_layers(
    spec_root: Path, layers: dict[str, list[str]], held: tuple[str, ...] = ()
) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """Split the layers into required ones with specs, notes for held ones, and problems for the rest."""
    present: dict[str, list[str]] = {}
    notes: list[str] = []
    problems: list[str] = []
    for layer, required in layers.items():
        if layer in held:
            notes.append(f"layer {layer}: {matrix.WAITING_STATE}, not executed (held out of the required set)")
        elif any((spec_root / layer).glob("**/*.spec.mjs")):
            present[layer] = required
        else:
            problems.append(f"layer {layer}: no specs below {spec_root / layer}, a required layer is missing")
    return present, notes, problems


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check that all required Playwright shards reported a clean result.")
    parser.add_argument("results", type=Path, nargs="?", help="directory holding one downloaded artifact per shard")
    parser.add_argument("--browser", action="append", default=[], help="required engine; repeat per engine")
    parser.add_argument("--shards", type=int, help="number of shards per engine")
    parser.add_argument(
        "--suite",
        action="append",
        choices=matrix.SUITES,
        default=[],
        help="required suite per engine; repeat per suite; names the artifacts engine-suite-shard",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--emit", choices=("jobs", "cases"), help="print the required CI jobs or responsive cases as JSON"
    )
    mode.add_argument("--spec-args", choices=matrix.SUITES, metavar="SUITE", help="print the file filters of a suite")
    mode.add_argument(
        "--plan",
        type=Path,
        metavar="LISTS",
        help="directory of `playwright test --list --reporter=json` reports named ENGINE-SUITE-(all|SHARD).json",
    )
    parser.add_argument(
        "--layer",
        action="append",
        default=[],
        metavar="NAME=ENGINE[,ENGINE]",
        help="spec directory below the test root and the engines it must run on; repeat per layer",
    )
    mode.add_argument(
        "--visual-state",
        action="store_true",
        help=f"print 'released' or '{matrix.WAITING_STATE}' from the baseline release marker",
    )
    parser.add_argument(
        "--hold-unreleased",
        action="store_true",
        help="keep the visual layer out of the spec list and the required layers until the baseline release exists",
    )
    parser.add_argument(
        "--spec-root",
        type=Path,
        help="test root; a layer without specs below it is not checked, without this option every layer is required",
    )
    return parser


class InvalidLayerError(ValueError):
    def __init__(self, value: str) -> None:
        super().__init__(f"invalid --layer {value!r}: expected NAME=ENGINE[,ENGINE] with each engine among --browser")


def _parse_layers(values: list[str], browsers: list[str]) -> dict[str, list[str]]:
    layers: dict[str, list[str]] = {}
    for value in values:
        name, _, engines = value.partition("=")
        required = [engine for engine in engines.split(",") if engine]
        if not LAYER_NAME.fullmatch(name) or not required or not set(required) <= set(browsers) or name in layers:
            raise InvalidLayerError(value)
        layers[name] = required
    return layers


def emit(what: str) -> None:
    if what == "jobs":
        data: dict[str, Any] = {
            "jobs": [
                {"name": job.name, "browser": job.browser, "suite": job.suite, "shard": job.shard, "total": job.total}
                for job in matrix.jobs()
            ],
            "absent": {f"{browser}/{suite}": why for (browser, suite), why in matrix.ABSENT_JOBS.items()},
        }
    else:
        cases = matrix.responsive_cases()
        data = {
            "source": "design-contract-v1: DMS-GATE-004, DMS-MEAS-002",
            "base_combinations": matrix.base_combinations(),
            "extra_cases": len(cases) - matrix.base_combinations(),
            "cases": [
                {"browser": c.browser, "width": c.width, "theme": c.theme, "os_scheme": c.os_scheme} for c in cases
            ],
        }
    print(json.dumps(data, indent=2))


def spec_filters(spec_root: Path, browser: str, suite: str, held: tuple[str, ...] = ()) -> list[str]:
    """Playwright file filters (regular expressions on the path) selecting exactly the suite's specs."""
    return [f"/{re.escape(file)}$" for file in matrix.spec_files(spec_root, browser, suite, held)]


def _listed(path: Path, browser: str) -> list[tuple[str, str]]:
    """(file, title) of the tests in a `playwright test --list --reporter=json` report for the engine's project."""
    report = json.loads(path.read_text(encoding="utf-8"))
    return sorted((file, title) for file, project, title in _titled(report.get("suites")) if project == browser)


def _titled(suites: Any) -> Iterator[tuple[str, str, str]]:
    for file, spec, test in walk_tests(suites):
        if isinstance(test.get("projectName"), str):
            yield file, test["projectName"], str(spec.get("title"))


def _plan_one(lists: Path, spec_root: Path, browser: str, suite: str, total: int) -> list[str]:
    where = f"{browser}/{suite}"
    expected = matrix.spec_files(spec_root, browser, suite)
    if not expected:
        return [f"{where}: empty required suite, no spec below {spec_root} belongs to it"]
    try:
        whole = _listed(lists / f"{browser}-{suite}-all.json", browser)
        parts = [_listed(lists / f"{browser}-{suite}-{index}.json", browser) for index in range(1, total + 1)]
    except UNREADABLE_REPORT as error:
        return [f"{where}: list report is unreadable: {error.__class__.__name__}"]
    problems = []
    if sorted({file for file, _ in whole}) != expected:
        problems.append(
            f"{where}: Playwright lists {sorted({f for f, _ in whole})}, the classification expects {expected}"
        )
    for index, part in enumerate(parts, 1):
        print(f"PLAN {where} shard {index}/{total}: {len(part)} test(s) in {len({file for file, _ in part})} file(s)")
        if not part:
            problems.append(f"{where} shard {index}/{total}: empty required shard, no test selected")
    if sorted(test for part in parts for test in part) != whole:
        problems.append(f"{where}: the shards do not add up to the {len(whole)} test(s) of the suite")
    return problems


def plan_problems(lists: Path, spec_root: Path, browsers: list[str], suites: list[str], total: int) -> list[str]:
    """Check the dry-run lists of every required engine x suite x shard: no empty shard, shards add up to the suite."""
    return [
        problem
        for browser in browsers
        for suite in suites
        if (browser, suite) not in matrix.ABSENT_JOBS
        for problem in _plan_one(lists, spec_root, browser, suite, total)
    ]


def _run_plan(args: argparse.Namespace) -> int:
    if (
        args.spec_root is None
        or not args.spec_root.is_dir()
        or not args.plan.is_dir()
        or not args.shards
        or args.shards < 1
    ):
        print("ERROR: --plan needs an existing list directory, --spec-root and --shards", file=sys.stderr)
        return EXIT_INCOMPLETE
    absent = ", ".join(f"{b}/{s}: {why}" for (b, s), why in matrix.ABSENT_JOBS.items()) or "none"
    print(f"NOTE: combinations legitimately absent: {absent}")
    browsers, suites = args.browser or list(matrix.BROWSERS), args.suite or list(matrix.SUITES)
    problems = plan_problems(args.plan, args.spec_root, browsers, suites, args.shards)
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    return EXIT_INCOMPLETE if problems else 0


def _run_spec_args(args: argparse.Namespace) -> int:
    if len(args.browser) != 1 or args.spec_root is None or not args.spec_root.is_dir():
        print("ERROR: --spec-args needs one --browser and an existing --spec-root", file=sys.stderr)
        return EXIT_INCOMPLETE
    held = matrix.held_layers(args.hold_unreleased)
    filters = spec_filters(args.spec_root, args.browser[0], args.spec_args, held)
    print("\n".join(filters))
    return 0 if filters else EXIT_INCOMPLETE


def _run_gate(args: argparse.Namespace) -> int:
    if args.results is None or not args.browser or args.shards is None or args.shards < 1:
        print("ERROR: the gate needs RESULTS, at least one --browser and --shards of at least 1", file=sys.stderr)
        return EXIT_INCOMPLETE
    try:
        layers = _parse_layers(args.layer, args.browser)
    except InvalidLayerError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return EXIT_INCOMPLETE
    if args.spec_root is not None:
        if not args.spec_root.is_dir():
            print(f"ERROR: --spec-root {args.spec_root} is not a directory", file=sys.stderr)
            return EXIT_INCOMPLETE
        held = matrix.held_layers(args.hold_unreleased)
        layers, notes, missing = present_layers(args.spec_root, layers, held)
        for note in notes:
            print(f"NOTE: {note}")
    else:
        missing = []
    problems = missing + check_shards(args.results, args.browser, args.shards, args.suite)
    problems += check_layers(args.results, layers, args.browser, args.shards, args.suite)
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    if problems:
        return EXIT_INCOMPLETE
    checked = f" and layers {', '.join(sorted(layers))}" if layers else ""
    count = len(list(_required(args.browser, args.shards, args.suite)))
    print(f"All {count} browser shards reported a clean result{checked}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.emit:
        emit(args.emit)
        return 0
    if args.visual_state:
        print("released" if matrix.baselines_released() else matrix.WAITING_STATE)
        return 0
    if args.spec_args:
        return _run_spec_args(args)
    if args.plan is not None:
        return _run_plan(args)
    return _run_gate(args)


if __name__ == "__main__":
    sys.exit(main())
