#!/usr/bin/env python3
#
# tests/tools/test_check_visual_baselines.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/check_visual_baselines.py: nothing CI can reach may create or update reference images (DMS-GATE-005)."""

from __future__ import annotations

from pathlib import Path

import check_visual_baselines as gate
import pytest

ROOT = Path(__file__).resolve().parents[2]


def _tree(tmp_path: Path, *, config: str = 'updateSnapshots: "none",', workflow: str = "npx playwright test") -> Path:
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(f"run: |\n  {workflow}\n", encoding="utf-8")
    (tmp_path / "playwright.config.mjs").write_text(f"export default {{\n  {config}\n}};\n", encoding="utf-8")
    return tmp_path


def test_the_repository_updates_no_reference_image() -> None:
    assert gate.check(ROOT) == []


def test_a_tree_with_none_and_a_plain_playwright_command_passes(tmp_path: Path) -> None:
    assert gate.check(_tree(tmp_path)) == []


@pytest.mark.parametrize("mode", ["missing", "all", "changed"])
def test_every_setting_except_none_is_forbidden(tmp_path: Path, mode: str) -> None:
    findings = gate.check(_tree(tmp_path, config=f'updateSnapshots: "{mode}",'))
    assert len(findings) == 1
    assert findings[0].startswith("playwright.config.mjs:")


@pytest.mark.parametrize(
    "config",
    ["updateSnapshots: `all`,", 'updateSnapshots: process.env.CI ? "none" : "all",', "updateSnapshots: mode,"],
)
def test_a_backtick_or_computed_setting_is_not_proven_safe(tmp_path: Path, config: str) -> None:
    assert len(gate.check(_tree(tmp_path, config=config))) == 1


def test_a_backtick_none_is_safe(tmp_path: Path) -> None:
    assert gate.check(_tree(tmp_path, config="updateSnapshots: `none`, // never write")) == []


def test_a_setting_written_over_two_lines_is_found(tmp_path: Path) -> None:
    findings = gate.check(_tree(tmp_path, config='updateSnapshots:\n    "missing",'))
    assert len(findings) == 1
    assert findings[0].startswith("playwright.config.mjs:")


@pytest.mark.parametrize(
    "workflow",
    [
        "npx playwright test --update-snapshots",
        "npx playwright test --update-snapshots=missing",
        "npx playwright test -u",
        "npx playwright test \\\n    --shard=1/2 \\\n    --update-snapshots",
    ],
)
def test_an_update_flag_is_found_also_on_a_continued_command(tmp_path: Path, workflow: str) -> None:
    findings = gate.check(_tree(tmp_path, workflow=workflow))
    assert findings
    assert findings[0].startswith(".github/workflows/ci.yml:")
