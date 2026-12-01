#!/usr/bin/env python3
#
# tests/tools/test_browser_shards_layers.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# tests/tools/test_browser_shards_layers.py (proposed; needs a user clearance for tests/tools/)
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""tools/browser_shards.py layers: a required layer needs an executed test per engine, skips and stray engines fail."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from browser_shards import EXIT_INCOMPLETE, main, shard_name

BROWSERS = ["chromium", "firefox", "webkit"]
BASE = ["--browser", "chromium", "--browser", "firefox", "--browser", "webkit", "--shards", "2"]
LAYERS = ["--layer", "design-contract=chromium,firefox,webkit", "--layer", "visual=chromium"]


def write_shard(root: Path, browser: str, index: int, tests: list[tuple[str, str]]) -> None:
    """tests: (spec file below the test root, status)."""
    directory = root / shard_name(browser, index, 2) / "playwright-report"
    directory.mkdir(parents=True)
    specs = [{"file": file, "tests": [{"projectName": browser, "status": status}]} for file, status in tests]
    report: dict[str, Any] = {
        "config": {
            "projects": [{"name": f"setup-{browser}"}, {"name": browser}],
            "shard": {"current": index, "total": 2},
        },
        "suites": [{"title": "s", "file": "s.spec.mjs", "specs": specs}],
        "stats": {"expected": len(tests), "unexpected": 0, "flaky": 0, "skipped": 0},
        "errors": [],
    }
    (directory / "results-8765.json").write_text(json.dumps(report), encoding="utf-8")


def build(root: Path, visual_on: tuple[str, ...] = ("chromium",), design_on: tuple[str, ...] = tuple(BROWSERS)) -> Path:
    for browser in BROWSERS:
        write_shard(
            root,
            browser,
            1,
            [("shell.spec.mjs", "expected")]
            + ([("design-contract/a.spec.mjs", "expected")] if browser in design_on else []),
        )
        write_shard(
            root,
            browser,
            2,
            [("queue.spec.mjs", "expected")] + ([("visual/v.spec.mjs", "expected")] if browser in visual_on else []),
        )
    return root


@pytest.fixture
def spec_root(tmp_path: Path) -> Path:
    for layer in ("design-contract", "visual"):
        (tmp_path / "specs" / layer).mkdir(parents=True)
        (tmp_path / "specs" / layer / "x.spec.mjs").write_text("", encoding="utf-8")
    return tmp_path / "specs"


def test_layers_executed_where_required_pass(tmp_path: Path, spec_root: Path) -> None:
    assert main([str(build(tmp_path / "r")), *BASE, *LAYERS, "--spec-root", str(spec_root)]) == 0


def test_layer_without_executed_test_on_required_engine_fails(
    tmp_path: Path, spec_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(
            [
                str(build(tmp_path / "r", design_on=("chromium", "firefox"))),
                *BASE,
                *LAYERS,
                "--spec-root",
                str(spec_root),
            ]
        )
        == EXIT_INCOMPLETE
    )
    assert "layer design-contract: no executed test on webkit" in capsys.readouterr().err


def test_visual_layer_on_other_engine_fails(
    tmp_path: Path, spec_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main(
            [
                str(build(tmp_path / "r", visual_on=("chromium", "firefox"))),
                *BASE,
                *LAYERS,
                "--spec-root",
                str(spec_root),
            ]
        )
        == EXIT_INCOMPLETE
    )
    assert "layer visual: 1 test(s) reported on firefox" in capsys.readouterr().err


def test_skipped_layer_test_fails(tmp_path: Path, spec_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = build(tmp_path / "r")
    report = root / shard_name("chromium", 2, 2) / "playwright-report" / "results-8765.json"
    data = json.loads(report.read_text(encoding="utf-8"))
    data["suites"][0]["specs"].append(
        {"file": "visual/v.spec.mjs", "tests": [{"projectName": "chromium", "status": "skipped"}]}
    )
    report.write_text(json.dumps(data), encoding="utf-8")
    assert main([str(root), *BASE, *LAYERS, "--spec-root", str(spec_root)]) == EXIT_INCOMPLETE
    assert "layer visual: 1 skipped test(s) on chromium" in capsys.readouterr().err


def test_layer_without_specs_in_repository_is_not_required(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "specs").mkdir()
    assert (
        main(
            [
                str(build(tmp_path / "r", visual_on=(), design_on=())),
                *BASE,
                *LAYERS,
                "--spec-root",
                str(tmp_path / "specs"),
            ]
        )
        == 0
    )
    assert "NOTE: layer visual: no specs" in capsys.readouterr().out


def test_layer_is_required_without_spec_root(tmp_path: Path) -> None:
    assert main([str(build(tmp_path / "r", visual_on=(), design_on=())), *BASE, *LAYERS]) == EXIT_INCOMPLETE


@pytest.mark.parametrize("value", ["visual", "visual=", "Visual=chromium", "visual=opera", "visual=chromium"])
def test_invalid_layer_option_fails(tmp_path: Path, value: str) -> None:
    extra = ["--layer", "visual=chromium"] if value == "visual=chromium" else []
    assert main([str(build(tmp_path / "r")), *BASE, "--layer", value, *extra]) == EXIT_INCOMPLETE
