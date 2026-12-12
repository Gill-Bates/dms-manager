#!/usr/bin/env python3
#
# tests/test_executor_link.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The manager's client of the Privileged_Executor: Setup_Marker, start hook and the text of a DMS abort."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.executor_link import (
    RUN_DIR_ENV,
    ExecutorError,
    failure_summary,
    install_managed,
    mark_setup_complete,
    probe_failure,
    run_start_hook,
)
from tests.executor_world import ME, RUNNING, ExecutorWorld

PROBE_BOUND_SECONDS = 2.5
CACHED_SECONDS = 0.5


def test_the_start_hook_without_the_setup_marker_starts_nothing(executor_world: ExecutorWorld) -> None:
    assert run_start_hook(executor_world.link) == "no-setup-marker"
    assert executor_world.supervisor.starts == 0


def test_the_start_hook_starts_a_stopped_dms_once_the_setup_is_complete(executor_world: ExecutorWorld) -> None:
    mark_setup_complete(executor_world.link)
    assert run_start_hook(executor_world.link) == "started"
    assert run_start_hook(executor_world.link) == "already-running"
    assert executor_world.supervisor.starts == 1


def test_the_start_hook_leaves_an_aborted_dms_stopped(executor_world: ExecutorWorld) -> None:
    mark_setup_complete(executor_world.link)
    executor_world.write_failure_state()
    assert run_start_hook(executor_world.link) == "failed-before"
    assert executor_world.supervisor.starts == 0
    assert executor_world.link.setup_marker.is_file()


def test_the_start_hook_never_raises_when_the_executor_is_down(executor_world: ExecutorWorld) -> None:
    mark_setup_complete(executor_world.link)
    executor_world.stop()
    assert run_start_hook(executor_world.link) == "executor-unavailable"


def test_the_start_hook_reports_a_refused_peer_without_raising(executor_world: ExecutorWorld) -> None:
    mark_setup_complete(executor_world.link)
    executor_world.executor.allowed_uids = frozenset({ME + 1})
    assert run_start_hook(executor_world.link) == "executor-unavailable"


def test_a_marker_that_is_a_symlink_does_not_count(executor_world: ExecutorWorld, tmp_path: Path) -> None:
    target = tmp_path / "somewhere"
    target.write_text("")
    executor_world.link.setup_marker.symlink_to(target)
    assert run_start_hook(executor_world.link) == "no-setup-marker"


def test_the_failure_summary_names_the_abort_only_while_dms_is_not_running() -> None:
    state = {"dms_running": False, "failure_state": {"message": "boom", "time": None}}
    assert failure_summary(lambda: state) == "DMS aborted: boom"
    assert failure_summary(lambda: {**state, "dms_running": True}) is None
    assert failure_summary(lambda: None) is None
    assert failure_summary(lambda: {"dms_running": False, "failure_state": None}) is None


def test_the_failure_summary_reads_the_executor_state(executor_world: ExecutorWorld) -> None:
    executor_world.write_failure_state("Invalid value for LOGROTATE_INTERVAL!")
    executor_world.supervisor.state = RUNNING
    assert failure_summary() is None
    executor_world.supervisor.state = "mailserver   STOPPED   Not started\n"
    assert failure_summary() == "DMS aborted at 2026-12-09T15:00:00+00:00: Invalid value for LOGROTATE_INTERVAL!"


@pytest.mark.usefixtures("silent_executor")
def test_a_busy_executor_makes_the_failure_probe_return_unknown_within_the_bound() -> None:
    started = time.monotonic()
    assert probe_failure() == (False, None)
    assert time.monotonic() - started < PROBE_BOUND_SECONDS


@pytest.mark.usefixtures("silent_executor")
def test_the_failure_probe_answer_is_reused_instead_of_asking_again() -> None:
    assert probe_failure() == (False, None)
    started = time.monotonic()
    assert probe_failure() == (False, None)
    assert time.monotonic() - started < CACHED_SECONDS


def test_the_failure_probe_asks_nothing_without_an_executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(RUN_DIR_ENV, str(tmp_path / "none"))
    assert probe_failure() == (True, None)


def test_install_managed_installs_the_staged_file_and_answers_its_observation(executor_world: ExecutorWorld) -> None:
    name = "postfix-virtual.cf"
    (executor_world.link.managed_staging_dir / name).write_text("alias@example.org user@example.org\n")
    executor_world.serve()

    answer = install_managed(executor_world.link, name)

    assert answer["name"] == name
    assert answer["size"] == len("alias@example.org user@example.org\n")
    assert (executor_world.paths.managed_dir / name).read_text() == "alias@example.org user@example.org\n"


def test_install_managed_raises_the_refusal_of_the_executor(executor_world: ExecutorWorld) -> None:
    (executor_world.link.managed_staging_dir / "postfix-virtual.cf").write_text("broken\n")
    executor_world.serve()

    with pytest.raises(ExecutorError, match=r"postfix-virtual\.cf:1"):
        install_managed(executor_world.link, "postfix-virtual.cf")
