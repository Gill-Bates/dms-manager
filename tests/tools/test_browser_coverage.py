#!/usr/bin/env python3
#
# tests/tools/test_browser_coverage.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Tests of tools/browser_coverage.py against synthetic Playwright report directories."""

from __future__ import annotations

from pathlib import Path

import browser_coverage as coverage
import pytest
from browser_reports import build

CASES = 96
JOBS = 12


def _run(path: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, str]:
    code = coverage.main([str(path), "--shards", "2", *extra])
    return code, capsys.readouterr().out


def test_a_complete_set_of_reports_passes_with_the_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    build(tmp_path)
    code, out = _run(tmp_path, capsys)
    assert code == 0
    assert f"SUMMARY required={JOBS + CASES} executed={JOBS + CASES} missing=0" in out


@pytest.mark.parametrize("flag", ["omit", "skip", "fail", "flaky"])
def test_a_case_that_did_not_run_and_pass_is_named_as_missing(
    flag: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build(tmp_path, **{flag: {"firefox/768/system/dark"}})
    code, out = _run(tmp_path, capsys)
    assert code == 1
    assert "MISSING case firefox/768/system/dark" in out


def test_a_duplicate_that_hides_a_missing_case_fails_on_both_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build(tmp_path, omit={"webkit/320/light/none"}, duplicate={"webkit/1920/dark/none"})
    code, out = _run(tmp_path, capsys)
    assert code == 1
    assert "MISSING case webkit/320/light/none" in out
    assert "DUPLICATE case webkit/1920/dark/none" in out


def test_a_missing_job_artifact_is_named_as_browser_suite_shard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build(tmp_path, drop_job={"webkit/functional/2"})
    code, out = _run(tmp_path, capsys)
    assert code == 1
    assert "MISSING job webkit/functional/2" in out


def test_a_green_job_without_its_junit_report_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    build(tmp_path, no_junit={"chromium/responsive/1"})
    code, out = _run(tmp_path, capsys)
    assert code == 1
    assert "FAILED job chromium/responsive/1" in out


def test_json_and_junit_must_agree_on_the_executed_cases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    build(tmp_path, junit_skip={"chromium/360/dark/none"})
    code, out = _run(tmp_path, capsys)
    assert code == 1
    assert "JSON and JUnit disagree" in out


def test_a_token_free_run_names_every_combination_as_incomplete_and_exits_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert coverage.main(["--incomplete", "--shards", "2"]) == 0
    out = capsys.readouterr().out
    assert out.count("INCOMPLETE job") == JOBS
    assert out.count("INCOMPLETE case") == CASES
    assert "executed=0 missing=0 incomplete=108" in out
