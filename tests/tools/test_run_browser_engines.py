#!/usr/bin/env python3
#
# tests/tools/test_run_browser_engines.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""tools/run-browser-engines.sh plans every engine run through the limiting wrapper."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

EXIT_USAGE = 2
ENGINE_COUNT = 3
SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "run-browser-engines.sh"


def _dry_run(*args: str) -> list[str]:
    done = subprocess.run(  # noqa: S603 repository script and arguments supplied only by these tests
        [str(SCRIPT), "--dry-run", "--out", "/nonexistent-dry-run", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.splitlines()


def test_every_engine_runs_through_the_wrapper_on_its_own_port() -> None:
    lines = _dry_run()
    commands = lines[1:]
    assert len(commands) == ENGINE_COUNT
    assert all("tools/run-limited.sh npx playwright test" in line for line in commands)
    ports = [re.search(r"DMS_MANAGER_E2E_PORT=(\d+)", line).group(1) for line in commands]
    assert len(set(ports)) == ENGINE_COUNT


def test_jobs_never_exceed_the_wrapper_slots() -> None:
    header = _dry_run("--jobs", "99")[0]
    jobs, slots = (int(v) for v in re.findall(r"=(\d+)", header))
    assert jobs == slots


@pytest.mark.parametrize(
    "args",
    [
        ("--engines", ""),
        ("--engines", "chromium,chromium"),
        ("--engines", "chromium,firefox,webkit", "--base-port", "65400"),
        ("--base-port", "0"),
    ],
)
def test_misconfiguration_exits_2_before_any_run(args: tuple[str, ...]) -> None:
    done = subprocess.run(  # noqa: S603 repository script and arguments supplied only by these tests
        [str(SCRIPT), "--dry-run", "--out", "/nonexistent-dry-run", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == EXIT_USAGE
    assert done.stdout == ""
    assert "Error:" in done.stderr
