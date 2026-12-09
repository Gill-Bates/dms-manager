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


def _run(out: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 repository script and arguments supplied only by these tests
        [str(SCRIPT), "--dry-run", "--out", str(out), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _dry_run(out: Path, *args: str) -> list[str]:
    done = _run(out, *args)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def test_every_engine_runs_through_the_wrapper_on_its_own_port(tmp_path: Path) -> None:
    lines = _dry_run(tmp_path)
    commands = lines[1:]
    assert len(commands) == ENGINE_COUNT
    assert all("tools/run-limited.sh npx playwright test" in line for line in commands)
    ports = [re.search(r"DMS_MANAGER_E2E_PORT=(\d+)", line).group(1) for line in commands]
    assert len(set(ports)) == ENGINE_COUNT


def test_dry_run_creates_nothing(tmp_path: Path) -> None:
    out = tmp_path / "not-yet-there" / "nested"
    done = _run(out)
    assert done.returncode == 0, done.stderr
    assert not out.exists()
    assert not out.parent.exists()


def test_jobs_never_exceed_the_wrapper_slots(tmp_path: Path) -> None:
    header = _dry_run(tmp_path, "--jobs", "99")[0]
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
def test_misconfiguration_exits_2_before_any_run(args: tuple[str, ...], tmp_path: Path) -> None:
    done = _run(tmp_path, *args)
    assert done.returncode == EXIT_USAGE
    assert done.stdout == ""
    assert "Error:" in done.stderr
