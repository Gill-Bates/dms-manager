#!/usr/bin/env python3
#
# tests/tools/test_run_limited.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Contract of tools/run-limited.sh and tools/test-budget.mjs; only harmless sh jobs are started."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
WRAPPER = TOOLS / "run-limited.sh"
BUDGET = TOOLS / "test-budget.mjs"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or any(shutil.which(t) is None for t in ("flock", "setsid", "node")),
    reason="run-limited.sh needs Linux flock, setsid and node",
)

NO_SLOT, SETUP_ERROR, SIGTERM_EXIT, CUSTOM_EXIT = 124, 125, 143, 7
NODE = shutil.which("node") or "node"
PINNED_BUDGET = {"budgetCores": 8, "coresPerRun": 4, "slots": 2}
# A job that announces itself, then waits for its release file.
JOB = 'echo $$ > "$1/pid"; while [ ! -e "$1/release" ]; do sleep 0.1; done'


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("DMS_MANAGER_")}
    env.update(
        {
            "DMS_MANAGER_TEST_LOCK_DIR": str(tmp_path / "locks"),
            "DMS_MANAGER_TEST_CGROUP": "off",
            "DMS_MANAGER_TEST_SLOTS": "1",
            "DMS_MANAGER_TEST_CORES": "16",
            "DMS_MANAGER_TEST_RAM_MB": "65536",
            "DMS_MANAGER_TEST_LOAD_AWARE": "0",
            "DMS_MANAGER_TEST_LOAD_WAIT": "0",
            "DMS_MANAGER_TEST_WAIT": "0",
        }
    )
    env.update(extra)
    return env


def _run(tmp_path: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 repository wrapper and arguments supplied only by these tests
        [str(WRAPPER), *args], env=_env(tmp_path, **extra), capture_output=True, text=True, timeout=30, check=False
    )


def _budget(tmp_path: Path, **extra: str) -> dict[str, int]:
    env = _env(tmp_path, **extra)
    del env["DMS_MANAGER_TEST_SLOTS"]
    out = subprocess.run(  # noqa: S603 resolved Node executable and repository budget script, no shell
        [NODE, str(BUDGET), "--json"], env=env, capture_output=True, text=True, timeout=30, check=True
    )
    return json.loads(out.stdout)


