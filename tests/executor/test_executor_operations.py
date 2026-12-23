#!/usr/bin/env python3
#
# tests/executor/test_executor_operations.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Unit checks of the Privileged_Executor (Requirements 8.6, 8.7, 8.8, 8.13, 9.5): evidence class unit.

The gate script checks the same boundaries against the real image; these tests only fix the logic.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from app.adapters.v17.start_probe import RunningObservation
from app.provisioning.tls import generate_self_signed
from tests.executor_world import ME, executor_module

pristine_module = sys.modules["pristine"]
FAILING_RENAME = 3
RUNNING = "mailserver                       RUNNING   pid 42, uptime 0:00:05\n"
STOPPED = "mailserver                       STOPPED   Dec 09 03:00 PM\n"
EXITED = "mailserver                       EXITED    Dec 09 03:00 PM\n"


def check(condition: object, message: str = "check failed") -> None:
    if not condition:
        pytest.fail(message)


def check_equal(actual: object, expected: object) -> None:
    if actual != expected:
        pytest.fail(f"expected {expected!r}, got {actual!r}")


class FakeSupervisor:
    """Records every call; the executor can reach supervisord only through these methods."""

    def __init__(self, state: str = STOPPED) -> None:
        self.state = state
        self.extra = "dovecot                          STOPPED   Not started\nimage-init   EXITED  x\n"
        self.calls: list[tuple[str, str | None]] = []
        self.start_exit = 0
        self.start_reaches_running = True

    def status(self, program: str | None = None) -> str:
        self.calls.append(("status", program))
        return self.state + self.extra

    def start_mailserver(self) -> int:
        self.calls.append(("start", "mailserver"))
        if self.start_exit == 0 and self.start_reaches_running:
            self.state = RUNNING
        return self.start_exit


