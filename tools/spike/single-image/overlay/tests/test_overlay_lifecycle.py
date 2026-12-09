#!/usr/bin/env python3
#
# tools/spike/single-image/overlay/tests/test_overlay_lifecycle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Unit checks of the Spike_Overlay for onboarding and restart (Requirements 3.5, 3.6, 3.9, 9.6): evidence class unit.

The overlay talks to the real executor code over a real Unix socket; supervisord is replaced by a recorder.
The gate script proves the same path against the real image.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from passlib.hash import sha512_crypt

from app.adapters.v17.start_set import START_VALUE_DIR, v17_start_settings
from app.provisioning.master import build_master, store_secret
from app.security.dms_password_hash import Sha512CryptHasher

SPIKE_ROOT = Path(__file__).resolve().parents[2]
ME = os.getuid()
HOSTNAME = "mail.acme-corp.de"
ADDRESS = "postmaster@acme-corp.de"
CREDENTIAL = "Tr1cky-Postmaster-Pass"
HASH_PREFIX = "{SHA512-CRYPT}"
RUNNING = "mailserver   RUNNING   pid 42, uptime 0:00:05\n"
STOPPED = "mailserver   STOPPED   Not started\n"


def _load(name: str, path: Path) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


executor_module = _load("spike_executor", SPIKE_ROOT / "executor" / "executor.py")
# The overlay modules import `app.spike_overlay`, which exists in the image only.
overlay = _load("app.spike_overlay", SPIKE_ROOT / "overlay" / "app" / "spike_overlay.py")
writer_overlay = _load(
    "spike_overlay_dms_start_writer", SPIKE_ROOT / "overlay" / "app" / "services" / "dms_start_writer.py"
)
readiness_overlay = _load("spike_overlay_readiness", SPIKE_ROOT / "overlay" / "app" / "services" / "readiness.py")
spike_start = _load(
    "app.adapters.v17.spike_start", SPIKE_ROOT / "overlay" / "app" / "adapters" / "v17" / "spike_start.py"
)
main_overlay = _load("app.spike_overlay_main", SPIKE_ROOT / "overlay" / "app" / "main.py")


def check(condition: object, message: str = "check failed") -> None:
    if not condition:
        pytest.fail(message)


def check_equal(actual: object, expected: object) -> None:
    if actual != expected:
        pytest.fail(f"expected {expected!r}, got {actual!r}")


class RecordingSupervisor:
    def __init__(self) -> None:
        self.state = STOPPED
        self.starts = 0

    def status(self, program: str | None = None) -> str:
        return self.state if program in (None, "mailserver") else ""

    def start_mailserver(self) -> None:
        self.starts += 1
        self.state = RUNNING


