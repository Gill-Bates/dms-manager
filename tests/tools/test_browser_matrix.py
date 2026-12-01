#!/usr/bin/env python3
#
# tests/tools/test_browser_matrix.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/browser_matrix.py and the suite dimension of tools/browser_shards.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import browser_matrix as matrix
import pytest
from browser_shards import EXIT_INCOMPLETE, main, shard_name

ARGS = ["--browser", "chromium", "--browser", "firefox", "--browser", "webkit", "--shards", "2"]
JOBS, BASE, CASES, EXTRA = 12, 72, 96, 24
SUITE_ARGS = [*ARGS, "--suite", "functional", "--suite", "responsive"]


def test_required_matrix_is_the_frozen_one() -> None:
    cases = matrix.responsive_cases()
    assert len(matrix.jobs()) == JOBS
    assert matrix.base_combinations() == BASE
    assert len(cases) == CASES
    assert {(c.theme, c.os_scheme) for c in cases} == {
        ("light", None),
        ("dark", None),
        ("system", "light"),
        ("system", "dark"),
    }


@pytest.mark.parametrize(
    ("file", "suite"),
    [
        ("responsive.spec.mjs", "responsive"),
        ("shell-layout.spec.mjs", "responsive"),
        ("design-contract/typography.spec.mjs", "responsive"),
        ("visual/visual.spec.mjs", "functional"),
        ("workflow.spec.mjs", "functional"),
        ("forms.spec.mjs", "functional"),
    ],
)
def test_suite_of_a_spec(file: str, suite: str) -> None:
    assert matrix.suite_of(file) == suite


def test_visual_layer_runs_on_chromium_only(tmp_path: Path) -> None:
    (tmp_path / "visual").mkdir()
    for name in ("visual/a.spec.mjs", "responsive.spec.mjs", "forms.spec.mjs"):
        (tmp_path / name).write_text("", encoding="utf-8")
    assert matrix.spec_files(tmp_path, "chromium", "functional") == ["forms.spec.mjs", "visual/a.spec.mjs"]
    assert matrix.spec_files(tmp_path, "chromium", "responsive") == ["responsive.spec.mjs"]
    assert matrix.spec_files(tmp_path, "firefox", "functional") == ["forms.spec.mjs"]
    assert matrix.spec_files(tmp_path, "webkit", "functional") == ["forms.spec.mjs"]


def _write(root: Path, browser: str, suite: str, index: int, files: list[str]) -> None:
    directory = root / shard_name(browser, index, 2, suite) / "playwright-report"
    directory.mkdir(parents=True)
    specs = [{"file": file, "tests": [{"projectName": browser}]} for file in files]
    report: dict[str, Any] = {
        "config": {
            "projects": [{"name": f"setup-{browser}"}, {"name": browser}],
            "shard": {"current": index, "total": 2},
        },
        "suites": [{"title": "s", "specs": specs}],
        "stats": {"expected": len(files), "unexpected": 0, "flaky": 0, "skipped": 0},
        "errors": [],
    }
    (directory / "results-1.json").write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture
def results(tmp_path: Path) -> Path:
    for job in matrix.jobs():
        _write(
            tmp_path,
            job.browser,
            job.suite,
            job.shard,
            ["workflow.spec.mjs" if job.suite == "functional" else "responsive.spec.mjs"],
        )
    return tmp_path


def test_every_suite_shard_clean_passes(results: Path) -> None:
    assert main([str(results), *SUITE_ARGS]) == 0


def test_missing_suite_shard_fails(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    name = shard_name("firefox", 2, 2, "responsive")
    for path in sorted((results / name).rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    (results / name).rmdir()
    assert main([str(results), *SUITE_ARGS]) == EXIT_INCOMPLETE
    assert f"{name}: result artifact is missing" in capsys.readouterr().err


def test_empty_required_shard_fails(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = next((results / shard_name("webkit", 1, 2, "functional")).rglob("results-*.json"))
    report = json.loads(path.read_text(encoding="utf-8"))
    report["suites"] = []
    path.write_text(json.dumps(report), encoding="utf-8")
    assert main([str(results), *SUITE_ARGS]) == EXIT_INCOMPLETE
    assert "empty required shard" in capsys.readouterr().err


def test_test_of_another_suite_fails(results: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = next((results / shard_name("chromium", 1, 2, "responsive")).rglob("results-*.json"))
    report = json.loads(path.read_text(encoding="utf-8"))
    report["suites"][0]["specs"][0]["file"] = "workflow.spec.mjs"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert main([str(results), *SUITE_ARGS]) == EXIT_INCOMPLETE
    assert "another suite" in capsys.readouterr().err


def test_emit_prints_required_data(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--emit", "cases"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["base_combinations"], data["extra_cases"], len(data["cases"])) == (BASE, EXTRA, CASES)
    assert main(["--emit", "jobs"]) == 0
    assert len(json.loads(capsys.readouterr().out)["jobs"]) == JOBS