class FakeWrappers:
    """Stands for the handler wrappers: records the call and lets a test apply effects to the fake file system."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.effects: dict[str, Any] = {}
        self.exit_codes: dict[str, int] = {}
        self.outputs: dict[str, str] = {}

    def run(self, name: str) -> Any:
        self.calls.append(name)
        effect = self.effects.get(name)
        if effect is not None:
            effect()
        code = self.exit_codes.get(name, 0)
        return executor_module.WrapperRun(code, "" if code == 0 else self.outputs.get(name, f"{name} failed"))


class Environment:
    def __init__(self, root: Path, supervisor: FakeSupervisor) -> None:
        self.fs = root / "fs"
        (self.fs / "etc").mkdir(parents=True)
        (self.fs / "etc" / "group").write_text("clamav:x:110:\nrspamd:x:111:\n")
        self.wrappers = FakeWrappers()
        self.restrictions: str | None = "permit_mynetworks, reject_unauth_destination"
        self.port_listening = False
        self.configdump: dict[str, str] = {}
        self.postconf: dict[str, str] | None = None
        self.srs_postconf: dict[str, str] | None = None
        self.srs_ports_open = False
        self.live = root / "live"
        (self.live / "etc" / "postfix").mkdir(parents=True)
        (self.live / "etc" / "postfix" / "main.cf").write_text("smtpd_recipient_restrictions = a\n")
        (self.live / "etc" / "dovecot").mkdir()
        (self.live / "etc" / "dovecot" / "dovecot.conf").write_text("protocols = lmtp imap\n")
        (self.live / "etc" / "dovecot" / "link").symlink_to("dovecot.conf")
        pristine_module.build(root / "pristine", ["/etc/postfix", "/etc/dovecot", "/etc/opendkim"], ME, self.live)
        self.paths = executor_module.Paths(
            run_dir=root / "run",
            managed_dir=root / "managed",
            data_dir=root / "data",
            pristine_dir=root / "pristine",
            config_root=self.live,
            pristine_owner=ME,
            tls_dir=root / "tls",
            tls_group=os.getgid(),
            managed_group=os.getgid(),
        )
        for directory in (
            self.paths.run_dir,
            self.paths.active,
            self.paths.staging,
            self.paths.tls_staging,
            self.paths.managed_staging,
            self.paths.tls_dir,
        ):
            directory.mkdir(parents=True)
            directory.chmod(0o755)
        self.paths.staging.chmod(0o700)
        self.supervisor = supervisor
        self.executor = executor_module.Executor(
            self.paths,
            allowed_uids=frozenset({ME}),
            staging_owner=ME,
            active_owner=ME,
            supervisor=supervisor,
            wrappers=self.wrappers,
            monitor=executor_module.Monitor(root=self.fs),
            observe_size=lambda: _size_observation(1024),
            read_restrictions=lambda: self.restrictions,
            read_configdump=self.configdump.get,
            read_postconf=lambda: self.postconf,
            read_srs=lambda: self.srs_postconf,
            port_open=lambda port: (
                (port == executor_module.POSTGREY_PORT and self.port_listening)
                or (port in executor_module.SRS_PORTS and self.srs_ports_open)
            ),
        )

    def stage(self, name: str, text: str) -> Path:
        path = self.paths.staging / name
        path.write_text(text, encoding="ascii")
        return path

    def active(self, name: str) -> Path:
        return self.paths.active / name

    def apply(self, *names: str) -> dict[str, Any]:
        return self.executor.handle(ME, {"operation": "apply-start-settings", "params": {"variables": list(names)}})

    def active_listing(self) -> list[str]:
        return sorted(entry.name for entry in self.paths.active.iterdir())


def _size_observation(value: int | None) -> Any:
    now = datetime.now(UTC)
    state = "known" if value is not None else "unknown"
    return RunningObservation("mail.message_size_limit", state, value, now, now, "ehlo_size")


@pytest.fixture
def env(short_dir: Path) -> Environment:
    return Environment(short_dir, FakeSupervisor())


# --- request validation and caller -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "request_body",
    [
        None,
        [],
        "start-dms",
        {},
        {"operation": 7},
        {"operation": "start-dms", "params": []},
        {"operation": "start-dms", "params": {"program": "clamav"}},
        {"operation": "start-dms", "extra": 1},
        {"operation": "shell", "params": {"command": "id"}},
        {"operation": "supervisorctl", "params": {"arguments": ["stop", "all"]}},
        {"operation": "checksum-baseline", "params": {}},
    ],
)
def test_malformed_and_unknown_requests_have_no_effect(env: Environment, request_body: object) -> None:
    answer = env.executor.handle(ME, request_body)

    check(answer["ok"] is False)
    check_equal(env.supervisor.calls, [])
    check_equal(env.active_listing(), [])


def test_foreign_uid_is_refused_before_anything_is_parsed(env: Environment) -> None:
    env.stage("ENABLE_CLAMAV", "1")

    answer = env.executor.handle(
        ME + 1, {"operation": "apply-start-settings", "params": {"variables": ["ENABLE_CLAMAV"]}}
    )

    check(answer == {"ok": False, "error": f"caller uid {ME + 1} is not allowed"})
    check_equal(env.active_listing(), [])


def _roundtrip(env: Environment, request: dict[str, Any]) -> dict[str, Any]:
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with client, server:
        client.sendall(json.dumps(request).encode() + b"\n")
        executor_module.serve_connection(env.executor, server)
        return json.loads(client.recv(65536))


def test_socket_server_takes_the_caller_uid_from_the_kernel(env: Environment) -> None:
    request = {"operation": "read-state", "params": {"area": "dms"}}

    check(_roundtrip(env, request)["ok"] is True)

    env.executor.allowed_uids = frozenset({ME + 1})
    check(_roundtrip(env, request) == {"ok": False, "error": f"caller uid {ME} is not allowed"})


def test_socket_server_answers_garbage_and_oversize_without_effect(env: Environment) -> None:
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with client, server:
        client.sendall(b"not json\n")
        executor_module.serve_connection(env.executor, server)
        check(json.loads(client.recv(65536))["ok"] is False)
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with client, server:
        client.sendall(b"x" * (executor_module.MAX_REQUEST_BYTES + 5000))
        executor_module.serve_connection(env.executor, server)
        check(json.loads(client.recv(65536))["error"] == "the request is too large")
    check_equal(env.supervisor.calls, [])


def test_a_dropped_connection_names_the_operation_and_the_elapsed_time(
    env: Environment, caplog: pytest.LogCaptureFixture
) -> None:
    client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with server:
        client.sendall(json.dumps({"operation": "read-state", "params": {"area": "dms"}}).encode() + b"\n")
        client.close()
        executor_module.serve_connection(env.executor, server)
    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    check(len(warnings) == 1)
    check(re.fullmatch(r"connection dropped after \d+\.\d s during 'read-state': .*", warnings[0]) is not None)


def test_open_socket_replaces_a_stale_socket_and_refuses_other_files(env: Environment) -> None:
    server = executor_module.open_socket(env.paths, group=os.getgid(), owner=ME)
    server.close()
    check_equal(oct(env.paths.socket.stat().st_mode & 0o777), "0o660")
    again = executor_module.open_socket(env.paths, group=os.getgid(), owner=ME)
    again.close()
    env.paths.socket.unlink()
    env.paths.socket.write_text("not a socket")

    with pytest.raises(RuntimeError):
        executor_module.open_socket(env.paths, group=os.getgid(), owner=ME)


# --- start-dms and read-state ------------------------------------------------------------------------------


def test_start_dms_needs_the_setup_marker(env: Environment) -> None:
    answer = env.executor.handle(ME, {"operation": "start-dms"})

    check(answer["ok"] is False)
    check(("start", "mailserver") not in env.supervisor.calls)


def test_start_dms_refuses_a_marker_that_is_not_a_regular_file(env: Environment) -> None:
    env.paths.setup_marker.symlink_to(env.paths.run_dir)

    check(env.executor.handle(ME, {"operation": "start-dms"})["ok"] is False)
    check(("start", "mailserver") not in env.supervisor.calls)


def test_start_dms_starts_only_mailserver_and_drops_the_stale_failure_state(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.paths.failure_state.write_text('{"message": "old"}')
    env.supervisor.state = EXITED

    answer = env.executor.handle(ME, {"operation": "start-dms"})

    check(answer["ok"] is True)
    check_equal(answer["result"]["programs"]["mailserver"], "RUNNING")
    check(not env.paths.failure_state.exists())
    check_equal(env.supervisor.calls, [("status", "mailserver"), ("start", "mailserver"), ("status", None)])


@pytest.mark.parametrize(("start_exit", "reaches_running"), [(1, True), (0, False)])
def test_start_dms_fails_when_the_start_fails_or_mailserver_is_not_running(
    env: Environment, start_exit: int, reaches_running: bool
) -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = STOPPED
    env.supervisor.start_exit = start_exit
    env.supervisor.start_reaches_running = reaches_running

    answer = env.executor.handle(ME, {"operation": "start-dms"})

    check(answer["ok"] is False)
    check_equal(answer["data"]["programs"]["mailserver"], "STOPPED")


def _dirty_live_tree(env: Environment) -> None:
    (env.live / "etc" / "postfix" / "main.cf").write_text("smtpd_recipient_restrictions = a b b\n")
    (env.live / "etc" / "postfix" / "extra.cf").write_text("x")
    (env.live / "etc" / "dovecot" / "dovecot.conf").write_text("protocols = lmtp imap imap\n")
    (env.live / "etc" / "dovecot" / "link").unlink()
    (env.live / "etc" / "dovecot" / "link").write_text("not a link")
    (env.live / "etc" / "opendkim").mkdir()
    (env.live / "etc" / "opendkim" / "key").write_text("k")


def test_start_dms_after_a_failure_restores_the_pristine_trees_completely(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.paths.failure_state.write_text('{"message": "aborted"}')
    env.supervisor.state = EXITED
    _dirty_live_tree(env)

    answer = env.executor.handle(ME, {"operation": "start-dms"})

    check(answer["ok"] is True)
    check_equal((env.live / "etc" / "postfix" / "main.cf").read_text(), "smtpd_recipient_restrictions = a\n")
    check_equal(sorted(p.name for p in (env.live / "etc" / "postfix").iterdir()), ["main.cf"])
    check_equal((env.live / "etc" / "dovecot" / "dovecot.conf").read_text(), "protocols = lmtp imap\n")
    check_equal((env.live / "etc" / "dovecot" / "link").readlink(), Path("dovecot.conf"))
    check(not (env.live / "etc" / "opendkim").exists())


def test_start_dms_without_a_failure_state_leaves_the_trees_alone(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = EXITED
    _dirty_live_tree(env)

    check(env.executor.handle(ME, {"operation": "start-dms"})["ok"] is True)
    check((env.live / "etc" / "postfix" / "extra.cf").exists())


def test_restore_never_follows_a_link_out_of_the_tree(env: Environment, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    postfix = env.live / "etc" / "postfix"
    (postfix / "extra").symlink_to(outside)
    (postfix / "main.cf").unlink()
    (postfix / "main.cf").symlink_to(outside / "keep")
    env.paths.setup_marker.write_text("")
    env.paths.failure_state.write_text("{}")
    env.supervisor.state = EXITED

    check(env.executor.handle(ME, {"operation": "start-dms"})["ok"] is True)
    check_equal((outside / "keep").read_text(), "keep")
    check_equal((postfix / "main.cf").read_text(), "smtpd_recipient_restrictions = a\n")
    check(not (postfix / "extra").exists())


def test_start_dms_refuses_and_does_not_start_when_the_store_is_untrusted(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.paths.failure_state.write_text("{}")
    env.supervisor.state = EXITED
    env.paths.pristine_dir.chmod(0o777)

    answer = env.executor.handle(ME, {"operation": "start-dms"})

    check(answer["ok"] is False)
    check(("start", "mailserver") not in env.supervisor.calls)
    check(env.paths.failure_state.exists())


def test_start_dms_refuses_a_running_mailserver(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = RUNNING

    check(env.executor.handle(ME, {"operation": "start-dms"})["ok"] is False)
    check(("start", "mailserver") not in env.supervisor.calls)


def test_read_state_dms_reports_programs_and_the_failure_state(env: Environment) -> None:
    env.paths.failure_state.write_text(json.dumps({"phase": "stopped", "message": "boom", "time": "t"}))
    env.supervisor.state = EXITED

    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "dms"}})

    check(answer["ok"] is True)
    check(answer["result"]["dms_running"] is False)
    check_equal(answer["result"]["failure_state"]["message"], "boom")
    # Only listed DMS programs are reported; the image's own programs never are.
    check("image-init" not in answer["result"]["programs"])


def test_read_state_marks_a_broken_failure_file_instead_of_failing(env: Environment) -> None:
    env.paths.failure_state.write_text("{broken")

    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "dms"}})

    check_equal(answer["result"]["failure_state"]["phase"], "unreadable")


@pytest.mark.parametrize(
    "params", [{}, {"area": "everything"}, {"area": 1}, {"area": "dms", "x": 1}, {"area": "mailbox"}]
)
def test_read_state_accepts_one_listed_area_only(env: Environment, params: dict[str, Any]) -> None:
    check(env.executor.handle(ME, {"operation": "read-state", "params": params})["ok"] is False)


# --- apply-start-settings ----------------------------------------------------------------------------------


def test_apply_replaces_the_active_files_with_the_staged_text_and_the_hostname_last(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.stage("OVERRIDE_HOSTNAME", "mail.example.org")
    env.stage("ENABLE_CLAMAV", "1")
    env.stage("LOGROTATE_INTERVAL", "weekly")
    order: list[str] = []
    original = executor_module.Executor.rename_entry
    monkeypatch.setattr(
        executor_module.Executor,
        "rename_entry",
        staticmethod(lambda directory, source, target: (order.append(target), original(directory, source, target))[1]),
    )

    answer = env.apply("OVERRIDE_HOSTNAME", "ENABLE_CLAMAV", "LOGROTATE_INTERVAL")

    check_equal(answer["result"]["applied"], ["ENABLE_CLAMAV", "LOGROTATE_INTERVAL", "OVERRIDE_HOSTNAME"])
    check_equal(order, answer["result"]["applied"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "1")
    check_equal(env.active("OVERRIDE_HOSTNAME").read_text(), "mail.example.org")
    check_equal(oct(env.active("ENABLE_CLAMAV").stat().st_mode & 0o777), "0o644")
    check_equal(env.active_listing(), ["ENABLE_CLAMAV", "LOGROTATE_INTERVAL", "OVERRIDE_HOSTNAME"])


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"variables": []},
        {"variables": "ENABLE_CLAMAV"},
        {"variables": [1]},
        {"variables": ["../ENABLE_CLAMAV"]},
        {"variables": ["NOT_A_START_VARIABLE"]},
        {"variables": ["ENABLE_CLAMAV", "ENABLE_CLAMAV"]},
        {"variables": ["ENABLE_CLAMAV"], "path": "/etc/passwd"},
    ],
)
def test_apply_takes_only_names_of_the_start_set(env: Environment, params: dict[str, Any]) -> None:
    env.stage("ENABLE_CLAMAV", "1")

    check(env.executor.handle(ME, {"operation": "apply-start-settings", "params": params})["ok"] is False)
    check_equal(env.active_listing(), [])


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("ENABLE_CLAMAV", "1; id"),
        ("ENABLE_CLAMAV", "$(id)"),
        ("ENABLE_CLAMAV", "1\n"),
        ("ENABLE_CLAMAV", "1 "),
        ("ENABLE_CLAMAV", "2"),
        ("ENABLE_CLAMAV", ""),
        ("LOGROTATE_INTERVAL", "hourly"),
        ("LOGROTATE_INTERVAL", "weekly'; touch /x; '"),
        ("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "21"),
        ("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "-1"),
        ("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "6.5"),
        ("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "6; id"),
        ("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", ""),
        ("RSPAMD_HFILTER", "2"),
        ("POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME", "2"),
        ("POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME", "1; id"),
        ("MARK_SPAM_AS_READ", "$(id)"),
        ("OVERRIDE_HOSTNAME", "mail.example.org`id`"),
        ("OVERRIDE_HOSTNAME", "a b"),
        ("TZ", "Europe/Berlin"),
    ],
)
def test_shell_unsafe_and_invalid_values_never_reach_the_active_directory(
    env: Environment, name: str, text: str
) -> None:
    env.stage(name, text)

    check(env.apply(name)["ok"] is False)
    check_equal(env.active_listing(), [])


def test_one_invalid_file_applies_nothing(env: Environment) -> None:
    env.stage("ENABLE_CLAMAV", "1")
    env.stage("LOGROTATE_INTERVAL", "hourly")

    check(env.apply("ENABLE_CLAMAV", "LOGROTATE_INTERVAL")["ok"] is False)
    check_equal(env.active_listing(), [])


def test_missing_staged_file_is_refused(env: Environment) -> None:
    check(env.apply("ENABLE_CLAMAV")["ok"] is False)


def test_symlink_in_staging_is_not_followed(env: Environment, tmp_path: Path) -> None:
    secret = tmp_path / "root-file"
    secret.write_text("1")
    (env.paths.staging / "ENABLE_CLAMAV").symlink_to(secret)

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check_equal(env.active_listing(), [])


def test_hard_link_in_staging_is_refused(env: Environment, tmp_path: Path) -> None:
    target = tmp_path / "other-name"
    target.write_text("1")
    os.link(target, env.paths.staging / "ENABLE_CLAMAV")

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check("links" in answer["error"])
    check_equal(env.active_listing(), [])


def test_staging_file_of_a_foreign_owner_is_refused(env: Environment) -> None:
    env.stage("ENABLE_CLAMAV", "1")
    env.executor.staging_owner = ME + 1

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check("owned by uid" in answer["error"])
    check_equal(env.active_listing(), [])


def test_staging_entries_that_are_not_regular_files_or_are_too_large_are_refused(env: Environment) -> None:
    os.mkfifo(env.paths.staging / "ENABLE_CLAMAV")
    env.stage("LOGROTATE_INTERVAL", "weekly" + " " * executor_module.MAX_STAGED_BYTES)

    check(env.apply("ENABLE_CLAMAV")["ok"] is False)
    check(env.apply("LOGROTATE_INTERVAL")["ok"] is False)
    check_equal(env.active_listing(), [])


def test_staging_directory_that_is_a_symlink_is_refused(env: Environment, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "ENABLE_CLAMAV").write_text("1")
    env.paths.staging.rmdir()
    env.paths.staging.symlink_to(elsewhere)

    check(env.apply("ENABLE_CLAMAV")["ok"] is False)
    check_equal(env.active_listing(), [])


def test_active_directory_the_manager_can_write_is_refused(env: Environment) -> None:
    env.stage("ENABLE_CLAMAV", "1")
    env.paths.active.chmod(0o775)

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check_equal(env.active_listing(), [])


def test_swapping_the_staging_file_after_it_was_read_changes_nothing(env: Environment) -> None:
    staged = env.stage("ENABLE_CLAMAV", "1")

    def swap() -> None:
        staged.unlink()
        staged.write_text("0")

    env.executor.after_read = swap

    check(env.apply("ENABLE_CLAMAV")["ok"] is True)
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "1")
    check_equal(staged.read_text(), "0")


def test_a_failed_replacement_restores_the_previous_active_files(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.active("ENABLE_CLAMAV").write_text("0")
    env.stage("ENABLE_CLAMAV", "1")
    env.stage("LOGROTATE_INTERVAL", "daily")
    env.stage("OVERRIDE_HOSTNAME", "mail.example.org")
    original = executor_module.Executor.rename_entry
    calls: list[str] = []

    def failing(directory: int, source: str, target: str) -> None:
        calls.append(target)
        if target == "OVERRIDE_HOSTNAME" and len(calls) == FAILING_RENAME:
            raise OSError(28, "No space left on device")
        original(directory, source, target)

    monkeypatch.setattr(executor_module.Executor, "rename_entry", staticmethod(failing))

    answer = env.apply("ENABLE_CLAMAV", "LOGROTATE_INTERVAL", "OVERRIDE_HOSTNAME")

    check(answer["ok"] is False)
    # The earlier active value is back, files that did not exist are gone again, and no temporary file is left.
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")
    check_equal(env.active_listing(), ["ENABLE_CLAMAV"])


# --- read-services ------------------------------------------------------------------------------------------


def test_read_services_answers_program_names_and_states_of_the_fixed_set_only(env: Environment) -> None:
    env.supervisor.state = "mailserver  RUNNING  pid 7, uptime 0:01:00\n"
    env.supervisor.extra = (
        "clamav       FATAL     Exited too quickly\n"
        "postgrey     STOPPED   Not started\n"
        "fail2ban     BACKOFF   Exited too quickly\n"
        "dms-manager  RUNNING   pid 9\n"
        "evil\x1b[31m     RUNNING   x\n"
        "opendkim     SURPRISE  x\n"
    )
    answer = env.executor.handle(ME, {"operation": "read-services", "params": {}})
    check(answer["ok"] is True)
    check_equal(
        answer["result"],
        {"programs": {"mailserver": "RUNNING", "clamav": "FATAL", "postgrey": "STOPPED", "fail2ban": "BACKOFF"}},
    )
    check_equal(env.supervisor.calls, [("status", None)])


def test_read_services_takes_no_parameters_and_an_empty_status_is_an_empty_answer(env: Environment) -> None:
    env.supervisor.state, env.supervisor.extra = "", ""
    check_equal(env.executor.handle(ME, {"operation": "read-services", "params": {}})["result"], {"programs": {}})
    refused = env.executor.handle(ME, {"operation": "read-services", "params": {"program": "clamav"}})
    check(refused["ok"] is False)
    check_equal(env.supervisor.calls, [("status", None)])


# --- no program outside the list ---------------------------------------------------------------------------


def test_catalog_and_dispatch_cover_the_same_operations(env: Environment) -> None:
    for operation in executor_module.OPERATION_CATALOG:
        env.executor.handle(ME, {"operation": operation, "params": {}})
    answer = env.executor.handle(ME, {"operation": "checksum-baseline", "params": {}})

    check(answer["ok"] is False)
    check_equal(
        set(executor_module.OPERATION_CATALOG),
        {
            "start-dms",
            "read-state",
            "read-services",
            "apply-start-settings",
            "install-tls",
            "install-managed",
            "install-dkim-key",
            "set-dkim-selector",
            "set-spam-rules",
            "train-spam",
        },
    )
    for entry in executor_module.OPERATION_CATALOG.values():
        check_equal(set(entry), {"programs", "opens_paths"})


def test_hostile_requests_start_no_program_besides_mailserver(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    hostile = [
        {"operation": "start-dms", "params": {"program": "clamav"}},
        {"operation": "start-dms", "params": {"arguments": ["start", "all"]}},
        {"operation": "read-state", "params": {"area": "dms; supervisorctl stop all"}},
        {"operation": "apply-start-settings", "params": {"variables": ["ENABLE_CLAMAV"], "restart": "clamav"}},
        {"operation": "restart", "params": {"program": "postfix"}},
    ]
    for request in hostile:
        check(env.executor.handle(ME, request)["ok"] is False)

    check_equal(env.supervisor.calls, [])


def test_supervisorctl_wrapper_queries_only_listed_programs() -> None:
    with pytest.raises(ValueError, match="cannot be queried alone"):
        executor_module.SupervisorCtl().status("clamav")


def test_status_parser_keeps_dms_programs_only() -> None:
    text = "mailserver   RUNNING  pid 1\ndms-manager  RUNNING  pid 2\nclamav       FATAL  x\nimage-init   EXITED  y\n"

    check_equal(executor_module.parse_status(text), {"mailserver": "RUNNING", "clamav": "FATAL"})


def test_the_abort_patch_stops_exactly_the_dms_programs_the_executor_knows() -> None:
    patch = (Path(__file__).resolve().parents[2] / "docker" / "image" / "patches" / "error.sh").read_text()
    listed = re.search(r"DMS_PROGRAMS=\(([^)]*)\)", patch)
    if listed is None:
        pytest.fail("the patch has no DMS_PROGRAMS list")

    # `mailserver` ends itself through SIGUSR1 and is never stopped through supervisorctl (Requirement 3.7).
    check_equal(set(listed.group(1).split()), set(executor_module.DMS_PROGRAMS) - {"mailserver"})


def _run_patch_function(tmp_path: Path, name: str, status: str) -> str:
    patch = (Path(__file__).resolve().parents[2] / "docker" / "image" / "patches" / "error.sh").read_text()
    body = re.search(rf"^function {name}\(\) \{{\n.*?^\}}\n", patch, re.MULTILINE | re.DOTALL)
    if body is None:
        pytest.fail(f"the patch has no function {name}")
    stub = tmp_path / "supervisorctl"
    stub.write_text(f"#!/bin/bash\ncat <<'EOF'\n{status}EOF\n")
    stub.chmod(0o755)
    script = f"DMS_PROGRAMS=(dovecot clamav rspamd)\n{body.group(0)}\n{name}\n"
    done = subprocess.run(
        ["/usr/bin/bash", "-s"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
    )
    return done.stdout


def test_the_abort_patch_counts_everything_but_a_confirmed_stop_as_still_up(tmp_path: Path) -> None:
    status = (
        "dovecot  BACKOFF  Exited too quickly\n"
        "clamav   STOPPED  Not started\n"
        "rspamd   UNKNOWN  odd\n"
        "dms-manager  RUNNING  pid 2\n"
    )
    check_equal(_run_patch_function(tmp_path, "_programs_still_up", status).split(), ["dovecot", "rspamd"])
    gone = "dovecot  FATAL  x\nclamav  EXITED  y\n"
    check_equal(_run_patch_function(tmp_path, "_programs_still_up", gone).split(), ["rspamd"])


def test_the_srs_wrapper_fails_when_postconf_cannot_be_read_while_checking_the_unset_parameters() -> None:
    wrapper = (Path(__file__).resolve().parents[2] / "docker" / "image" / "wrappers" / "srs-apply").read_text()
    body = re.search(r"^function srs_observe_off\(\) \{\n.*?^\}\n", wrapper, re.MULTILINE | re.DOTALL)
    if body is None:
        pytest.fail("the wrapper has no function srs_observe_off")
    script = (
        "SRS_PARAMETERS=(sender_canonical_maps)\n"
        'dms_fail() { echo "FAIL: $1 ${2:-1}"; exit "${2:-1}"; }\n'
        'dms_timeout() { echo "ignored"; return 7; }\n'
        "dms_program_state() { echo STOPPED; }\n"
        f"{body.group(0)}\nsrs_observe_off\n"
    )
    done = subprocess.run(["/usr/bin/bash", "-s"], input=script, capture_output=True, text=True, check=False)
    check_equal(done.stdout.strip(), "FAIL: cannot read sender_canonical_maps 1")


# --- ClamAV handler and side-effect measurement (Requirements 8.9, 8.10, 6.3) ------------------------------

ANTIVIRUS = "etc/rspamd/local.d/antivirus.conf"
AMAVIS = "etc/amavis/conf.d/61-dms_auto_generated"
BYPASS = "@bypass_virus_checks_maps = (1);"
RUNNING_PROGRAMS = (
    "dovecot                          RUNNING   pid 7, uptime 0:01:00\n"
    "clamav                           STOPPED   Not started\n"
    "rspamd                           RUNNING   pid 8, uptime 0:01:00\n"
)
CLAMAV_RUNNING = RUNNING_PROGRAMS.replace(
    "clamav                           STOPPED   Not started",
    "clamav                           RUNNING   pid 9, uptime 0:00:02",
)


def _fs_write(env: Environment, relative: str, text: str) -> None:
    path = env.fs / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _prepare_running_dms(env: Environment, *, switch: str = "0") -> None:
    """DMS is up with ClamAV off: setup marker, active switch, supervisor state and the OFF files."""
    env.paths.setup_marker.write_text("")
    env.active("ENABLE_CLAMAV").write_text(switch)
    env.active("ENABLE_RSPAMD").write_text("1")
    env.supervisor.state = RUNNING
    env.supervisor.extra = RUNNING_PROGRAMS
    _fs_write(env, ANTIVIRUS, "enabled = false;\n")
    _fs_write(env, AMAVIS, f"use strict;\n{BYPASS}\n1;  # ensure a defined return\n")


def _switch_on_effects(env: Environment) -> Any:
    def effects() -> None:
        _fs_write(env, ANTIVIRUS, "enabled = true;\n")
        _fs_write(env, AMAVIS, "use strict;\n1;  # ensure a defined return\n")
        _fs_write(env, "etc/cron.d/clamav-freshclam", "17 1-23/6 * * * clamav /usr/bin/freshclam --quiet\n")
        _fs_write(env, "etc/logrotate.d/clamav-daemon", "/var/log/clamav/clamav.log {}\n")
        _fs_write(env, "etc/group", "clamav:x:110:_rspamd\nrspamd:x:111:\n")
        env.supervisor.extra = CLAMAV_RUNNING

    return effects


def test_switching_clamav_on_runs_one_wrapper_and_reports_expected_measured_and_deviations(env: Environment) -> None:
    _prepare_running_dms(env)
    env.wrappers.effects["clamav-on"] = _switch_on_effects(env)
    env.stage("ENABLE_CLAMAV", "1")

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["clamav-on"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "1")
    [step] = answer["result"]["steps"]
    check_equal(step["wrapper"], "clamav-on")
    check_equal(step["deviations"], [])
    check(f"/{ANTIVIRUS}" in step["measured"]["changed_paths"], "the measurement missed antivirus.conf")
    check_equal(step["measured"]["changed_groups"], {"clamav": ["_rspamd"]})
    check_equal(step["expected"]["programs"]["clamav"], "RUNNING")


def test_an_unchanged_switch_a_missing_marker_and_other_variables_run_no_wrapper(env: Environment) -> None:
    _prepare_running_dms(env, switch="1")
    env.stage("ENABLE_CLAMAV", "1")
    env.stage("LOGROTATE_INTERVAL", "weekly")
    check(env.apply("ENABLE_CLAMAV", "LOGROTATE_INTERVAL")["ok"] is True)
    env.paths.setup_marker.unlink()
    env.stage("ENABLE_CLAMAV", "0")
    check(env.apply("ENABLE_CLAMAV")["ok"] is True)

    check_equal(env.wrappers.calls, [])


def test_a_first_write_of_the_default_value_is_not_a_change(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.stage("ENABLE_CLAMAV", "0")
    check(env.apply("ENABLE_CLAMAV")["ok"] is True)

    check_equal(env.wrappers.calls, [])


def test_a_change_outside_the_expected_paths_fails_the_apply(env: Environment) -> None:
    _prepare_running_dms(env)
    switch_on = _switch_on_effects(env)

    def effects() -> None:
        switch_on()
        _fs_write(env, "etc/postfix/main.cf", "mydestination =\n")

    env.wrappers.effects["clamav-on"] = effects
    env.stage("ENABLE_CLAMAV", "1")

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check_equal(answer["data"]["steps"][0]["deviations"], ["unexpected change of /etc/postfix/main.cf"])
    check_equal(env.wrappers.calls, ["clamav-on", "clamav-off"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")


def test_a_program_that_is_not_in_the_expected_state_fails_the_apply_although_the_wrapper_exits_zero(
    env: Environment,
) -> None:
    _prepare_running_dms(env)
    switch_on = _switch_on_effects(env)

    def effects() -> None:
        switch_on()
        env.supervisor.extra = CLAMAV_RUNNING.replace("rspamd                           RUNNING", "rspamd   FATAL  ")

    env.wrappers.effects["clamav-on"] = effects
    env.stage("ENABLE_CLAMAV", "1")

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check_equal(answer["data"]["steps"][0]["exit_code"], 0)
    check_equal(answer["data"]["steps"][0]["deviations"], ["program rspamd is FATAL, expected RUNNING"])
    check_equal(env.wrappers.calls, ["clamav-on", "clamav-off"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")


def test_a_failed_wrapper_puts_the_value_back_and_runs_the_counter_wrapper(env: Environment) -> None:
    _prepare_running_dms(env)
    env.wrappers.exit_codes["clamav-on"] = 1
    env.stage("ENABLE_CLAMAV", "1")

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check_equal(env.wrappers.calls, ["clamav-on", "clamav-off"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")
    check_equal([step["wrapper"] for step in answer["data"]["steps"]], ["clamav-on", "clamav-off"])
    check_equal(answer["data"]["steps"][0]["exit_code"], 1)


def _fail_snapshot_on(monkeypatch: pytest.MonkeyPatch, *numbers: int) -> None:
    """Make the n-th watched-state snapshot of the apply raise (two snapshots per measured step)."""
    snapshot = executor_module.Monitor.snapshot
    calls = 0

    def counting(monitor: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls in numbers:
            message = f"injected snapshot failure {calls}"
            raise RuntimeError(message)
        return snapshot(monitor)

    monkeypatch.setattr(executor_module.Monitor, "snapshot", counting)


@pytest.mark.parametrize("failing_snapshot", [1, 2])
def test_an_unexpected_error_while_measuring_a_step_restores_the_previous_values(
    env: Environment, monkeypatch: pytest.MonkeyPatch, failing_snapshot: int
) -> None:
    _prepare_running_dms(env)
    _fail_snapshot_on(monkeypatch, failing_snapshot)
    env.stage("ENABLE_CLAMAV", "1")
    answer = env.apply("ENABLE_CLAMAV")
    check(answer["ok"] is False)
    check("interrupted by RuntimeError" in answer["error"], answer["error"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")
    check_equal(answer["data"]["restore"]["status"], "restored")
    check_equal(env.wrappers.calls[-1], "clamav-off")


def test_an_unexpected_error_in_a_wrapper_run_restores_the_previous_values(env: Environment) -> None:
    _prepare_running_dms(env)

    def explode() -> None:
        env.wrappers.effects.pop("clamav-on")
        message = "injected wrapper error"
        raise RuntimeError(message)

    env.wrappers.effects["clamav-on"] = explode
    env.stage("ENABLE_CLAMAV", "1")
    answer = env.apply("ENABLE_CLAMAV")
    check(answer["ok"] is False)
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")
    check_equal(env.wrappers.calls, ["clamav-on", "clamav-off"])
    check_equal(answer["data"]["restore"]["status"], "restored")


def test_a_failing_counter_wrapper_is_its_own_restore_failure(env: Environment) -> None:
    _prepare_running_dms(env)
    env.wrappers.exit_codes["clamav-on"] = 1
    env.wrappers.exit_codes["clamav-off"] = 1
    env.stage("ENABLE_CLAMAV", "1")
    answer = env.apply("ENABLE_CLAMAV")
    check(answer["ok"] is False)
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")
    restore = answer["data"]["restore"]
    check_equal(
        (restore["status"], restore["failed_counters"], restore["failed_files"]),
        ("partially_restored", ["clamav-off"], []),
    )
    check("counter wrapper failed: clamav-off" in answer["error"], answer["error"])
    check("previous values are back" in answer["error"])


def test_a_counter_wrapper_that_cannot_be_measured_leaves_the_restore_unverified(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_running_dms(env)
    env.wrappers.exit_codes["clamav-on"] = 1
    _fail_snapshot_on(monkeypatch, 3)
    env.stage("ENABLE_CLAMAV", "1")
    answer = env.apply("ENABLE_CLAMAV")
    check(answer["ok"] is False)
    restore = answer["data"]["restore"]
    check_equal((restore["status"], restore["unverified_counters"]), ("unverified", ["clamav-off"]))


def test_a_restored_failure_reports_the_restored_status(env: Environment) -> None:
    _prepare_running_dms(env)
    env.wrappers.exit_codes["clamav-on"] = 1
    env.stage("ENABLE_CLAMAV", "1")
    check_equal(env.apply("ENABLE_CLAMAV")["data"]["restore"]["status"], "restored")


def test_a_failed_wrapper_after_a_first_write_removes_the_file_again(env: Environment) -> None:
    _prepare_running_dms(env)
    env.active("ENABLE_CLAMAV").unlink()
    env.wrappers.exit_codes["clamav-on"] = 1
    env.stage("ENABLE_CLAMAV", "1")

    check(env.apply("ENABLE_CLAMAV")["ok"] is False)

    check(not env.active("ENABLE_CLAMAV").exists(), "the first write was not taken back")


def test_a_wrapper_name_without_a_script_is_refused_and_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []
    monkeypatch.setattr(executor_module.subprocess, "run", lambda *args, **_kwargs: started.append(args))
    monkeypatch.setattr(
        executor_module, "WRAPPER_NAMES", frozenset({*executor_module.WRAPPER_NAMES, "unknown-wrapper"})
    )

    with pytest.raises(ValueError, match="no wrapper script"):
        executor_module.SubprocessWrappers().run("unknown-wrapper")
    check_equal(started, [])


def test_a_restore_that_fails_is_reported_as_incomplete_not_as_restored(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_running_dms(env)
    env.wrappers.exit_codes["clamav-on"] = 1
    env.stage("ENABLE_CLAMAV", "1")
    monkeypatch.setattr(executor_module.Executor, "_restore", lambda *_args: False)

    answer = env.apply("ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check("could not be restored for ENABLE_CLAMAV" in answer["error"], answer["error"])
    check("previous values are back" not in answer["error"])
    check("clamav-on failed with exit code 1" in answer["error"], "the original failure was lost")


def test_the_wrapper_runner_starts_only_the_named_wrappers() -> None:
    with pytest.raises(ValueError, match="is not a wrapper"):
        executor_module.SubprocessWrappers().run("clamav-on; id")
    check_equal(
        sorted(executor_module.WRAPPER_NAMES),
        [
            "clamav-off",
            "clamav-on",
            "dovecot-apply",
            "fail2ban-off",
            "fail2ban-on",
            "postfix-apply",
            "postgrey-off",
            "postgrey-on",
            "reports-apply",
            "rspamd-apply",
            "srs-apply",
        ],
    )
    check_equal(set(executor_module.EXPECTED_CHANGES), executor_module.WRAPPER_NAMES)


def _read_clamav(env: Environment) -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "clamav"}})
    check(answer["ok"] is True, str(answer))
    return answer["result"]


def test_the_clamav_observation_confirms_a_state_only_when_every_applicable_check_agrees(env: Environment) -> None:
    _prepare_running_dms(env)
    check_equal(_read_clamav(env)["enabled"], False)

    _switch_on_effects(env)()
    check_equal(_read_clamav(env)["enabled"], True)


@pytest.mark.parametrize("damage", ["amavis", "group", "program", "cron", "consumer"])
def test_a_half_switched_state_is_neither_on_nor_off(env: Environment, damage: str) -> None:
    _prepare_running_dms(env)
    _switch_on_effects(env)()
    if damage == "amavis":
        _fs_write(env, AMAVIS, f"use strict;\n{BYPASS}\n1;  # ensure a defined return\n")
    elif damage == "group":
        _fs_write(env, "etc/group", "clamav:x:110:\nrspamd:x:111:\n")
    elif damage == "program":
        env.supervisor.extra = RUNNING_PROGRAMS
    elif damage == "consumer":
        env.supervisor.extra = CLAMAV_RUNNING.replace("rspamd                           RUNNING", "rspamd   FATAL  ")
    else:
        (env.fs / "etc/cron.d/clamav-freshclam").unlink()

    state = _read_clamav(env)
    check_equal(state["enabled"], None)
    if damage == "consumer":
        check_equal((state["program"], state["checks"]["consumers"]["on"]), ("RUNNING", False))


def test_the_clamav_observation_is_unknown_while_dms_is_not_running(env: Environment) -> None:
    _prepare_running_dms(env)
    env.supervisor.state = STOPPED

    state = _read_clamav(env)

    check_equal(state["enabled"], None)
    check_equal(state["dms_running"], False)


# --- Postgrey handler (H1) ---------------------------------------------------------------------------------
FRAGMENT = executor_module.POSTGREY_FRAGMENT
MAIN_CF = "etc/postfix/main.cf"
PG_STOPPED = "postgrey                         STOPPED   Not started\n"
PG_RUNNING = "postgrey                         RUNNING   pid 12, uptime 0:00:02\n"


def _prepare_postgrey(env: Environment, *, switch: str = "0") -> None:
    """DMS is up with Postgrey off: marker, active switch, supervisor state and an unchanged main.cf."""
    env.paths.setup_marker.write_text("")
    env.active("ENABLE_POSTGREY").write_text(switch)
    env.supervisor.state = RUNNING
    env.supervisor.extra = RUNNING_PROGRAMS + PG_STOPPED
    _fs_write(env, MAIN_CF, "smtpd_recipient_restrictions = permit_mynetworks\n")
    env.restrictions = "permit_mynetworks"


def _postgrey_on_effects(env: Environment) -> Any:
    def effects() -> None:
        _fs_write(env, MAIN_CF, f"smtpd_recipient_restrictions = permit_mynetworks, {FRAGMENT}\n")
        _fs_write(env, "etc/default/postgrey", 'POSTGREY_OPTS="--inet=127.0.0.1:10023 --delay=300"\n')
        env.supervisor.extra = RUNNING_PROGRAMS + PG_RUNNING
        env.restrictions = f"permit_mynetworks, {FRAGMENT}"
        env.port_listening = True

    return effects


def _postgrey_off_effects(env: Environment) -> Any:
    def effects() -> None:
        _fs_write(env, MAIN_CF, "smtpd_recipient_restrictions = permit_mynetworks\n")
        env.supervisor.extra = RUNNING_PROGRAMS + PG_STOPPED
        env.restrictions = "permit_mynetworks"
        env.port_listening = False

    return effects


def _read_services(env: Environment) -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "services"}})
    check(answer["ok"] is True, str(answer))
    return answer["result"]


def test_switching_postgrey_runs_its_own_wrapper_pair_and_nothing_of_clamav(env: Environment) -> None:
    _prepare_postgrey(env)
    env.wrappers.effects["postgrey-on"] = _postgrey_on_effects(env)
    env.wrappers.effects["postgrey-off"] = _postgrey_off_effects(env)

    env.stage("ENABLE_POSTGREY", "1")
    on = env.apply("ENABLE_POSTGREY")
    check(on["ok"] is True, str(on))
    check_equal(on["result"]["steps"][0]["deviations"], [])
    check_equal(on["result"]["steps"][0]["expected"]["programs"]["postgrey"], "RUNNING")
    check_equal(_read_services(env)["enabled"], True)

    env.stage("ENABLE_POSTGREY", "0")
    off = env.apply("ENABLE_POSTGREY")
    check(off["ok"] is True, str(off))
    check_equal(off["result"]["steps"][0]["deviations"], [])
    check_equal(_read_services(env)["enabled"], False)
    check_equal(env.wrappers.calls, ["postgrey-on", "postgrey-off"])


def test_a_postgrey_program_that_did_not_start_fails_the_apply_although_the_wrapper_exits_zero(
    env: Environment,
) -> None:
    _prepare_postgrey(env)
    switch_on = _postgrey_on_effects(env)

    def effects() -> None:
        switch_on()
        env.supervisor.extra = RUNNING_PROGRAMS + PG_STOPPED

    env.wrappers.effects["postgrey-on"] = effects
    env.stage("ENABLE_POSTGREY", "1")

    answer = env.apply("ENABLE_POSTGREY")

    check(answer["ok"] is False)
    check_equal(answer["data"]["steps"][0]["deviations"], ["program postgrey is STOPPED, expected RUNNING"])
    check_equal(env.wrappers.calls, ["postgrey-on", "postgrey-off"])
    check_equal(env.active("ENABLE_POSTGREY").read_text(), "0")


def test_a_refusing_postgrey_wrapper_gives_its_reason_and_the_previous_value_comes_back(env: Environment) -> None:
    _prepare_postgrey(env)
    env.wrappers.exit_codes["postgrey-on"] = 3
    env.stage("ENABLE_POSTGREY", "1")

    answer = env.apply("ENABLE_POSTGREY")

    check(answer["ok"] is False)
    check("postgrey-on failed with exit code 3 (postgrey-on failed)" in answer["error"], answer["error"])
    check_equal(env.active("ENABLE_POSTGREY").read_text(), "0")
    check_equal(env.wrappers.calls, ["postgrey-on", "postgrey-off"])


def test_two_switches_in_one_apply_run_in_order_and_a_failure_of_the_second_undoes_both(env: Environment) -> None:
    _prepare_running_dms(env)
    _prepare_postgrey(env)
    clamav_on = _switch_on_effects(env)

    def clamav_effects() -> None:
        clamav_on()
        env.supervisor.extra += PG_STOPPED

    env.wrappers.effects["clamav-on"] = clamav_effects
    env.wrappers.exit_codes["postgrey-on"] = 1
    env.stage("ENABLE_CLAMAV", "1")
    env.stage("ENABLE_POSTGREY", "1")

    answer = env.apply("ENABLE_POSTGREY", "ENABLE_CLAMAV")

    check(answer["ok"] is False)
    check_equal(env.wrappers.calls, ["clamav-on", "postgrey-on", "postgrey-off", "clamav-off"])
    check_equal(env.active("ENABLE_CLAMAV").read_text(), "0")
    check_equal(env.active("ENABLE_POSTGREY").read_text(), "0")


@pytest.mark.parametrize("damage", ["duplicate", "program", "port", "unreadable"])
def test_a_half_switched_postgrey_is_neither_on_nor_off(env: Environment, damage: str) -> None:
    _prepare_postgrey(env)
    _postgrey_on_effects(env)()
    if damage == "duplicate":
        env.restrictions = f"permit_mynetworks, {FRAGMENT}, {FRAGMENT}"
    elif damage == "program":
        env.supervisor.extra = RUNNING_PROGRAMS + PG_STOPPED
    elif damage == "port":
        env.port_listening = False
    else:
        env.restrictions = None

    state = _read_services(env)

    check_equal(state["enabled"], None)
    if damage == "duplicate":
        check_equal(state["fragment_count"], 2)


def test_the_postgrey_observation_is_unknown_while_dms_is_not_running(env: Environment) -> None:
    _prepare_postgrey(env)
    env.supervisor.state = STOPPED

    state = _read_services(env)

    check_equal((state["enabled"], state["dms_running"]), (None, False))


# --- Rspamd and Sieve handler (H2) -------------------------------------------------------------------------
GREYLIST_CONF = "etc/rspamd/local.d/greylist.conf"
HFILTER_CONF = "etc/rspamd/local.d/hfilter_group.conf"
SIEVE_CONF = "etc/dovecot/conf.d/90-sieve.conf"
IMAP_CONF = "etc/dovecot/conf.d/20-imap.conf"
LEARN_BLOCKS = (
    "mailbox Junk {\n  sieve_script learn_spam {\n  }\n}\nimapsieve_from Junk {\n  sieve_script learn_ham {\n  }\n}\n"
)


def _prepare_rspamd(env: Environment) -> None:
    """DMS is up, Rspamd on, every key of the group at its neutral value."""
    env.paths.setup_marker.write_text("")
    env.active("ENABLE_RSPAMD").write_text("1")
    env.supervisor.state = RUNNING
    env.supervisor.extra = RUNNING_PROGRAMS
    _rspamd_files(env, greylisting=False, learning=False, junk=False, authenticated=True)


@dataclass(frozen=True)
class RspamdState:
    greylisting: bool
    learning: bool
    junk: bool
    authenticated: bool
    hfilter_score: int | None = 6
    mark_read: bool = False


def _rspamd_files(env: Environment, **fields: Any) -> None:
    state = RspamdState(**fields)
    greylisting, learning, junk = state.greylisting, state.learning, state.junk
    authenticated, hfilter_score, mark_read = state.authenticated, state.hfilter_score, state.mark_read
    hfilter = env.fs / HFILTER_CONF
    hfilter.parent.mkdir(parents=True, exist_ok=True)
    hfilter.unlink(missing_ok=True)
    if hfilter_score is not None:
        hfilter.write_text(f"symbols {{\n  HFILTER_HOSTNAME_UNKNOWN {{\n    score = {hfilter_score}; # tag\n  }}\n}}\n")
    marked = env.fs / "usr/lib/dovecot/sieve-global/after/60-spam_mark_as_read.svbin"
    marked.parent.mkdir(parents=True, exist_ok=True)
    marked.unlink(missing_ok=True)
    if mark_read:
        marked.write_text("x")
    _fs_write(env, GREYLIST_CONF, f"enabled = {'true' if greylisting else 'false'};\n")
    _fs_write(env, IMAP_CONF, f"  imap_sieve = {'yes' if learning else 'no'}\n")
    _fs_write(
        env,
        SIEVE_CONF,
        (LEARN_BLOCKS if learning else "")
        + ("sieve_script spam_mark_as_read {\n    type = after\n}\n" if mark_read else "")
        + ("sieve_script spam_to_junk {\n    type = after\n}\n" if junk else ""),
    )
    for name in ("learn-spam.svbin", "learn-ham.svbin"):
        path = env.fs / "usr/lib/dovecot/sieve-pipe" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        if learning:
            path.write_text("x")
    junk_file = env.fs / "usr/lib/dovecot/sieve-global/after/70-spam_to_junk.svbin"
    junk_file.parent.mkdir(parents=True, exist_ok=True)
    junk_file.unlink(missing_ok=True)
    if junk:
        junk_file.write_text("x")
    env.configdump.clear()
    env.configdump |= {
        "greylist": f"greylist {{\n  enabled = {'true' if greylisting else 'false'};\n}}\n",
        "settings": "settings {\n  other {\n  }\n" + ("  authenticated {\n  }\n" if authenticated else "") + "}\n",
    }


def _rspamd_effects(env: Environment, **state: Any) -> Any:
    def effects() -> None:
        _rspamd_files(env, **state)

    return effects


def _read_rspamd(env: Environment) -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "rspamd"}})
    check(answer["ok"] is True, str(answer))
    return answer["result"]


def test_changing_two_rspamd_keys_runs_the_convergent_wrapper_once_and_each_key_is_observed(env: Environment) -> None:
    _prepare_rspamd(env)
    env.wrappers.effects["rspamd-apply"] = _rspamd_effects(
        env, greylisting=True, learning=True, junk=False, authenticated=True
    )
    env.stage("RSPAMD_GREYLISTING", "1")
    env.stage("RSPAMD_LEARN", "1")
    env.stage("MOVE_SPAM_TO_JUNK", "0")
    answer = env.apply("RSPAMD_GREYLISTING", "RSPAMD_LEARN", "MOVE_SPAM_TO_JUNK")
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["rspamd-apply"])
    check_equal(answer["result"]["steps"][0]["deviations"], [])
    check_equal(answer["result"]["steps"][0]["expected"]["programs"]["rspamd"], "RUNNING")
    state = _read_rspamd(env)
    check_equal(
        {key: state[key] for key in ("greylisting", "learning", "move_to_junk", "check_authenticated")},
        {"greylisting": True, "learning": True, "move_to_junk": False, "check_authenticated": False},
    )


def test_the_host_name_filter_score_and_mark_as_read_are_applied_by_the_one_wrapper_and_observed(
    env: Environment,
) -> None:
    _prepare_rspamd(env)
    env.wrappers.effects["rspamd-apply"] = _rspamd_effects(
        env, greylisting=False, learning=False, junk=False, authenticated=True, hfilter_score=10, mark_read=True
    )
    env.stage("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "10")
    env.stage("MARK_SPAM_AS_READ", "1")
    answer = env.apply("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "MARK_SPAM_AS_READ")
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["rspamd-apply"])
    check_equal(answer["result"]["steps"][0]["deviations"], [])
    state = _read_rspamd(env)
    check_equal((state["hfilter"], state["hfilter_score"], state["mark_as_read"]), (True, 10, True))
    # Switching the filter off removes the file: the key reads off and the score is not shown.
    env.wrappers.effects["rspamd-apply"] = _rspamd_effects(
        env, greylisting=False, learning=False, junk=False, authenticated=True, hfilter_score=None
    )
    env.stage("RSPAMD_HFILTER", "0")
    check(env.apply("RSPAMD_HFILTER")["ok"] is True)
    state = _read_rspamd(env)
    check_equal((state["hfilter"], state["hfilter_score"], state["mark_as_read"]), (False, None, False))


def test_the_host_name_filter_reading_is_unknown_without_a_running_rspamd_or_with_a_score_out_of_range(
    env: Environment,
) -> None:
    _prepare_rspamd(env)
    _rspamd_files(env, greylisting=False, learning=False, junk=False, authenticated=True, hfilter_score=21)
    state = _read_rspamd(env)
    check_equal((state["hfilter"], state["hfilter_score"]), (True, None))
    _rspamd_files(env, greylisting=False, learning=False, junk=False, authenticated=True, hfilter_score=6)
    env.supervisor.extra = RUNNING_PROGRAMS.replace(
        "rspamd                           RUNNING   pid 8", "rspamd  STOPPED   Not started"
    )
    state = _read_rspamd(env)
    check_equal((state["hfilter"], state["hfilter_score"], state["mark_as_read"]), (None, None, False))
    env.active("ENABLE_RSPAMD").write_text("0")
    state = _read_rspamd(env)
    check_equal((state["hfilter"], state["hfilter_score"]), (None, None))


def test_learning_is_not_compiled_while_the_ham_script_is_missing(env: Environment) -> None:
    _prepare_rspamd(env)
    _rspamd_files(env, greylisting=False, learning=True, junk=True, authenticated=False)
    check_equal(_read_rspamd(env)["learning"], True)
    (env.fs / "usr/lib/dovecot/sieve-pipe/learn-ham.svbin").unlink()
    check_equal(_read_rspamd(env)["learning"], None)


def test_the_monitor_sees_an_owner_or_mode_change_and_reports_a_file_it_cannot_check(tmp_path: Path) -> None:
    watched = tmp_path / "w"
    watched.mkdir()
    small, big = watched / "small", watched / "big"
    small.write_text("x")
    big.write_bytes(b"\0" * (executor_module.MONITORED_FILE_LIMIT + 1))
    monitor = executor_module.Monitor(root=tmp_path, trees=("/w",), files=(), links=())
    small.chmod(0o640)
    before = monitor.snapshot()
    small.chmod(0o600)
    changed = monitor.snapshot()
    check(changed["/w/small"] != before["/w/small"])
    check(":unchecked:" in before["/w/big"] and before["/w/big"] == changed["/w/big"])


def test_a_value_equal_to_the_dms_default_of_an_absent_file_runs_no_rspamd_wrapper(env: Environment) -> None:
    _prepare_rspamd(env)
    env.stage("MOVE_SPAM_TO_JUNK", "1")
    env.stage("RSPAMD_GREYLISTING", "0")
    env.stage("RSPAMD_HFILTER", "1")
    env.stage("RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "6")
    env.stage("MARK_SPAM_AS_READ", "0")
    names = (
        "MOVE_SPAM_TO_JUNK",
        "RSPAMD_GREYLISTING",
        "RSPAMD_HFILTER",
        "RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE",
        "MARK_SPAM_AS_READ",
    )
    check(env.apply(*names)["ok"] is True)
    check_equal(env.wrappers.calls, [])


def test_a_failing_rspamd_wrapper_is_its_own_counter_after_the_previous_values_are_back(env: Environment) -> None:
    _prepare_rspamd(env)
    env.active("RSPAMD_GREYLISTING").write_text("0")
    env.wrappers.exit_codes["rspamd-apply"] = 3
    env.stage("RSPAMD_GREYLISTING", "1")
    answer = env.apply("RSPAMD_GREYLISTING")
    check(answer["ok"] is False)
    check("rspamd-apply failed with exit code 3" in answer["error"], answer["error"])
    check_equal(env.wrappers.calls, ["rspamd-apply", "rspamd-apply"])
    check_equal(env.active("RSPAMD_GREYLISTING").read_text(), "0")


def test_an_rspamd_that_is_not_running_after_the_wrapper_fails_the_apply_and_the_observation(env: Environment) -> None:
    _prepare_rspamd(env)
    stopped = RUNNING_PROGRAMS.replace(
        "rspamd                           RUNNING   pid 8", "rspamd  STOPPED   Not started"
    )

    def effects() -> None:
        _rspamd_files(env, greylisting=True, learning=False, junk=False, authenticated=True)
        env.supervisor.extra = stopped

    env.wrappers.effects["rspamd-apply"] = effects
    env.stage("RSPAMD_GREYLISTING", "1")
    answer = env.apply("RSPAMD_GREYLISTING")
    check(answer["ok"] is False)
    check_equal(answer["data"]["steps"][0]["deviations"], ["program rspamd is STOPPED, expected RUNNING"])
    effects()
    check_equal(_read_rspamd(env)["greylisting"], None)


def test_the_rspamd_observation_is_not_applicable_without_rspamd_and_unknown_without_a_running_dms(
    env: Environment,
) -> None:
    _prepare_rspamd(env)
    _rspamd_files(env, greylisting=True, learning=False, junk=True, authenticated=True)
    check_equal(_read_rspamd(env)["greylisting"], True)
    check_equal(_read_rspamd(env)["move_to_junk"], True)
    env.active("ENABLE_RSPAMD").write_text("0")
    state = _read_rspamd(env)
    check_equal((state["greylisting"], state["learning"], state["rspamd_enabled"]), (None, None, False))
    check_equal(state["move_to_junk"], True)
    env.supervisor.state = STOPPED
    check_equal(_read_rspamd(env)["move_to_junk"], None)


def test_the_message_size_observation_reports_the_announced_value_with_its_time(env: Environment) -> None:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "message_size"}})

    check_equal(answer["result"]["value"], 1024)
    check_equal(answer["result"]["state"], "known")
    check(
        datetime.fromisoformat(answer["result"]["started_at"])
        <= datetime.fromisoformat(answer["result"]["observed_at"])
    )


# --- install-tls -------------------------------------------------------------------------------------------


def _pair() -> tuple[bytes, bytes]:
    return generate_self_signed("mail.example.org")


def _stage_pair(env: Environment, chain: bytes, key: bytes) -> None:
    (env.paths.tls_staging / "fullchain.pem").write_bytes(chain)
    (env.paths.tls_staging / "privkey.pem").write_bytes(key)


def _install(env: Environment) -> dict[str, Any]:
    return env.executor.handle(ME, {"operation": "install-tls", "params": {}})


def _tls_state(env: Environment, hostname: str = "mail.example.org") -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "tls", "hostname": hostname}})
    check(answer["ok"] is True)
    return answer["result"]


def test_read_state_tls_reports_the_pair_check_without_the_key(env: Environment) -> None:
    check_equal(_tls_state(env)["cert_present"], False)
    chain, key = _pair()
    _stage_pair(env, chain, key)
    _install(env)

    state = _tls_state(env)
    check((state["pair_valid"], state["hostname_match"], state["expired"]) == (True, True, False))
    check(state["not_after"] is not None and "PRIVATE" not in str(state))
    wrong = _tls_state(env, "other.example.org")
    check((wrong["pair_valid"], wrong["hostname_match"]) == (True, False))

    (env.paths.tls_dir / "privkey.pem").unlink()
    check((_tls_state(env)["cert_present"], _tls_state(env)["key_present"]) == (True, False))


def test_read_state_tls_reports_expiry_and_hostname_independently_of_error_text(env: Environment) -> None:
    now = datetime.now(UTC)
    chain, key = generate_self_signed("mail.example.org", now=now - timedelta(days=800))
    _stage_pair(env, chain, key)
    _install(env)

    expired = _tls_state(env)
    check((expired["pair_valid"], expired["hostname_match"], expired["expired"]) == (True, True, True))
    wrong = _tls_state(env, "other.example.org")
    check((wrong["pair_valid"], wrong["hostname_match"], wrong["expired"]) == (True, False, True))
    other_key = generate_self_signed("mail.example.org")[1]
    (env.paths.tls_dir / "privkey.pem").unlink()  # the 0400 key is replaced, not written in place
    (env.paths.tls_dir / "privkey.pem").write_bytes(other_key)
    mismatch = _tls_state(env)
    check((mismatch["pair_valid"], mismatch["hostname_match"]) == (False, True))


def test_read_state_tls_needs_a_hostname(env: Environment) -> None:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "tls"}})
    check(answer["ok"] is False)


def test_install_tls_installs_the_staged_pair_with_a_root_only_key(env: Environment) -> None:
    chain, key = _pair()
    _stage_pair(env, chain, key)

    answer = _install(env)

    check(answer["ok"] is True)
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), chain)
    check_equal((env.paths.tls_dir / "privkey.pem").stat().st_mode & 0o777, 0o400)
    check_equal((env.paths.tls_dir / "fullchain.pem").stat().st_mode & 0o777, 0o644)
    check_equal(sorted(entry.name for entry in env.paths.tls_dir.iterdir()), ["fullchain.pem", "privkey.pem"])


def test_install_tls_restores_the_previous_pair_when_certificate_replace_fails(env: Environment, monkeypatch) -> None:
    old_chain, old_key = _pair()
    new_chain, new_key = _pair()
    (env.paths.tls_dir / "fullchain.pem").write_bytes(old_chain)
    (env.paths.tls_dir / "privkey.pem").write_bytes(old_key)
    (env.paths.tls_dir / "fullchain.pem").chmod(0o640)
    (env.paths.tls_dir / "privkey.pem").chmod(0o600)
    old_metadata = {
        name: (path.stat().st_mode & 0o777, path.stat().st_uid, path.stat().st_gid)
        for name in ("fullchain.pem", "privkey.pem")
        for path in (env.paths.tls_dir / name,)
    }
    _stage_pair(env, new_chain, new_key)
    rename = env.executor.rename_entry
    failed = False

    def fail_certificate(directory: int, source: str, target: str) -> None:
        nonlocal failed
        if target == "fullchain.pem" and not failed:
            failed = True
            message = "injected certificate rename failure"
            raise OSError(message)
        rename(directory, source, target)

    monkeypatch.setattr(env.executor, "rename_entry", fail_certificate)
    answer = _install(env)

    check(answer["ok"] is False)
    check("previous pair restored" in answer["error"])
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), old_chain)
    check_equal((env.paths.tls_dir / "privkey.pem").read_bytes(), old_key)
    check_equal(
        {
            name: (
                (env.paths.tls_dir / name).stat().st_mode & 0o777,
                (env.paths.tls_dir / name).stat().st_uid,
                (env.paths.tls_dir / name).stat().st_gid,
            )
            for name in old_metadata
        },
        old_metadata,
    )
    check_equal(sorted(p.name for p in env.paths.tls_staging.iterdir()), ["fullchain.pem", "privkey.pem"])


def test_install_tls_first_write_failure_preserves_the_original_pair(env: Environment, monkeypatch) -> None:
    old_chain, old_key = _pair()
    new_chain, new_key = _pair()
    for name, data, mode in (("fullchain.pem", old_chain, 0o640), ("privkey.pem", old_key, 0o600)):
        path = env.paths.tls_dir / name
        path.write_bytes(data)
        path.chmod(mode)
    _stage_pair(env, new_chain, new_key)
    before = {
        name: ((env.paths.tls_dir / name).read_bytes(), (env.paths.tls_dir / name).stat().st_mode & 0o777)
        for name in ("fullchain.pem", "privkey.pem")
    }
    rename = env.executor.rename_entry

    def fail_key(directory: int, source: str, target: str) -> None:
        if target == "privkey.pem":
            message = "injected key rename failure"
            raise OSError(message)
        rename(directory, source, target)

    monkeypatch.setattr(env.executor, "rename_entry", fail_key)
    answer = _install(env)

    check(answer["ok"] is False)
    after = {
        name: ((env.paths.tls_dir / name).read_bytes(), (env.paths.tls_dir / name).stat().st_mode & 0o777)
        for name in before
    }
    check_equal(after, before)
    check_equal(sorted(p.name for p in env.paths.tls_staging.iterdir()), ["fullchain.pem", "privkey.pem"])


def test_install_tls_preserves_staging_and_can_retry_when_key_rollback_fails(env: Environment, monkeypatch) -> None:
    old_chain, old_key = _pair()
    new_chain, new_key = _pair()
    (env.paths.tls_dir / "fullchain.pem").write_bytes(old_chain)
    (env.paths.tls_dir / "privkey.pem").write_bytes(old_key)
    (env.paths.tls_dir / "privkey.pem").chmod(0o600)
    (env.paths.tls_dir / "fullchain.pem").chmod(0o644)
    _stage_pair(env, new_chain, new_key)
    rename = env.executor.rename_entry
    key_renames = 0

    def fail_certificate(directory: int, source: str, target: str) -> None:
        nonlocal key_renames
        if target == "privkey.pem":
            key_renames += 1
        if target == "fullchain.pem" or (target == "privkey.pem" and key_renames > 1):
            message = "injected certificate rename failure"
            raise OSError(message)
        rename(directory, source, target)

    monkeypatch.setattr(env.executor, "rename_entry", fail_certificate)
    answer = _install(env)

    check(answer["ok"] is False)
    check("TLS pair installation failed and rollback was incomplete" in answer["error"])
    check_equal((env.paths.tls_dir / "privkey.pem").read_bytes(), new_key)
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), old_chain)
    check_equal(sorted(path.name for path in env.paths.tls_staging.iterdir()), ["fullchain.pem", "privkey.pem"])
    monkeypatch.setattr(env.executor, "rename_entry", rename)
    answer = _install(env)
    check(answer["ok"] is True)
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), new_chain)
    check_equal((env.paths.tls_dir / "privkey.pem").read_bytes(), new_key)
    check_equal(list(env.paths.tls_staging.iterdir()), [])


def test_install_tls_removes_the_new_key_after_failed_first_pair_install(env: Environment, monkeypatch) -> None:
    chain, key = _pair()
    _stage_pair(env, chain, key)
    rename = env.executor.rename_entry

    def fail_certificate(directory: int, source: str, target: str) -> None:
        if target == "fullchain.pem":
            message = "injected first certificate rename failure"
            raise OSError(message)
        rename(directory, source, target)

    monkeypatch.setattr(env.executor, "rename_entry", fail_certificate)
    check(_install(env)["ok"] is False)
    check_equal(list(env.paths.tls_dir.iterdir()), [])
    check_equal(sorted(p.name for p in env.paths.tls_staging.iterdir()), ["fullchain.pem", "privkey.pem"])


def test_install_tls_refuses_an_existing_foreign_writable_key(env: Environment) -> None:
    old_chain, old_key = _pair()
    new_chain, new_key = _pair()
    (env.paths.tls_dir / "fullchain.pem").write_bytes(old_chain)
    path = env.paths.tls_dir / "privkey.pem"
    path.write_bytes(old_key)
    path.chmod(0o660)
    _stage_pair(env, new_chain, new_key)

    check(_install(env)["ok"] is False)
    check_equal(path.read_bytes(), old_key)
    check_equal(path.stat().st_mode & 0o777, 0o660)
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), old_chain)


def test_install_tls_refuses_a_key_of_another_certificate_and_installs_nothing(env: Environment) -> None:
    chain, _key = _pair()
    _stage_pair(env, chain, _pair()[1])

    answer = _install(env)

    check(answer["ok"] is False)
    check_equal(list(env.paths.tls_dir.iterdir()), [])


def test_install_tls_refuses_a_staged_symlink_and_a_group_writable_target(env: Environment, tmp_path: Path) -> None:
    chain, key = _pair()
    outside = tmp_path / "outside.pem"
    outside.write_bytes(chain)
    (env.paths.tls_staging / "fullchain.pem").symlink_to(outside)
    (env.paths.tls_staging / "privkey.pem").write_bytes(key)
    check(_install(env)["ok"] is False)

    (env.paths.tls_staging / "fullchain.pem").unlink()
    (env.paths.tls_staging / "fullchain.pem").write_bytes(chain)
    env.paths.tls_dir.chmod(0o775)
    check(_install(env)["ok"] is False)
    check_equal(list(env.paths.tls_dir.iterdir()), [])


def test_install_tls_deletes_the_staged_files_and_never_follows_a_staged_link(env: Environment, tmp_path: Path) -> None:
    chain, key = _pair()
    _stage_pair(env, chain, key)
    check(_install(env)["ok"] is True)
    check_equal(list(env.paths.tls_staging.iterdir()), [])

    outside = tmp_path / "outside.pem"
    outside.write_bytes(chain)
    (env.paths.tls_staging / "fullchain.pem").symlink_to(outside)
    (env.paths.tls_staging / "privkey.pem").write_bytes(key)
    check(_install(env)["ok"] is False)
    check_equal(sorted(path.name for path in env.paths.tls_staging.iterdir()), ["fullchain.pem", "privkey.pem"])
    check_equal(outside.read_bytes(), chain)


# --- Postfix and Dovecot handler (H3) ----------------------------------------------------------------------
POSTFIX_RUNNING = RUNNING_PROGRAMS + "postfix                          RUNNING   pid 10, uptime 0:01:00\n"
QUOTA_CONF = "etc/dovecot/conf.d/90-quota.conf"
PFX_NEUTRAL = {
    "smtpd_sender_login_maps": "",
    "mua_sender_restrictions": "permit_sasl_authenticated, reject",
    "tls_high_cipherlist": executor_module.TLS_CIPHER_LISTS["modern"],
    "postscreen_dnsbl_sites": "",
    "postscreen_dnsbl_action": "ignore",
    "postscreen_greet_action": "enforce",
    "postscreen_bare_newline_action": "enforce",
    "mailbox_size_limit": "0",
    "virtual_mailbox_limit": "0",
    "relayhost": "",
    "dms_smtpd_sender_restrictions": "check_sender_access hash:/etc/postfix/sender_access, reject_unauth_pipelining",
}


def _prepare_postfix(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = RUNNING
    env.supervisor.extra = POSTFIX_RUNNING
    env.postconf = dict(PFX_NEUTRAL)


def _postfix_effects(env: Environment, **changes: str) -> Any:
    def effects() -> None:
        env.postconf = {**PFX_NEUTRAL, **changes}

    return effects


def test_the_postfix_read_asks_postconf_for_exactly_the_parameters_it_evaluates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[list[str]] = []

    def fake_run(command: list[str], **_: Any) -> Any:
        asked.append(command)
        names = command[2:]
        return type("Done", (), {"returncode": 0, "stdout": "".join(f"{name}-value\n" for name in names)})()

    monkeypatch.setattr(executor_module.subprocess, "run", fake_run)
    values = executor_module.postconf_values()
    check_equal(asked[0][2:], list(executor_module.POSTFIX_PARAMETERS))
    check_equal(list(values or {}), list(executor_module.POSTFIX_PARAMETERS))


def _read_postfix(env: Environment) -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "postfix"}})
    check(answer["ok"] is True, str(answer))
    return answer["result"]


def test_changing_the_postfix_keys_runs_the_convergent_wrapper_once_and_each_key_is_observed(env: Environment) -> None:
    _prepare_postfix(env)
    env.wrappers.effects["postfix-apply"] = _postfix_effects(
        env,
        smtpd_sender_login_maps="texthash:/etc/postfix/virtual",
        mua_sender_restrictions="reject_authenticated_sender_login_mismatch, reject",
        tls_high_cipherlist=executor_module.TLS_CIPHER_LISTS["intermediate"],
        postscreen_dnsbl_sites="zen.spamhaus.org*3",
        postscreen_dnsbl_action="enforce",
        postscreen_greet_action="drop",
        postscreen_bare_newline_action="drop",
        mailbox_size_limit="5000000000",
        virtual_mailbox_limit="5000000000",
        relayhost="[relay.example.test]:587",
        dms_smtpd_sender_restrictions=f"{PFX_NEUTRAL['dms_smtpd_sender_restrictions']}, reject_unknown_client_hostname",
    )
    for name, text in (
        ("SPOOF_PROTECTION", "1"),
        ("TLS_LEVEL", "intermediate"),
        ("ENABLE_DNSBL", "1"),
        ("POSTSCREEN_ACTION", "drop"),
        ("POSTFIX_MAILBOX_SIZE_LIMIT", "5000000000"),
        ("DEFAULT_RELAY_HOST", "[relay.example.test]:587"),
        ("POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME", "1"),
    ):
        env.stage(name, text)
    answer = env.apply(
        "SPOOF_PROTECTION",
        "TLS_LEVEL",
        "ENABLE_DNSBL",
        "POSTSCREEN_ACTION",
        "POSTFIX_MAILBOX_SIZE_LIMIT",
        "DEFAULT_RELAY_HOST",
        "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME",
    )
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["postfix-apply"])
    check_equal(answer["result"]["steps"][0]["expected"]["programs"]["postfix"], "RUNNING")
    state = _read_postfix(env)
    check_equal(
        (state["spoof_protection"], state["tls_level"], state["dnsbl"], state["postscreen_action"]),
        (True, "intermediate", True, "drop"),
    )
    check_equal((state["mailbox_size_limit"], state["relay_default_host"]), (5_000_000_000, "[relay.example.test]:587"))
    check_equal(state["reject_unknown_hostname"], True)


def test_values_equal_to_the_dms_defaults_of_absent_files_run_no_postfix_wrapper(env: Environment) -> None:
    _prepare_postfix(env)
    env.stage("TLS_LEVEL", "modern")
    env.stage("POSTSCREEN_ACTION", "enforce")
    env.stage("POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME", "0")
    answer = env.apply("TLS_LEVEL", "POSTSCREEN_ACTION", "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME")
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, [])


def test_a_failing_postfix_wrapper_is_its_own_counter_after_the_previous_values_are_back(env: Environment) -> None:
    _prepare_postfix(env)
    env.active("TLS_LEVEL").write_text("modern")
    env.wrappers.exit_codes["postfix-apply"] = 4
    env.stage("TLS_LEVEL", "intermediate")
    answer = env.apply("TLS_LEVEL")
    check(answer["ok"] is False)
    check("postfix-apply failed with exit code 4" in answer["error"], answer["error"])
    check_equal(env.wrappers.calls, ["postfix-apply", "postfix-apply"])
    check_equal(env.active("TLS_LEVEL").read_text(), "modern")


def test_a_postfix_that_is_not_running_after_the_wrapper_fails_the_apply_although_it_exits_zero(
    env: Environment,
) -> None:
    _prepare_postfix(env)

    def effects() -> None:
        env.supervisor.extra = POSTFIX_RUNNING.replace(
            "postfix                          RUNNING   pid 10", "postfix  FATAL  "
        )

    env.wrappers.effects["postfix-apply"] = effects
    env.stage("DEFAULT_RELAY_HOST", "relay.example.test")
    answer = env.apply("DEFAULT_RELAY_HOST")
    check(answer["ok"] is False)
    check_equal(answer["data"]["steps"][0]["deviations"], ["program postfix is FATAL, expected RUNNING"])


def test_a_change_outside_the_postfix_allow_list_fails_the_apply(env: Environment) -> None:
    _prepare_postfix(env)
    env.wrappers.effects["postfix-apply"] = lambda: _fs_write(env, "etc/postfix/master.cf", "changed\n")
    env.stage("DEFAULT_RELAY_HOST", "relay.example.test")
    answer = env.apply("DEFAULT_RELAY_HOST")
    check(answer["ok"] is False)
    check("unexpected change of /etc/postfix/master.cf" in answer["data"]["steps"][0]["deviations"])


@pytest.mark.parametrize(
    ("changes", "field", "expected"),
    [
        ({"mua_sender_restrictions": "reject_authenticated_sender_login_mismatch"}, "spoof_protection", None),
        ({"tls_high_cipherlist": "DEFAULT"}, "tls_level", None),
        ({"postscreen_bare_newline_action": "drop"}, "postscreen_action", None),
        ({"virtual_mailbox_limit": "1"}, "mailbox_size_limit", None),
        ({"relayhost": ""}, "relay_default_host", ""),
        ({"dms_smtpd_sender_restrictions": "permit, reject_unknown_client_hostname"}, "reject_unknown_hostname", True),
        (
            {"dms_smtpd_sender_restrictions": "permit,reject_unknown_client_hostname , reject"},
            "reject_unknown_hostname",
            True,
        ),
        (
            {"dms_smtpd_sender_restrictions": "permit, reject_unknown_client_hostname_x"},
            "reject_unknown_hostname",
            False,
        ),
        ({"dms_smtpd_sender_restrictions": ""}, "reject_unknown_hostname", False),
        ({"postscreen_dnsbl_sites": "zen.spamhaus.org*3", "postscreen_dnsbl_action": "enforce"}, "dnsbl", True),
        ({"postscreen_dnsbl_sites": "zen.spamhaus.org*3", "postscreen_dnsbl_action": "ignore"}, "dnsbl", False),
    ],
)
def test_the_postfix_observation_gives_a_value_only_when_its_checks_agree(
    env: Environment, changes: dict[str, str], field: str, expected: object
) -> None:
    _prepare_postfix(env)
    env.postconf = {**PFX_NEUTRAL, **changes}
    check_equal(_read_postfix(env)[field], expected)


@pytest.mark.parametrize(
    ("variable", "text", "changes", "message"),
    [
        ("TLS_LEVEL", "intermediate", {}, "TLS_LEVEL is intermediate"),
        (
            "SPOOF_PROTECTION",
            "1",
            {"smtpd_sender_login_maps": "texthash:/etc/postfix/virtual"},
            "SPOOF_PROTECTION is 1",
        ),
        ("POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME", "1", {}, "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME is 1"),
    ],
)
def test_a_postfix_wrapper_that_exits_zero_but_leaves_a_postfix_key_unapplied_fails_the_apply(
    env: Environment, variable: str, text: str, changes: dict[str, str], message: str
) -> None:
    _prepare_postfix(env)
    previous = {"TLS_LEVEL": "modern", "SPOOF_PROTECTION": "0", "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME": "0"}
    env.active(variable).write_text(previous[variable])
    env.wrappers.effects["postfix-apply"] = _postfix_effects(env, **changes)
    env.stage(variable, text)
    answer = env.apply(variable)
    check(answer["ok"] is False)
    check(any(message in item for item in answer["data"]["steps"][0]["deviations"]), str(answer["data"]))
    check_equal(env.active(variable).read_text(), previous[variable])


def test_the_postfix_observation_is_unknown_without_a_running_postfix_or_dms(env: Environment) -> None:
    _prepare_postfix(env)
    env.supervisor.extra = RUNNING_PROGRAMS
    check_equal(_read_postfix(env)["relay_default_host"], None)
    _prepare_postfix(env)
    env.supervisor.state = STOPPED
    check_equal(_read_postfix(env)["tls_level"], None)
    _prepare_postfix(env)
    env.postconf = None
    check_equal(_read_postfix(env)["tls_level"], None)


def test_a_mailbox_limit_must_match_the_dovecot_quota_only_while_quotas_are_enabled(env: Environment) -> None:
    _prepare_postfix(env)
    env.postconf = {**PFX_NEUTRAL, "mailbox_size_limit": "5000000000", "virtual_mailbox_limit": "5000000000"}
    state = _read_postfix(env)
    check_equal((state["mailbox_size_limit"], state["quota_applicable"]), (5_000_000_000, False))
    _fs_write(env, QUOTA_CONF, "  quota_storage_size = 5000M\n")
    state = _read_postfix(env)
    check_equal((state["mailbox_size_limit"], state["quota_applicable"]), (5_000_000_000, True))
    _fs_write(env, QUOTA_CONF, "  quota_storage_size = 1M\n")
    check_equal(_read_postfix(env)["mailbox_size_limit"], None)


# --- SRS handler (H4) and the empty relay host -------------------------------------------------------------
SRS_ON = {
    "sender_canonical_maps": "tcp:localhost:10001",
    "sender_canonical_classes": "envelope_sender",
    "recipient_canonical_maps": "tcp:localhost:10002",
    "recipient_canonical_classes": "envelope_recipient,header_recipient",
}


def _prepare_srs(env: Environment, program: str) -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = RUNNING
    env.supervisor.extra = RUNNING_PROGRAMS + f"postsrsd                         {program}   pid 11, uptime 0:00:01\n"


def test_switching_srs_on_runs_the_convergent_wrapper_and_expects_postsrsd_to_run(env: Environment) -> None:
    _prepare_srs(env, "RUNNING")
    env.stage("ENABLE_SRS", "1")
    answer = env.apply("ENABLE_SRS")
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["srs-apply"])
    check_equal(answer["result"]["steps"][0]["expected"]["programs"]["postsrsd"], "RUNNING")


def test_switching_srs_off_expects_postsrsd_to_be_stopped_and_a_stopped_postsrsd_passes(env: Environment) -> None:
    _prepare_srs(env, "STOPPED")
    env.active("ENABLE_SRS").write_text("1")
    env.stage("ENABLE_SRS", "0")
    answer = env.apply("ENABLE_SRS")
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["srs-apply"])
    check_equal(answer["result"]["steps"][0]["expected"]["programs"]["postsrsd"], "STOPPED")


def test_a_running_postsrsd_after_switching_srs_off_fails_the_apply(env: Environment) -> None:
    _prepare_srs(env, "RUNNING")
    env.active("ENABLE_SRS").write_text("1")
    env.stage("ENABLE_SRS", "0")
    answer = env.apply("ENABLE_SRS")
    check(answer["ok"] is False)
    check_equal(answer["data"]["steps"][0]["deviations"], ["program postsrsd is RUNNING, expected STOPPED"])


def test_a_missing_state_directory_refuses_srs_on_with_the_reason_of_the_wrapper(env: Environment) -> None:
    _prepare_srs(env, "RUNNING")
    env.wrappers.exit_codes["srs-apply"] = 3
    env.wrappers.outputs["srs-apply"] = "srs-apply wrapper: SRS needs the state directory /var/mail-state"
    env.stage("ENABLE_SRS", "1")
    answer = env.apply("ENABLE_SRS")
    check(answer["ok"] is False)
    check("srs-apply failed with exit code 3" in answer["error"], answer["error"])
    check("SRS needs the state directory /var/mail-state" in answer["error"], answer["error"])
    check_equal(env.wrappers.calls, ["srs-apply", "srs-apply"])
    check(not env.active("ENABLE_SRS").exists() or env.active("ENABLE_SRS").read_text() == "0")


def test_the_srs_exclusion_list_and_the_classes_run_the_wrapper_and_the_list_can_be_emptied(env: Environment) -> None:
    _prepare_srs(env, "RUNNING")
    env.active("ENABLE_SRS").write_text("1")
    env.stage("SRS_EXCLUDE_DOMAINS", "example.org,example.net")
    env.stage("SRS_SENDER_CLASSES", "envelope_sender,header_sender")
    check(env.apply("SRS_EXCLUDE_DOMAINS", "SRS_SENDER_CLASSES")["ok"] is True)
    env.stage("SRS_EXCLUDE_DOMAINS", "")
    answer = env.apply("SRS_EXCLUDE_DOMAINS")
    check(answer["ok"] is True, str(answer))
    check_equal(env.active("SRS_EXCLUDE_DOMAINS").read_text(), "")
    check_equal(env.wrappers.calls, ["srs-apply", "srs-apply"])


def _read_srs(env: Environment) -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "srs"}})
    check(answer["ok"] is True, str(answer))
    return answer["result"]


def test_the_srs_observation_needs_parameters_program_and_ports_to_agree(env: Environment) -> None:
    _prepare_srs(env, "RUNNING")
    _fs_write(env, "etc/default/postsrsd", "SRS_DOMAIN=example.org\nSRS_EXCLUDE_DOMAINS=a.example,b.example\n")
    env.srs_postconf = dict(SRS_ON)
    env.srs_ports_open = True
    state = _read_srs(env)
    check_equal(
        (state["enabled"], state["exclude_domains"], state["sender_classes"]),
        (True, ["a.example", "b.example"], "envelope_sender"),
    )
    env.srs_ports_open = False
    check_equal(_read_srs(env)["enabled"], None)
    _prepare_srs(env, "STOPPED")
    env.srs_postconf = dict.fromkeys(SRS_ON, "")
    off = _read_srs(env)
    check_equal((off["enabled"], off["exclude_domains"], off["sender_classes"]), (False, None, None))


@pytest.mark.parametrize(
    ("name", "value"),
    [("sender_canonical_classes", "recipient_address"), ("recipient_canonical_classes", "envelope_recipient")],
)
def test_the_srs_observation_is_not_enabled_while_a_canonical_class_is_wrong(
    env: Environment, name: str, value: str
) -> None:
    _prepare_srs(env, "RUNNING")
    _fs_write(env, "etc/default/postsrsd", "SRS_DOMAIN=example.org\n")
    env.srs_ports_open = True
    env.srs_postconf = {**SRS_ON, name: value}
    check_equal(_read_srs(env)["enabled"], None)


def test_a_commented_exclusion_line_reads_as_the_empty_list(env: Environment) -> None:
    _prepare_srs(env, "RUNNING")
    _fs_write(env, "etc/default/postsrsd", "SRS_DOMAIN=example.org\n#SRS_EXCLUDE_DOMAINS=\n")
    env.srs_postconf = dict(SRS_ON)
    env.srs_ports_open = True
    check_equal(_read_srs(env)["exclude_domains"], [])


def test_the_srs_read_asks_postconf_for_exactly_the_four_srs_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []

    def fake_run(command: list[str], **_: Any) -> Any:
        asked.append(command)
        return type("Done", (), {"returncode": 0, "stdout": "".join(f"{name}-value\n" for name in command[2:])})()

    monkeypatch.setattr(executor_module.subprocess, "run", fake_run)
    values = executor_module.srs_values()
    check_equal(asked[0][2:], list(executor_module.SRS_PARAMETERS))
    check_equal(list(values or {}), list(executor_module.SRS_PARAMETERS))


def test_an_empty_relay_host_is_the_reset_to_no_relay_and_no_other_variable_takes_an_empty_value(
    env: Environment,
) -> None:
    _prepare_postfix(env)
    env.active("DEFAULT_RELAY_HOST").write_text("relay.example.test")
    env.stage("DEFAULT_RELAY_HOST", "")
    answer = env.apply("DEFAULT_RELAY_HOST")
    check(answer["ok"] is True, str(answer))
    check_equal(env.active("DEFAULT_RELAY_HOST").read_text(), "")
    check_equal(env.wrappers.calls, ["postfix-apply"])
    for name in ("TLS_LEVEL", "SRS_SENDER_CLASSES", "POSTFIX_MESSAGE_SIZE_LIMIT"):
        env.stage(name, "")
        refused = env.apply(name)
        check(refused["ok"] is False, f"{name}: {refused}")
        check("not a valid start value" in refused["error"], refused["error"])


# --- Reports and log rotation handler (H5) -----------------------------------------------------------------
REPORT_KEYS = (
    "PFLOGSUMM_TRIGGER",
    "PFLOGSUMM_RECIPIENT",
    "PFLOGSUMM_SENDER",
    "LOGWATCH_RECIPIENT",
    "LOGWATCH_SENDER",
    "REPORT_RECIPIENT",
    "REPORT_SENDER",
)
MAILLOG = (
    "/var/log/mail/mail.log {\n  rotate 7\n  daily\n  postrotate\n"
    "    /usr/local/bin/postfix-summary mail.example.test a@example.org,b@example.org s@example.org\n"
    "  endscript\n}\n"
)


def _prepare_reports(env: Environment, cron: str = "RUNNING") -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = RUNNING
    env.supervisor.extra = RUNNING_PROGRAMS + f"cron                             {cron}   pid 12, uptime 0:00:01\n"


def _read_reports(env: Environment) -> dict[str, Any]:
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "reports"}})
    check(answer["ok"] is True, str(answer))
    return answer["result"]


def test_a_report_key_runs_the_convergent_wrapper_once_for_all_changed_keys_and_expects_cron_to_run(
    env: Environment,
) -> None:
    _prepare_reports(env)
    env.stage("LOGROTATE_COUNT", "7")
    env.stage("REPORT_SENDER", "reports@example.org")
    answer = env.apply("LOGROTATE_COUNT", "REPORT_SENDER")
    check(answer["ok"] is True, str(answer))
    check_equal(env.wrappers.calls, ["reports-apply"])
    step = answer["result"]["steps"][0]
    check_equal(step["expected"]["programs"]["cron"], "RUNNING")
    check_equal(step["deviations"], [])
    env.stage("LOGROTATE_COUNT", "4")
    env.active("LOGROTATE_COUNT").unlink()
    check(env.apply("LOGROTATE_COUNT")["ok"] is True)
    check_equal(env.wrappers.calls, ["reports-apply"])


def test_a_failing_reports_wrapper_restores_the_values_and_runs_itself_as_the_counter(env: Environment) -> None:
    _prepare_reports(env)
    env.active("LOGROTATE_INTERVAL").write_text("weekly")
    env.wrappers.exit_codes["reports-apply"] = 4
    env.stage("LOGROTATE_INTERVAL", "daily")
    answer = env.apply("LOGROTATE_INTERVAL")
    check(answer["ok"] is False, str(answer))
    check("reports-apply failed with exit code 4" in answer["error"], answer["error"])
    check_equal(env.wrappers.calls, ["reports-apply", "reports-apply"])
    check_equal(env.active("LOGROTATE_INTERVAL").read_text(), "weekly")


def test_the_reports_wrapper_may_not_touch_other_files_or_stop_cron(env: Environment) -> None:
    _prepare_reports(env, "STOPPED")
    env.wrappers.effects["reports-apply"] = lambda: _fs_write(env, "etc/postfix/main.cf", "changed\n")
    env.stage("LOGWATCH_INTERVAL", "daily")
    answer = env.apply("LOGWATCH_INTERVAL")
    check(answer["ok"] is False, str(answer))
    check_equal(
        answer["data"]["steps"][0]["deviations"],
        ["unexpected change of /etc/postfix/main.cf", "program cron is STOPPED, expected RUNNING"],
    )


def test_the_reports_wrapper_may_change_its_own_files(env: Environment) -> None:
    _prepare_reports(env)
    for directory in ("etc/logrotate.d", "etc/cron.weekly", "etc/logwatch/conf"):
        (env.fs / directory).mkdir(parents=True)

    def write_reports() -> None:
        _fs_write(env, "etc/logrotate.d/maillog", MAILLOG)
        _fs_write(env, "etc/cron.weekly/logwatch", "#!/bin/bash\n")
        _fs_write(env, "etc/logwatch/conf/logwatch.conf", "MailFrom = s@example.org\n")

    env.wrappers.effects["reports-apply"] = write_reports
    env.stage("LOGWATCH_INTERVAL", "weekly")
    answer = env.apply("LOGWATCH_INTERVAL")
    check(answer["ok"] is True, str(answer))
    check_equal(answer["result"]["steps"][0]["deviations"], [])


def test_the_reports_observation_reads_the_files_and_derives_the_report_addresses(env: Environment) -> None:
    _prepare_reports(env)
    _fs_write(env, "etc/logrotate.d/maillog", MAILLOG)
    _fs_write(env, "etc/logrotate.d/rspamd", "/var/log/rspamd/rspamd.log {\n  rotate 7\n  daily\n}\n")
    _fs_write(
        env,
        "etc/cron.weekly/logwatch",
        "#!/bin/bash\n/usr/sbin/logwatch --range 'x' --hostname h --mailto w@example.org,v@example.org\n",
    )
    _fs_write(
        env, "etc/logwatch/conf/logwatch.conf", 'MailFrom = s@example.org\nMailer = "sendmail -t -f s@example.org"\n'
    )
    state = _read_reports(env)
    check_equal(
        {key: state[key] for key in executor_module.REPORTS_FIELDS},
        {
            "logrotate_interval": "daily",
            "logrotate_count": 7,
            "pflogsumm_trigger": "logrotate",
            "pflogsumm_recipient": ["a@example.org", "b@example.org"],
            "pflogsumm_sender": "s@example.org",
            "logwatch_interval": "weekly",
            "logwatch_recipient": ["w@example.org", "v@example.org"],
            "logwatch_sender": "s@example.org",
            "report_recipient": None,
            "report_sender": "s@example.org",
        },
    )
    env.active("PFLOGSUMM_RECIPIENT").write_text("a@example.org,b@example.org")
    env.active("LOGWATCH_RECIPIENT").write_text("w@example.org,v@example.org")
    check_equal(_read_reports(env)["report_recipient"], None)
    check_equal(_read_reports(env)["report_sender"], "s@example.org")


def test_the_reports_observation_is_null_when_files_disagree_or_cron_does_not_run(env: Environment) -> None:
    _prepare_reports(env)
    _fs_write(env, "etc/logrotate.d/maillog", MAILLOG)
    _fs_write(env, "etc/logrotate.d/rspamd", "/x {\n  rotate 3\n  daily\n}\n")
    _fs_write(env, "etc/cron.daily/postfix-summary", "#!/bin/bash\n")
    state = _read_reports(env)
    check_equal(
        (state["logrotate_count"], state["logrotate_interval"], state["pflogsumm_trigger"]), (None, "daily", None)
    )
    _prepare_reports(env, "STOPPED")
    stopped = _read_reports(env)
    check(all(stopped[key] is None for key in executor_module.REPORTS_FIELDS), str(stopped))


def test_the_reports_observation_proves_the_pflogsumm_command_line_and_the_required_rotation_files(
    env: Environment,
) -> None:
    _prepare_reports(env)
    _fs_write(env, "etc/logrotate.d/maillog", MAILLOG.replace("  postrotate\n", "").replace("  endscript\n", ""))
    _fs_write(env, "etc/cron.daily/postfix-summary", "#!/bin/bash\nexit 1\n")
    state = _read_reports(env)
    check_equal(
        (state["pflogsumm_trigger"], state["pflogsumm_recipient"], state["pflogsumm_sender"]), (None, None, None)
    )
    _fs_write(env, "etc/logrotate.d/maillog", MAILLOG)
    _fs_write(env, "etc/cron.daily/postfix-summary", "")
    (env.fs / "etc/cron.daily/postfix-summary").unlink()
    check_equal(_read_reports(env)["logrotate_count"], 7)
    env.active("ENABLE_RSPAMD").write_text("1")
    check_equal(_read_reports(env)["logrotate_count"], None)
    _fs_write(env, "etc/logrotate.d/rspamd", "/x {\n  rotate 7\n  daily\n}\n")
    check_equal(_read_reports(env)["logrotate_count"], 7)
    env.active("ENABLE_FAIL2BAN").write_text("1")
    check_equal(_read_reports(env)["logrotate_count"], None)


def test_the_report_sender_is_not_derived_from_logwatch_while_logwatch_is_off(env: Environment) -> None:
    _prepare_reports(env)
    _fs_write(env, "etc/logrotate.d/maillog", MAILLOG.replace("  postrotate\n", "").replace("  endscript\n", ""))
    _fs_write(
        env, "etc/logwatch/conf/logwatch.conf", 'MailFrom = s@example.org\nMailer = "sendmail -t -f s@example.org"\n'
    )
    state = _read_reports(env)
    check_equal((state["logwatch_interval"], state["logwatch_sender"]), ("none", "s@example.org"))
    check_equal(state["report_sender"], None)


def test_an_oversized_watched_file_is_unverified_and_not_a_proven_deviation(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_reports(env)
    monkeypatch.setattr(executor_module, "MONITORED_FILE_LIMIT", 10)
    (env.fs / "etc/logwatch/conf").mkdir(parents=True)
    env.wrappers.effects["reports-apply"] = lambda: _fs_write(env, "etc/logwatch/conf/logwatch.conf", "x" * 50)
    env.stage("LOGWATCH_INTERVAL", "daily")
    answer = env.apply("LOGWATCH_INTERVAL")
    check(answer["ok"] is False, str(answer))
    step = answer["data"]["steps"][0]
    check_equal(step["deviations"], [])
    check(any("cannot verify /etc/logwatch/conf/logwatch.conf" in entry for entry in step["unverified"]), str(step))
    check_equal(answer["data"]["restore"]["status"], "partially_restored")


def test_an_empty_value_resets_only_the_optional_report_variables(env: Environment) -> None:
    _prepare_reports(env)
    for name in REPORT_KEYS:
        env.active(name).write_text("daily_cron" if name == "PFLOGSUMM_TRIGGER" else "x@example.org")
        env.stage(name, "")
        answer = env.apply(name)
        check(answer["ok"] is True, f"{name}: {answer}")
        check_equal(env.active(name).read_text(), "")
    for name in ("LOGROTATE_INTERVAL", "LOGROTATE_COUNT", "LOGWATCH_INTERVAL"):
        env.stage(name, "")
        refused = env.apply(name)
        check(refused["ok"] is False, f"{name}: {refused}")
        check("not a valid start value" in refused["error"], refused["error"])


@pytest.mark.parametrize(("mode", "accepted"), [(0o1775, True), (0o775, False), (0o1777, False)])
def test_spam_lists_accept_only_a_managed_mount_the_manager_cannot_rearrange(
    env: Environment, mode: int, accepted: bool
) -> None:
    env.paths.managed_dir.chmod(mode)

    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "spam_lists"}})

    check_equal(answer["ok"], accepted)


# --- install-managed ---------------------------------------------------------------------------------------

ACCOUNT_LINE = "user@example.org|{SHA512-CRYPT}$6$salt$hash\n"
VALID_MANAGED = {
    "postfix-accounts.cf": ACCOUNT_LINE,
    "postfix-virtual.cf": "# aliases\nalias@example.org user@example.org\n",
    "postfix-regexp.cf": "/^info@example\\.org$/ user@example.org\n",
    "dovecot-quotas.cf": "user@example.org:10M\n",
}
MALFORMED_MANAGED = {
    "postfix-accounts.cf": "not-an-address|hash\n",
    "postfix-virtual.cf": "alias@example.org\n",
    "postfix-regexp.cf": "/unterminated user@example.org\n",
    "dovecot-quotas.cf": "user@example.org:ten\n",
}


def _install_managed(env: Environment, name: str) -> dict[str, Any]:
    return env.executor.handle(ME, {"operation": "install-managed", "params": {"name": name}})


def _stage_managed(env: Environment, name: str, content: bytes | str) -> Path:
    path = env.paths.managed_staging / name
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


@pytest.mark.parametrize("name", sorted(VALID_MANAGED))
def test_install_managed_installs_the_staged_file_and_answers_an_observation(env: Environment, name: str) -> None:
    target = env.paths.managed_dir / name
    target.write_text("old@example.org:0\n" if name == "dovecot-quotas.cf" else "")
    target.chmod(0o640)
    staged = _stage_managed(env, name, VALID_MANAGED[name])

    answer = _install_managed(env, name)

    check(answer["ok"] is True)
    data = VALID_MANAGED[name].encode()
    check_equal(target.read_bytes(), data)
    check_equal(answer["result"]["sha256"], hashlib.sha256(data).hexdigest())
    check_equal((answer["result"]["size"], answer["result"]["mode"]), (len(data), "0640"))
    check("content" not in answer["result"])
    check(not staged.exists())
    check_equal(sorted(entry.name for entry in env.paths.managed_dir.iterdir() if entry.name != "start"), [name])


@pytest.mark.parametrize("name", ["postfix-accounts.cf", "postfix-virtual.cf", "postfix-regexp.cf"])
def test_install_managed_leaves_a_postfix_file_root_owned_and_group_readable(env: Environment, name: str) -> None:
    target = env.paths.managed_dir / name
    target.write_text("")
    target.chmod(0o666)
    _stage_managed(env, name, VALID_MANAGED[name])

    check(_install_managed(env, name)["ok"] is True)

    info = target.stat()
    check_equal((info.st_mode & 0o777, info.st_uid, info.st_gid), (0o640, ME, env.paths.managed_group))


def test_install_managed_creates_a_missing_postfix_file_but_not_the_quota_file(env: Environment) -> None:
    _stage_managed(env, "postfix-virtual.cf", VALID_MANAGED["postfix-virtual.cf"])
    check(_install_managed(env, "postfix-virtual.cf")["ok"] is True)

    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])
    answer = _install_managed(env, "dovecot-quotas.cf")

    check(answer["ok"] is False)
    check("missing" in answer["error"])


def test_install_managed_refuses_an_unknown_or_missing_name_and_touches_nothing(env: Environment) -> None:
    _stage_managed(env, "main.cf", "x\n")
    for params in ({"name": "main.cf"}, {"name": "../postfix-virtual.cf"}, {}, {"name": "postfix-virtual.cf", "x": 1}):
        check(env.executor.handle(ME, {"operation": "install-managed", "params": params})["ok"] is False)
    check_equal(sorted(entry.name for entry in env.paths.managed_dir.iterdir()), ["start"])


def test_install_managed_refuses_a_staged_symlink_a_directory_and_an_oversized_file(
    env: Environment, tmp_path: Path
) -> None:
    name = "postfix-virtual.cf"
    secret = tmp_path / "secret"
    secret.write_text(VALID_MANAGED[name])
    (env.paths.managed_staging / name).symlink_to(secret)
    check(_install_managed(env, name)["ok"] is False)
    (env.paths.managed_staging / name).unlink()

    (env.paths.managed_staging / name).mkdir()
    check(_install_managed(env, name)["ok"] is False)
    (env.paths.managed_staging / name).rmdir()

    _stage_managed(env, name, b"# " + b"a" * executor_module.MAX_MANAGED_BYTES + b"\n")
    answer = _install_managed(env, name)

    check(answer["ok"] is False)
    check("larger than" in answer["error"])
    check(not (env.paths.managed_dir / name).exists())


def test_install_managed_refuses_a_hard_linked_staged_file(env: Environment, tmp_path: Path) -> None:
    name = "postfix-virtual.cf"
    other = tmp_path / "other"
    other.write_text(VALID_MANAGED[name])
    os.link(other, env.paths.managed_staging / name)

    check(_install_managed(env, name)["ok"] is False)
    check(not (env.paths.managed_dir / name).exists())


@pytest.mark.parametrize("name", sorted(VALID_MANAGED))
def test_install_managed_names_the_line_of_a_control_character(env: Environment, name: str) -> None:
    _stage_managed(env, name, VALID_MANAGED[name] + "# fine\n" + VALID_MANAGED[name].replace("\n", "\x1b\n"))

    answer = _install_managed(env, name)

    check(answer["ok"] is False)
    check(f"{name}:" in answer["error"] and "control character" in answer["error"])
    check(not (env.paths.managed_dir / name).exists() or (env.paths.managed_dir / name).read_text() == "")


def test_install_managed_refuses_text_that_is_not_utf8_with_its_line(env: Environment) -> None:
    _stage_managed(env, "postfix-virtual.cf", b"# ok\n\xff\xfe\n")

    answer = _install_managed(env, "postfix-virtual.cf")

    check(answer["ok"] is False)
    check("postfix-virtual.cf:2: not valid UTF-8" in answer["error"])


@pytest.mark.parametrize("name", sorted(MALFORMED_MANAGED))
def test_install_managed_refuses_a_malformed_line_with_its_number(env: Environment, name: str) -> None:
    target = env.paths.managed_dir / name
    target.write_text("")
    _stage_managed(env, name, "# header\n" + MALFORMED_MANAGED[name])

    answer = _install_managed(env, name)

    check(answer["ok"] is False)
    check(f"{name}:2:" in answer["error"])
    check_equal(target.read_text(), "")


def test_install_managed_rewrites_the_quota_file_in_place_and_leaves_no_record(env: Environment) -> None:
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("old@example.org:0\n")
    target.chmod(0o664)
    inode = target.stat().st_ino
    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])

    check(_install_managed(env, "dovecot-quotas.cf")["ok"] is True)

    check_equal(target.stat().st_ino, inode)
    check_equal(stat.S_IMODE(target.stat().st_mode), 0o640)
    check_equal(target.read_text(), VALID_MANAGED["dovecot-quotas.cf"])
    check(not (env.paths.managed_dir / ".dovecot-quotas.cf.pending").exists())


def test_install_managed_stores_a_pending_record_before_the_in_place_write(env: Environment, monkeypatch) -> None:
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("old@example.org:0\n")
    seen: list[Any] = []
    write = executor_module.inplace.write_all

    def spy(descriptor: int, data: bytes) -> None:
        seen.append(executor_module.inplace.load_pending(env.paths.managed_dir, "dovecot-quotas.cf"))
        write(descriptor, data)

    monkeypatch.setattr(executor_module.inplace, "write_all", spy)
    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])

    check(_install_managed(env, "dovecot-quotas.cf")["ok"] is True)

    check_equal(seen[0].content, VALID_MANAGED["dovecot-quotas.cf"])
    check_equal(seen[0].before, hashlib.sha256(b"old@example.org:0\n").hexdigest())


def test_install_managed_restores_the_quota_file_when_the_write_fails(env: Environment, monkeypatch) -> None:
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("old@example.org:0\n")
    write = executor_module.inplace.write_all
    calls = 0

    def failing(descriptor: int, data: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            os.pwrite(descriptor, b"torn", 0)
            raise OSError(5, "injected write failure")
        write(descriptor, data)

    monkeypatch.setattr(executor_module.inplace, "write_all", failing)
    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])

    answer = _install_managed(env, "dovecot-quotas.cf")

    check(answer["ok"] is False)
    check("previous content is restored" in answer["error"])
    check_equal(target.read_text(), "old@example.org:0\n")
    check(not (env.paths.managed_dir / ".dovecot-quotas.cf.pending").exists())


def test_install_managed_keeps_the_record_when_the_quota_restore_fails_too(env: Environment, monkeypatch) -> None:
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("old@example.org:0\n")

    def failing(_descriptor: int, _data: bytes) -> None:
        raise OSError(5, "injected write failure")

    monkeypatch.setattr(executor_module.inplace, "write_all", failing)
    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])

    answer = _install_managed(env, "dovecot-quotas.cf")

    check(answer["ok"] is False)
    check("could not be restored" in answer["error"])
    check((env.paths.managed_dir / ".dovecot-quotas.cf.pending").is_file())
    check(sorted(p.name for p in env.paths.managed_staging.iterdir()) == ["dovecot-quotas.cf"])


def test_install_managed_keeps_the_previous_postfix_file_when_the_rename_fails(env: Environment, monkeypatch) -> None:
    name = "postfix-virtual.cf"
    target = env.paths.managed_dir / name
    target.write_text("old@example.org user@example.org\n")

    def failing(_directory: int, _source: str, _target: str) -> None:
        raise OSError(5, "injected rename failure")

    monkeypatch.setattr(env.executor, "rename_entry", failing)
    _stage_managed(env, name, VALID_MANAGED[name])

    answer = _install_managed(env, name)

    check(answer["ok"] is False)
    check("previous content is kept" in answer["error"])
    check_equal(target.read_text(), "old@example.org user@example.org\n")
    check_equal(sorted(entry.name for entry in env.paths.managed_dir.iterdir()), [name, "start"])


def _torn_quota_write(env: Environment, *, torn: str) -> tuple[Path, str]:
    """A quota file left as ``torn`` with the pending record of a write from the old to the new content."""
    old, new = "old@example.org:0\n", VALID_MANAGED["dovecot-quotas.cf"]
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text(torn)
    record = executor_module.inplace.PendingWrite(
        "dovecot-quotas.cf",
        None,
        hashlib.sha256(old.encode()).hexdigest(),
        hashlib.sha256(new.encode()).hexdigest(),
        new,
    )
    executor_module.inplace.store_pending(env.paths.managed_dir, record)
    return target, new


def test_the_next_quota_install_completes_an_interrupted_write_first(env: Environment) -> None:
    target, _new = _torn_quota_write(env, torn="tor")
    _stage_managed(env, "dovecot-quotas.cf", "other@example.org:5M\n")

    answer = _install_managed(env, "dovecot-quotas.cf")

    check(answer["ok"] is True)
    check_equal(target.read_text(), "other@example.org:5M\n")
    check(not (env.paths.managed_dir / ".dovecot-quotas.cf.pending").exists())


def test_the_executor_start_completes_a_torn_quota_write_from_its_record(env: Environment) -> None:
    target, new = _torn_quota_write(env, torn="tor")

    env.executor.recover_managed()

    check_equal(target.read_text(), new)
    check(not (env.paths.managed_dir / ".dovecot-quotas.cf.pending").exists())


def test_the_executor_start_discards_a_record_of_a_write_that_never_touched_the_file(env: Environment) -> None:
    target, _new = _torn_quota_write(env, torn="old@example.org:0\n")

    env.executor.recover_managed()

    check_equal(target.read_text(), "old@example.org:0\n")
    check(not (env.paths.managed_dir / ".dovecot-quotas.cf.pending").exists())


def test_an_unusable_pending_record_refuses_the_quota_install_and_changes_nothing(env: Environment) -> None:
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("old@example.org:0\n")
    (env.paths.managed_dir / ".dovecot-quotas.cf.pending").write_text("not json")
    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])

    answer = _install_managed(env, "dovecot-quotas.cf")

    check(answer["ok"] is False)
    check("is unusable" in answer["error"])
    check_equal(target.read_text(), "old@example.org:0\n")


def test_a_roll_forward_of_a_record_that_fails_validation_is_refused(env: Environment) -> None:
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("tor")
    bad = "no-colon-here\n"
    record = executor_module.inplace.PendingWrite(
        "dovecot-quotas.cf", None, hashlib.sha256(b"old").hexdigest(), hashlib.sha256(bad.encode()).hexdigest(), bad
    )
    executor_module.inplace.store_pending(env.paths.managed_dir, record)

    env.executor.recover_managed()

    check_equal(target.read_text(), "tor")
    check((env.paths.managed_dir / ".dovecot-quotas.cf.pending").is_file())


def test_a_failed_quota_recovery_blocks_start_dms_and_quota_writes_until_it_succeeds(env: Environment) -> None:
    _prepare_running_dms(env)
    env.supervisor.state = STOPPED
    target = env.paths.managed_dir / "dovecot-quotas.cf"
    target.write_text("tor")
    bad = "no-colon-here\n"
    record = executor_module.inplace.PendingWrite(
        "dovecot-quotas.cf", None, hashlib.sha256(b"old").hexdigest(), hashlib.sha256(bad.encode()).hexdigest(), bad
    )
    executor_module.inplace.store_pending(env.paths.managed_dir, record)
    env.executor.recover_managed()
    state = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "dms"}})
    check("dovecot-quotas.cf" in state["result"]["quota_recovery_blocked"], str(state))
    started = env.executor.handle(ME, {"operation": "start-dms", "params": {}})
    check(started["ok"] is False)
    check("integrity of dovecot-quotas.cf" in started["error"], started["error"])
    check(("start", "mailserver") not in env.supervisor.calls)
    _stage_managed(env, "dovecot-quotas.cf", VALID_MANAGED["dovecot-quotas.cf"])
    check(_install_managed(env, "dovecot-quotas.cf")["ok"] is False)
    check_equal(target.read_text(), "tor")
    (env.paths.managed_dir / ".dovecot-quotas.cf.pending").unlink()
    target.write_text("old@example.org:0\n")
    check(env.executor.handle(ME, {"operation": "start-dms", "params": {}})["ok"] is True)
    check_equal(env.executor.quota_recovery_blocked, None)


def test_the_apply_logs_a_summary_at_info_and_the_step_json_only_at_debug(
    env: Environment, caplog: pytest.LogCaptureFixture
) -> None:
    _prepare_running_dms(env)
    env.wrappers.effects["clamav-on"] = _switch_on_effects(env)
    env.stage("ENABLE_CLAMAV", "1")
    caplog.set_level("DEBUG", logger="dms-executor")

    check(env.apply("ENABLE_CLAMAV")["ok"] is True)

    records = [
        record for record in caplog.records if record.getMessage().startswith(("apply-start-settings", "apply steps"))
    ]
    by_level = {record.levelname: record.getMessage() for record in records}
    check_equal(by_level["INFO"], "apply-start-settings: 1 steps, 0 failed")
    check('"wrapper": "clamav-on"' in by_level["DEBUG"], "the DEBUG record lacks the step JSON")


def test_a_failed_apply_logs_the_step_and_counter_json_before_it_refuses(
    env: Environment, caplog: pytest.LogCaptureFixture
) -> None:
    _prepare_running_dms(env)
    env.wrappers.exit_codes["clamav-on"] = 1
    env.stage("ENABLE_CLAMAV", "1")
    caplog.set_level("DEBUG", logger="dms-executor")
    check(env.apply("ENABLE_CLAMAV")["ok"] is False)
    by_level = {
        record.levelname: record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(("apply-start-settings:", "apply steps"))
    }
    check_equal(by_level["INFO"], "apply-start-settings: 2 steps, 1 failed")
    check('"wrapper": "clamav-on"' in by_level["DEBUG"] and '"wrapper": "clamav-off"' in by_level["DEBUG"])


def test_the_log_level_follows_the_variable_and_an_invalid_value_falls_back_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    levels: list[str] = []
    monkeypatch.setattr(executor_module.LineLog, "setup", lambda _self, level: levels.append(level))
    for raw in (None, "debug", "loud"):
        executor_module.configure_logging(raw)

    check_equal(levels, ["INFO", "DEBUG", "INFO"])
    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    check_equal(len(warnings), 1)
    check("DMS_MANAGER_LOG_LEVEL" in warnings[0] and "DEBUG, INFO" in warnings[0], warnings[0])


class ProcessKilledError(BaseException):
    """Stands for a kill that no handler of the executor can catch."""


def test_a_kill_between_the_two_tls_replacements_is_recovered_before_any_start(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_chain, old_key = _pair()
    new_chain, new_key = _pair()
    (env.paths.tls_dir / "fullchain.pem").write_bytes(old_chain)
    (env.paths.tls_dir / "privkey.pem").write_bytes(old_key)
    (env.paths.tls_dir / "privkey.pem").chmod(0o400)
    (env.paths.tls_dir / "fullchain.pem").chmod(0o644)
    _stage_pair(env, new_chain, new_key)
    rename = env.executor.rename_entry
    killed: list[bool] = []

    def kill_at_certificate(directory: int, source: str, target: str) -> None:
        if target == "fullchain.pem" and not killed:
            killed.append(True)
            raise ProcessKilledError
        rename(directory, source, target)

    monkeypatch.setattr(env.executor, "rename_entry", kill_at_certificate)
    with pytest.raises(ProcessKilledError):
        _install(env)
    check_equal((env.paths.tls_dir / "privkey.pem").read_bytes(), new_key)
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), old_chain)
    check((env.paths.tls_dir / executor_module.TLS_PENDING_FILE).stat().st_mode & 0o077 == 0)

    env.executor.recover_tls()

    check_equal((env.paths.tls_dir / "privkey.pem").read_bytes(), old_key)
    check_equal((env.paths.tls_dir / "fullchain.pem").read_bytes(), old_chain)
    check_equal((env.paths.tls_dir / "privkey.pem").stat().st_mode & 0o777, 0o400)
    check_equal(sorted(entry.name for entry in env.paths.tls_dir.iterdir()), ["fullchain.pem", "privkey.pem"])
    check(env.executor.tls_recovery_blocked is None)


def test_a_tls_recovery_record_that_cannot_be_applied_blocks_start_dms(env: Environment) -> None:
    env.paths.setup_marker.write_text("")
    env.supervisor.state = EXITED
    (env.paths.tls_dir / executor_module.TLS_PENDING_FILE).write_text("{broken")
    env.executor.recover_tls()
    check(env.executor.tls_recovery_blocked is not None)
    answer = env.executor.handle(ME, {"operation": "start-dms"})
    check(answer["ok"] is False)
    check("TLS pair" in answer["error"])
    (env.paths.tls_dir / executor_module.TLS_PENDING_FILE).unlink()
    check(env.executor.handle(ME, {"operation": "start-dms"})["ok"] is True)


def test_a_durable_restore_marker_restores_the_pristine_trees_without_the_volatile_failure_state(
    env: Environment,
) -> None:
    env.paths.setup_marker.write_text("")
    env.paths.restore_marker.write_text("")
    env.supervisor.state = EXITED
    _dirty_live_tree(env)
    check(env.executor.handle(ME, {"operation": "start-dms"})["ok"] is True)
    check_equal((env.live / "etc" / "postfix" / "main.cf").read_text(), "smtpd_recipient_restrictions = a\n")
    check(not env.paths.restore_marker.exists())


# --- DKIM key installation and selector map ----------------------------------------------------------------
class DkimWorld:
    def __init__(self, env: Environment) -> None:
        self.config = env.paths.managed_dir.parent / "dms-config"
        self.keys = self.config / "rspamd" / "dkim"
        self.keys.mkdir(parents=True)
        for directory in (self.config, self.config / "rspamd", self.keys):
            directory.chmod(0o755)
        self.staging = env.paths.managed_dir / "dkim-staging"
        self.staging.mkdir(mode=0o700)
        self.reloads: list[str] = []
        self.executor = executor_module.Executor(
            replace(env.paths, dms_config_dir=self.config),
            allowed_uids=frozenset({ME}),
            staging_owner=ME,
            active_owner=ME,
            rspamd_ids=lambda: (os.getuid(), os.getgid()),
            reload_rspamd=lambda: self.reloads.append("reload") or True,
        )

    def call(self, operation: str, domain: str = "example.org", selector: str = "mail2026") -> dict[str, Any]:
        params = {"domain": domain, "selector": selector}
        return self.executor.handle(ME, {"operation": operation, "params": params})

    def stage(self, key: bytes | None = None, selector: str = "mail2026") -> Path:
        path = self.staging / f"example.org-{selector}.private"
        path.write_bytes(key or _dkim_pem())
        path.chmod(0o600)
        return path


def _dkim_pem() -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


@pytest.fixture
def dkim(env: Environment) -> DkimWorld:
    return DkimWorld(env)


def test_install_dkim_key_installs_the_private_key_and_its_public_record_and_reloads_rspamd(dkim: DkimWorld) -> None:
    staged = dkim.stage()
    pem = staged.read_bytes()
    answer = dkim.call("install-dkim-key")
    check_equal(answer, {"ok": True, "result": {"installed": "example.org-mail2026.private", "reloaded": True}})
    key = dkim.keys / "example.org-mail2026.private"
    check_equal(
        (key.stat().st_mode & 0o777, serialization.load_pem_private_key(key.read_bytes(), None) is not None),
        (0o600, True),
    )
    record = (dkim.keys / "example.org-mail2026.public.dns.txt").read_text()
    public = dkim.keys / "example.org-mail2026.public.dns.txt"
    check_equal((record.startswith("v=DKIM1; k=rsa; p="), public.stat().st_mode & 0o777), (True, 0o644))
    check_equal((staged.exists(), dkim.reloads, pem != b""), (False, ["reload"], True))


def test_install_dkim_key_never_replaces_an_installed_key_and_keeps_the_staged_key(dkim: DkimWorld) -> None:
    installed = dkim.keys / "example.org-mail2026.private"
    installed.write_bytes(b"productive")
    staged = dkim.stage()
    answer = dkim.call("install-dkim-key")
    check(answer["ok"] is False and "already installed" in answer["error"])
    check_equal((installed.read_bytes(), staged.exists(), dkim.reloads), (b"productive", True, []))


def test_install_dkim_key_refuses_unsafe_input_and_installs_nothing(dkim: DkimWorld, tmp_path: Path) -> None:
    target = dkim.staging / "example.org-mail2026.private"
    secret = tmp_path / "other.pem"
    secret.write_bytes(_dkim_pem())
    target.symlink_to(secret)
    check(dkim.call("install-dkim-key")["ok"] is False)
    target.unlink()
    dkim.stage(b"not a key")
    check(dkim.call("install-dkim-key")["ok"] is False)
    ed_key = ed25519.Ed25519PrivateKey.generate()
    dkim.stage(
        ed_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    check(dkim.call("install-dkim-key")["ok"] is False)
    for domain, selector in (("../x", "mail"), ("example.org", "a/b"), ("Example.org", "mail"), ("example.org", "")):
        check(dkim.call("install-dkim-key", domain, selector)["ok"] is False)
    check_equal((sorted(entry.name for entry in dkim.keys.iterdir()), dkim.reloads), ([], []))


def test_set_dkim_selector_needs_a_key_and_replaces_only_the_line_of_the_domain(dkim: DkimWorld) -> None:
    check(dkim.call("set-dkim-selector")["ok"] is False)
    (dkim.keys / "example.org-mail2026.private").write_bytes(b"key")
    selector_map = dkim.config / "rspamd" / "dkim_selectors.map"
    selector_map.write_text("example.org old\nother.example kept\n")
    answer = dkim.call("set-dkim-selector")
    check_equal(answer, {"ok": True, "result": {"domain": "example.org", "selector": "mail2026", "reloaded": True}})
    check_equal(selector_map.read_text(), "other.example kept\nexample.org mail2026\n")
    check_equal(dkim.reloads, ["reload"])


def test_set_dkim_selector_follows_only_the_provisioned_link_into_the_managed_directory(
    dkim: DkimWorld, env: Environment
) -> None:
    (dkim.keys / "example.org-mail2026.private").write_bytes(b"key")
    managed_map = env.paths.managed_dir / "rspamd" / "dkim_selectors.map"
    managed_map.parent.mkdir()
    managed_map.parent.chmod(0o755)
    managed_map.write_text("")
    link = dkim.config / "rspamd" / "dkim_selectors.map"
    link.symlink_to("../managed/rspamd/dkim_selectors.map")
    check(dkim.call("set-dkim-selector")["ok"] is True)
    check_equal((managed_map.read_text(), link.is_symlink()), ("example.org mail2026\n", True))
    link.unlink()
    link.symlink_to("/etc/passwd")
    check(dkim.call("set-dkim-selector")["ok"] is False)
    check_equal(managed_map.read_text(), "example.org mail2026\n")


# --- anti-spam lists and training ----------------------------------------------------------------------------
class SpamWorld:
    def __init__(self, env: Environment) -> None:
        env.paths.managed_dir.chmod(0o755)
        self.paths = env.paths
        self.staging = env.paths.spam_staging
        self.staging.mkdir(parents=True, mode=0o700)
        self.wrapper_runs: list[str] = []
        self.wrapper_exit = 0
        self.learned = [3, 4]
        self.learns: list[tuple[str, bytes]] = []
        self.dump = ""
        self.executor = executor_module.Executor(
            env.paths,
            allowed_uids=frozenset({ME}),
            staging_owner=ME,
            active_owner=ME,
            supervisor=env.supervisor,
            read_configdump=lambda _section: self.dump,
            run_lists_wrapper=self._wrapper,
            read_learned=lambda: (self.learned[0], self.learned[1]),
            learn=self._learn,
        )

    def _wrapper(self) -> Any:
        self.wrapper_runs.append("run")
        output = "rspamd-lists-apply: reloaded" if self.wrapper_exit == 0 else "boom"
        return executor_module.WrapperRun(self.wrapper_exit, output)

    def _learn(self, verdict: str, data: bytes) -> bool:
        self.learns.append((verdict, data))
        self.learned[0 if verdict == "spam" else 1] += 1
        return True

    def rules(
        self, allow: list[dict[str, str]] | None = None, block: list[dict[str, str]] | None = None
    ) -> dict[str, Any]:
        document = {
            "allow": {"score": -10, "entries": allow or []},
            "block": {"score": 10, "entries": block or []},
        }
        path = self.staging / "rules.json"
        path.write_text(json.dumps(document))
        path.chmod(0o600)
        return self.executor.handle(ME, {"operation": "set-spam-rules", "params": {}})

    def train(self, message: bytes, verdict: str = "spam") -> dict[str, Any]:
        path = self.staging / "message.eml"
        path.write_bytes(message)
        path.chmod(0o600)
        return self.executor.handle(ME, {"operation": "train-spam", "params": {"verdict": verdict}})

    @property
    def rspamd(self) -> Path:
        return self.paths.managed_dir / "rspamd"


@pytest.fixture
def spam(env: Environment) -> SpamWorld:
    return SpamWorld(env)


def test_set_spam_rules_writes_maps_and_one_multimap_section_per_used_kind_then_runs_the_wrapper(
    spam: SpamWorld,
) -> None:
    answer = spam.rules(
        allow=[{"kind": "sender", "value": "Anna@Example.org"}, {"kind": "domain", "value": "example.net"}],
        block=[{"kind": "ip", "value": "192.0.2.0/24"}],
    )
    check_equal(answer["result"]["entries"], {"allow": 2, "block": 1})
    check_equal(answer["result"]["reloaded"], True)
    maps = spam.rspamd / "maps"
    check_equal((maps / "manager-allow-sender.map").read_text(), "anna@example.org\n")
    check_equal((maps / "manager-block-ip.map").read_text(), "192.0.2.0/24\n")
    check_equal((maps / "manager-block-domain.map").read_text(), "")
    fragment = (spam.rspamd / "manager-multimap.conf").read_text()
    check_equal(
        sorted(re.findall(r"^(MANAGER_\w+) \{", fragment, re.MULTILINE)),
        ["MANAGER_ALLOW_DOMAIN", "MANAGER_ALLOW_SENDER", "MANAGER_BLOCK_IP"],
    )
    check("score = -10;" in fragment and "score = 10;" in fragment)
    check_equal((spam.rspamd / "manager-lists.json").stat().st_mode & 0o777, 0o640)
    check_equal((spam.wrapper_runs, (spam.staging / "rules.json").exists()), (["run"], False))


def test_set_spam_rules_with_empty_lists_leaves_an_empty_fragment_so_the_wrapper_removes_the_config(
    spam: SpamWorld,
) -> None:
    check(spam.rules(allow=[{"kind": "domain", "value": "example.net"}])["ok"] is True)
    check(spam.rules()["ok"] is True)
    check_equal(((spam.rspamd / "manager-multimap.conf").read_bytes(), spam.wrapper_runs), (b"", ["run", "run"]))


@pytest.mark.parametrize(
    "entry",
    [
        {"kind": "ip", "value": "192.0.2.1/24"},
        {"kind": "ip", "value": "not-an-ip"},
        {"kind": "domain", "value": "bad domain"},
        {"kind": "domain", "value": "../x"},
        {"kind": "sender", "value": "no-at-sign"},
        {"kind": "sender", "value": "a@b\nc"},
        {"kind": "regexp", "value": "x"},
        {"kind": "domain"},
    ],
)
def test_set_spam_rules_refuses_an_invalid_entry_and_changes_nothing(spam: SpamWorld, entry: dict[str, str]) -> None:
    check(spam.rules(allow=[entry])["ok"] is False)
    check_equal((spam.wrapper_runs, spam.rspamd.exists() and any((spam.rspamd / "maps").iterdir())), ([], False))


def test_set_spam_rules_refuses_duplicates_too_many_entries_and_a_score_out_of_range(spam: SpamWorld) -> None:
    twice = [{"kind": "domain", "value": "example.net"}, {"kind": "domain", "value": "EXAMPLE.net"}]
    check(spam.rules(allow=twice)["ok"] is False)
    many = [{"kind": "sender", "value": f"u{index}@example.net"} for index in range(1001)]
    check(spam.rules(allow=many)["ok"] is False)
    (spam.staging / "rules.json").write_text(
        json.dumps({"allow": {"score": 51, "entries": []}, "block": {"score": 10, "entries": []}})
    )
    check(spam.executor.handle(ME, {"operation": "set-spam-rules", "params": {}})["ok"] is False)
    check_equal(spam.wrapper_runs, [])


def test_set_spam_rules_restores_the_previous_files_when_the_wrapper_fails_and_reports_it(spam: SpamWorld) -> None:
    check(spam.rules(allow=[{"kind": "domain", "value": "example.net"}])["ok"] is True)
    before = (spam.rspamd / "maps" / "manager-allow-domain.map").read_text()
    spam.wrapper_exit = 1
    answer = spam.rules(allow=[{"kind": "domain", "value": "example.org"}])
    check(answer["ok"] is False and "restored" in answer["error"])
    check_equal((spam.rspamd / "maps" / "manager-allow-domain.map").read_text(), before)


def test_set_spam_rules_never_follows_a_link_in_the_staging_directory(spam: SpamWorld, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    (spam.staging / "rules.json").symlink_to(target)
    check(spam.executor.handle(ME, {"operation": "set-spam-rules", "params": {}})["ok"] is False)
    check_equal(spam.wrapper_runs, [])


def test_read_state_spam_lists_names_the_expected_symbols_and_those_rspamd_shows(
    spam: SpamWorld, env: Environment
) -> None:
    spam.rules(allow=[{"kind": "domain", "value": "example.net"}])
    spam.dump = "symbol = MANAGER_ALLOW_DOMAIN;"
    env.supervisor.state = "RUNNING"
    state = spam.executor.handle(ME, {"operation": "read-state", "params": {"area": "spam_lists"}})["result"]
    check_equal(state["expected_symbols"], ["MANAGER_ALLOW_DOMAIN"])
    check(state["lists_hash"] is not None)


def test_train_spam_teaches_the_staged_message_and_answers_the_counters_before_and_after(spam: SpamWorld) -> None:
    answer = spam.train(b"Subject: x\r\n\r\nbody\r\n", "ham")
    check_equal(answer["result"], {"verdict": "ham", "before": {"spam": 3, "ham": 4}, "after": {"spam": 3, "ham": 5}})
    check_equal(
        (spam.learns, (spam.staging / "message.eml").exists()), ([("ham", b"Subject: x\r\n\r\nbody\r\n")], False)
    )


def test_learn_counters_are_read_from_the_output_rspamd_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    stat = (
        b'{"scan_times": [\n nan,\n nan\n ], "statfiles": [{"symbol": "BAYES_SPAM", "revision": 2},'
        b' {"symbol": "BAYES_HAM", "revision": 1}]}'
    )
    monkeypatch.setattr(executor_module, "_rspamc", lambda _action: subprocess.CompletedProcess([], 0, stat))
    reader = next(item for item in fields(executor_module.Executor) if item.name == "read_learned").default_factory()
    check_equal(reader(), (2, 1))


def test_train_spam_refuses_an_empty_oversized_binary_or_unknown_input(spam: SpamWorld) -> None:
    check(spam.train(b"")["ok"] is False)
    check(spam.train(b"x" * (executor_module.MAX_TRAIN_BYTES + 1))["ok"] is False)
    check(spam.train(b"\xff\xfe")["ok"] is False)
    check(spam.train(b"a\x00b")["ok"] is False)
    check(spam.train(b"Subject: x\r\n\r\n", "maybe")["ok"] is False)
    check_equal(spam.learns, [])


@pytest.mark.parametrize(
    ("capable", "answering", "program", "expected"),
    [
        (True, True, "RUNNING", True),
        (False, True, "RUNNING", None),
        (True, False, "STOPPED", False),
        (True, False, "RUNNING", None),
    ],
)
def test_fail2ban_is_enabled_only_with_a_server_that_can_ban(
    env: Environment, capable: bool, answering: bool, program: str, expected: bool | None
) -> None:
    env.supervisor.state = RUNNING
    env.supervisor.extra = f"fail2ban                         {program}   pid 5\n"
    env.executor.net_admin = lambda: capable
    env.executor.socket_open = lambda _path: answering
    answer = env.executor.handle(ME, {"operation": "read-state", "params": {"area": "fail2ban"}})
    check(answer["ok"] is True, str(answer))
    check_equal(answer["result"]["enabled"], expected)