class World:
    """A real executor on a real socket below tmp_path, a SpikeLink to it and the wizard's directories."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.supervisor = RecordingSupervisor()
        self.password_hash = HASH_PREFIX + Sha512CryptHasher().hash(CREDENTIAL)
        self.paths = executor_module.Paths(run_dir=root / "run", managed_dir=root / "managed", data_dir=root / "data")
        for directory in (self.paths.run_dir, self.paths.active, self.paths.staging, root / "tls", root / "secrets"):
            directory.mkdir(parents=True)
            directory.chmod(0o755)
        self.paths.staging.chmod(0o700)
        (root / "config").mkdir()
        store_secret(root / "secrets", build_master(), uid=os.getuid(), gid=os.getgid())
        self.executor = executor_module.Executor(
            self.paths,
            allowed_uids=frozenset({ME}),
            staging_owner=ME,
            active_owner=ME,
            supervisor=self.supervisor,
        )
        self.link = overlay.SpikeLink(run_dir=self.paths.run_dir, data_dir=self.paths.data_dir, timeout=5.0)
        self.server: socket.socket | None = None
        self.thread: threading.Thread | None = None

    def serve(self) -> None:
        self.server = executor_module.open_socket(self.paths, group=os.getgid(), owner=ME)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        while self.server is not None:
            try:
                connection, _address = self.server.accept()
            except OSError:
                return
            executor_module.serve_connection(self.executor, connection)

    def stop(self) -> None:
        server, self.server = self.server, None
        if server is not None:
            server.shutdown(socket.SHUT_RDWR)
            server.close()
        if self.thread is not None:
            self.thread.join()

    def writer(self) -> Any:
        dirs = writer_overlay.WriterDirectories(
            self.paths.managed_dir, self.root / "tls", self.root / "secrets", self.root / "config"
        )
        return writer_overlay.DmsStartWriter(dirs, link=self.link)

    def plan(self, *, variables: dict[str, str] | None = None) -> Any:
        return writer_overlay.StartPlan(
            variables=variables or v17_start_settings(ssl_type="manual", postmaster=ADDRESS, hostname=HOSTNAME),
            hostname=HOSTNAME,
            postmaster_address=ADDRESS,
            postmaster_hash=self.password_hash,
            self_signed=True,
        )

    def write_failure_state(self, message: str = "Invalid value for LOGROTATE_INTERVAL!") -> None:
        state = {"phase": "stopped", "message": message, "time": "2026-12-09T15:00:00+00:00", "programs": {}}
        self.paths.failure_state.write_text(json.dumps(state))


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    instance = World(tmp_path)
    instance.serve()
    try:
        yield instance
    finally:
        instance.stop()


# --- wizard write path -------------------------------------------------------------------------------------


def test_wizard_stages_the_values_and_never_writes_into_managed_start(world: World) -> None:
    before_apply: dict[str, list[str]] = {}

    def snapshot() -> None:
        before_apply["active"] = sorted(path.name for path in world.paths.active.iterdir())
        before_apply["staging"] = sorted(path.name for path in world.link.staging_dir.iterdir())

    world.executor.after_read = snapshot

    world.writer().write(world.plan())

    # When the executor has read the staged files, the wizard has put nothing into the active directory yet.
    check_equal(before_apply["active"], [])
    check("OVERRIDE_HOSTNAME" in before_apply["staging"], "hostname not staged")
    # The executor made the active copy, hostname included, and the other managed files stayed with the writer.
    check_equal((world.paths.active / "OVERRIDE_HOSTNAME").read_text(), HOSTNAME)
    check_equal((world.paths.active / "TZ").read_text(), "Etc/UTC")
    check((world.paths.managed_dir / "postfix-accounts.cf").is_file(), "account file missing")
    check(sha512_crypt.verify(CREDENTIAL, _first_hash(world)), "account hash does not verify")


def _first_hash(world: World) -> str:
    line = (world.paths.managed_dir / "postfix-accounts.cf").read_text().splitlines()[0]
    return line.split("|", 1)[1].removeprefix(HASH_PREFIX)


def test_setup_marker_and_dms_start_follow_a_successful_write(world: World) -> None:
    check(not world.link.setup_marker.exists(), "marker before the write")

    world.writer().write(world.plan())

    check(world.link.setup_marker.is_file(), "marker missing after the write")
    check_equal(world.supervisor.starts, 1)


def test_no_setup_marker_when_the_executor_cannot_be_reached(world: World) -> None:
    world.stop()

    with pytest.raises(writer_overlay.StartWriteError, match="not reachable"):
        world.writer().write(world.plan())

    check(not world.link.setup_marker.exists(), "marker set although nothing was applied")
    check_equal(world.supervisor.starts, 0)


def test_no_setup_marker_when_the_executor_refuses_a_value(world: World) -> None:
    variables = {**world.plan().variables, "LOGROTATE_INTERVAL": "hourly"}

    with pytest.raises(writer_overlay.StartWriteError):
        world.writer().write(world.plan(variables=variables))

    check(not world.link.setup_marker.exists(), "marker set after a refused value")
    check_equal(list(world.paths.active.iterdir()), [])
    check_equal(world.supervisor.starts, 0)


def test_repeating_the_write_after_the_start_does_not_start_dms_twice(world: World) -> None:
    writer = world.writer()
    writer.write(world.plan())
    writer.write(world.plan())

    check_equal(world.supervisor.starts, 1)


def test_the_active_start_values_cannot_be_removed_from_the_manager_side(world: World) -> None:
    world.writer().write(world.plan())

    with pytest.raises(writer_overlay.StartWriteError, match="root-owned"):
        world.writer().remove_value_files()

    check((world.paths.active / "OVERRIDE_HOSTNAME").is_file(), "the active value was removed")


def test_staged_names_are_the_value_file_names_of_the_adapter(world: World) -> None:
    world.writer().write(world.plan())

    staged = sorted(path.name for path in world.link.staging_dir.iterdir())
    active = sorted(path.name for path in world.paths.active.iterdir())
    check_equal(staged, active)
    check(START_VALUE_DIR not in staged, "directory name leaked into a file name")


# --- start hook --------------------------------------------------------------------------------------------


def test_start_hook_without_the_setup_marker_starts_nothing(world: World) -> None:
    check_equal(overlay.run_start_hook(world.link), "no-setup-marker")
    check_equal(world.supervisor.starts, 0)


def test_start_hook_starts_a_stopped_dms_once_the_setup_is_complete(world: World) -> None:
    overlay.mark_setup_complete(world.link)

    check_equal(overlay.run_start_hook(world.link), "started")
    check_equal(overlay.run_start_hook(world.link), "already-running")
    check_equal(world.supervisor.starts, 1)


def test_start_hook_leaves_an_aborted_dms_stopped(world: World) -> None:
    overlay.mark_setup_complete(world.link)
    world.write_failure_state()

    check_equal(overlay.run_start_hook(world.link), "failed-before")
    check_equal(world.supervisor.starts, 0)
    check(world.link.setup_marker.is_file(), "an abort removed the setup marker")


def test_start_hook_never_raises_when_the_executor_is_down(world: World) -> None:
    overlay.mark_setup_complete(world.link)
    world.stop()

    check_equal(overlay.run_start_hook(world.link), "executor-unavailable")


def test_start_hook_reports_a_refused_start_without_raising(world: World) -> None:
    overlay.mark_setup_complete(world.link)
    world.executor.allowed_uids = frozenset({ME + 1})

    check_equal(overlay.run_start_hook(world.link), "executor-unavailable")


def test_a_marker_that_is_a_symlink_does_not_count(world: World, tmp_path: Path) -> None:
    target = tmp_path / "somewhere"
    target.write_text("")
    world.link.setup_marker.symlink_to(target)

    check_equal(overlay.run_start_hook(world.link), "no-setup-marker")


# --- failure display ---------------------------------------------------------------------------------------


def test_the_failed_dms_reason_names_time_and_message_of_the_abort(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(overlay.RUN_DIR_ENV, str(world.paths.run_dir))
    world.write_failure_state()
    facts = readiness_overlay.ReadinessFacts(dms_reachable=False, setup_offered=False)

    reason = next(item for item in readiness_overlay.assess(facts).reasons if item.code == "dms")
    connection = readiness_overlay.connection(facts)

    for text in (reason.text, connection.reason):
        check("DMS aborted at 2026-12-09T15:00:00+00:00: Invalid value for LOGROTATE_INTERVAL!" in text, text)


def test_the_reason_stays_plain_without_a_failure_state_or_while_dms_runs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(overlay.RUN_DIR_ENV, str(world.paths.run_dir))
    facts = readiness_overlay.ReadinessFacts(dms_reachable=False, setup_offered=False)
    plain = next(item.text for item in readiness_overlay.assess(facts).reasons if item.code == "dms")
    check("aborted" not in plain, plain)

    world.write_failure_state()
    world.supervisor.state = RUNNING
    running = next(item.text for item in readiness_overlay.assess(facts).reasons if item.code == "dms")
    check_equal(running, plain)


def test_unreachable_executor_leaves_the_reason_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(overlay.RUN_DIR_ENV, str(tmp_path / "nothing"))
    facts = readiness_overlay.ReadinessFacts(dms_reachable=False, setup_offered=False)

    text = next(item.text for item in readiness_overlay.assess(facts).reasons if item.code == "dms")

    check_equal(text, "DMS could not be read; the mail server is down or unreachable.")


def test_failure_summary_of_a_simulated_state() -> None:
    state = {"dms_running": False, "failure_state": {"message": "boom", "time": None}}

    check_equal(overlay.failure_summary(lambda: state), "DMS aborted: boom")
    check_equal(overlay.failure_summary(lambda: {**state, "dms_running": True}), None)
    check_equal(overlay.failure_summary(lambda: None), None)
    check_equal(overlay.failure_summary(lambda: {"dms_running": False, "failure_state": None}), None)


def test_the_application_module_calls_the_start_hook() -> None:
    check(main_overlay.run_start_hook is overlay.run_start_hook, "the lifespan does not use the overlay hook")
