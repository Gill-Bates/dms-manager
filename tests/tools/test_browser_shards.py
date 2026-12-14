#!/usr/bin/env python3
#
# tests/tools/test_browser_shards.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/browser_shards.py: the browser gate passes only with a clean result of every required shard."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from browser_shards import EXIT_INCOMPLETE, main, shard_name

BROWSERS = ["chromium", "firefox", "webkit"]
ARGS = ["--browser", "chromium", "--browser", "firefox", "--browser", "webkit", "--shards", "2"]


def write_shard(root: Path, browser: str, index: int, **stats: int) -> None:
    directory = root / shard_name(browser, index, 2) / "playwright-report"
    directory.mkdir(parents=True)
    report: dict[str, Any] = {
        "config": {
            "projects": [{"name": f"setup-{browser}"}, {"name": browser}],
            "shard": {"current": index, "total": 2},
        },
        "suites": [{"title": "a.spec.mjs", "suites": [{"specs": [{"tests": [{"projectName": browser}]}]}]}],
        "stats": {"expected": 5, "unexpected": 0, "flaky": 0, "skipped": 0} | stats,
        "errors": [],
    }
    (directory / "results-8765.json").write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture
def results(tmp_path: Path) -> Path:
    for browser in BROWSERS:
        for index in (1, 2):
            write_shard(tmp_path, browser, index)
    return tmp_path


def test_all_shards_clean_pass(results: Path) -> None:
    assert main([str(results), *ARGS]) == 0


def test_missing_shard_fails(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shutil.rmtree(results / shard_name("webkit", 2, 2))
    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE
    assert "playwright-webkit-shard-2-of-2: result artifact is missing" in capsys.readouterr().err


def _report_path(results: Path, browser: str = "chromium", index: int = 1) -> Path:
    return results / shard_name(browser, index, 2) / "playwright-report" / "results-8765.json"


@pytest.mark.parametrize(
    ("stats", "message"),
    [
        ({"unexpected": 1}, "unexpected tests: 1"),
        ({"flaky": 1}, "flaky tests: 1"),
        ({"expected": 0}, "no test passed"),
    ],
)
def test_failed_flaky_or_empty_shard_fails(
    results: Path, capsys: pytest.CaptureFixture[str], stats: dict[str, int], message: str
) -> None:
    path = _report_path(results, "firefox", 2)
    report = json.loads(path.read_text(encoding="utf-8"))
    report["stats"].update(stats)
    path.write_text(json.dumps(report), encoding="utf-8")
    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE
    error = capsys.readouterr().err
    assert f"{shard_name('firefox', 2, 2)}: " in error
    assert message in error


def _add_skipped_test(results: Path, browser: str, file: str, title: str = "") -> None:
    path = _report_path(results, browser, 1)
    report = json.loads(path.read_text(encoding="utf-8"))
    skipped = {"file": file, "specs": [{"title": title, "tests": [{"projectName": browser, "status": "skipped"}]}]}
    report["suites"].append(skipped)
    report["stats"]["skipped"] = 1
    path.write_text(json.dumps(report), encoding="utf-8")


def test_undeclared_skip_fails(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _add_skipped_test(results, "firefox", "shell-layout.spec.mjs")
    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE
    assert "skipped tests outside the declared engine skips: shell-layout.spec.mjs" in capsys.readouterr().err


@pytest.mark.parametrize("browser", ["firefox", "webkit"])
def test_declared_engine_skip_passes(results: Path, browser: str) -> None:
    _add_skipped_test(results, browser, "design-contract/layout-rules.spec.mjs")
    assert main([str(results), *ARGS]) == 0


DECLARED_DIAGNOSTICS_TITLE = (
    "a live-tail fetch aborted on its own is reported at once by Chromium even when a navigation follows directly"
)


def test_declared_skip_of_a_named_test_passes(results: Path) -> None:
    _add_skipped_test(results, "webkit", "diagnostics.spec.mjs", DECLARED_DIAGNOSTICS_TITLE)

    assert main([str(results), *ARGS]) == 0


def test_unexpected_skip_in_a_file_with_declared_skips_fails(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _add_skipped_test(results, "webkit", "diagnostics.spec.mjs", "a console error is recorded")

    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE
    assert "skipped tests outside the declared engine skips: diagnostics.spec.mjs" in capsys.readouterr().err


def test_run_level_errors_fail(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _report_path(results, "firefox", 1)
    report = json.loads(path.read_text(encoding="utf-8"))
    report["errors"] = [{"message": "x"}]
    path.write_text(json.dumps(report), encoding="utf-8")
    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE
    assert "run-level errors reported: 1" in capsys.readouterr().err


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"stats": 3}'])
def test_missing_duplicate_or_malformed_report_fails(results: Path, content: str | None) -> None:
    directory = results / shard_name("chromium", 1, 2) / "playwright-report"
    if content is None:
        (directory / "results-9999.json").write_text("{}", encoding="utf-8")
    else:
        (directory / "results-8765.json").write_text(content, encoding="utf-8")
    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE


def test_shard_total_must_match(results: Path) -> None:
    assert main([str(results), "--browser", "chromium", "--shards", "3"]) == EXIT_INCOMPLETE


def test_copied_reports_of_another_engine_or_shard_are_rejected(
    results: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = next((results / shard_name("chromium", 1, 2)).rglob("results-*.json"))
    target = next((results / shard_name("webkit", 2, 2)).rglob("results-*.json"))
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    assert main([str(results), *ARGS]) == EXIT_INCOMPLETE
    error = capsys.readouterr().err
    assert "playwright-webkit-shard-2-of-2: report projects" in error
    assert "report shard is" in error