@pytest.fixture
def holder(tmp_path: Path):
    """A wrapper run that occupies the only slot until the release file exists."""
    with subprocess.Popen(  # noqa: S603 repository wrapper with a fixed test job, no shell
        [str(WRAPPER), "sh", "-c", JOB, "job", str(tmp_path)],
        env=_env(tmp_path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            deadline = time.monotonic() + 10
            pid_file = tmp_path / "pid"
            while not (pid_file.exists() and pid_file.read_text().strip()):
                assert time.monotonic() < deadline, "holder did not start"
                time.sleep(0.05)
            yield proc
        finally:
            (tmp_path / "release").touch()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


def test_budget_follows_pinned_cores_and_ram(tmp_path: Path) -> None:
    budget = _budget(tmp_path)
    assert {key: budget[key] for key in PINNED_BUDGET} == PINNED_BUDGET
    assert budget["playwrightWorkers"] == PINNED_BUDGET["coresPerRun"]
    assert _budget(tmp_path, DMS_MANAGER_TEST_RAM_MB="3072")["playwrightWorkers"] == PINNED_BUDGET["slots"]


def test_budget_never_drops_below_one(tmp_path: Path) -> None:
    budget = _budget(tmp_path, DMS_MANAGER_TEST_CORES="1", DMS_MANAGER_TEST_RAM_MB="1")
    keys = ("budgetCores", "coresPerRun", "slots", "runCores", "playwrightWorkers", "pytestWorkers", "nodeConcurrency")
    assert {key: budget[key] for key in keys} == dict.fromkeys(keys, 1)


def test_nested_call_skips_locking(tmp_path: Path, holder: subprocess.Popen[bytes]) -> None:
    assert _run(tmp_path, "true").returncode == NO_SLOT
    nested = _run(tmp_path, str(WRAPPER), "sh", "-c", "echo ran", DMS_MANAGER_RUN_LIMITED="1")
    assert (nested.returncode, nested.stdout) == (0, "ran\n")
    assert holder.poll() is None


def test_exit_code_arguments_and_run_cores_reach_the_command(tmp_path: Path) -> None:
    assert _run(tmp_path, "sh", "-c", f"exit {CUSTOM_EXIT}").returncode == CUSTOM_EXIT
    assert _run(tmp_path, "printf", "[%s]", "$(id)", "a b", "").stdout == "[$(id)][a b][]"
    assert (
        _run(tmp_path, "sh", "-c", 'echo "$DMS_MANAGER_TEST_RUN_CORES"').stdout == f"{PINNED_BUDGET['coresPerRun']}\n"
    )
    workers = _run(tmp_path, "sh", "-c", 'echo "$DMS_MANAGER_TEST_WORKERS"').stdout
    assert int(workers) >= 1


def test_signal_stops_the_command_and_frees_the_slot(tmp_path: Path, holder: subprocess.Popen[bytes]) -> None:
    child = int((tmp_path / "pid").read_text())
    holder.send_signal(signal.SIGTERM)
    assert holder.wait(timeout=15) == SIGTERM_EXIT
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)
    assert _run(tmp_path, "true").returncode == 0


def test_invalid_settings_and_symlinked_lock_dir_are_rejected(tmp_path: Path) -> None:
    assert _run(tmp_path, "true", DMS_MANAGER_TEST_SLOTS="0").returncode == SETUP_ERROR
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert _run(tmp_path, "true", DMS_MANAGER_TEST_LOCK_DIR=str(tmp_path / "link")).returncode == SETUP_ERROR


def _signalled_run(tmp_path: Path, on_term: str) -> int:
    """Exit code of a wrapper run that receives SIGTERM while its child reacts with ``on_term``."""
    script = f'trap "{on_term}" TERM; echo $$ > "$1/pid"; while :; do sleep 0.1; done'
    argv = [str(WRAPPER), "sh", "-c", script, "job", str(tmp_path)]
    wrapper = os.posix_spawn(argv[0], argv, _env(tmp_path))
    deadline = time.monotonic() + 15
    pid_file = tmp_path / "pid"
    while not (pid_file.exists() and pid_file.read_text().strip()):
        assert time.monotonic() < deadline, "job did not start"
        time.sleep(0.05)
    os.kill(wrapper, signal.SIGTERM)
    while time.monotonic() < deadline:
        done, status = os.waitpid(wrapper, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.05)
    os.kill(wrapper, signal.SIGKILL)
    os.waitpid(wrapper, 0)
    pytest.fail("the wrapper did not end after SIGTERM")


# The pause keeps the child alive after the signal, which is when its own status used to replace the signal code.
@pytest.mark.parametrize("on_term", ["exit 0", "sleep 1; exit 0", "sleep 1; exit 1", "sleep 1; exit 143"])
def test_an_interrupted_run_never_looks_successful(tmp_path: Path, on_term: str) -> None:
    assert _signalled_run(tmp_path, on_term) == SIGTERM_EXIT


@pytest.mark.parametrize(("value", "expected"), [("08", 8), ("09", 9), ("010", 10), ("0", 0)])
def test_wait_settings_with_leading_zeros_are_decimal(tmp_path: Path, value: str, expected: int) -> None:
    script = 'source "$1"; validate_settings; echo $((WAIT_SECONDS + 0)) $((LOAD_WAIT_SECONDS + 0))'
    out, err = tmp_path / "out", tmp_path / "err"
    actions = [
        (os.POSIX_SPAWN_OPEN, 1, str(out), os.O_WRONLY | os.O_CREAT, 0o600),
        (os.POSIX_SPAWN_OPEN, 2, str(err), os.O_WRONLY | os.O_CREAT, 0o600),
    ]
    env = {**os.environ, "DMS_MANAGER_TEST_WAIT": value, "DMS_MANAGER_TEST_LOAD_WAIT": value}
    argv = ["/bin/bash", "-c", script, "check", str(WRAPPER)]
    pid = os.posix_spawn(argv[0], argv, env, file_actions=actions)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    assert (out.read_text().strip(), err.read_text()) == (f"{expected} {expected}", "")
