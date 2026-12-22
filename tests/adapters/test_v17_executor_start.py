#!/usr/bin/env python3
#
# tests/adapters/test_v17_executor_start.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The v17 start-settings operations over the Privileged_Executor: staging, activation, restore and observation.

The operations talk to the real executor code over a real Unix socket; supervisord, the wrappers and the watched
file system are replaced. The gate against the real image proves the same path.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.adapters import registry
from app.adapters.base import ApplyGrant, FunctionalError, OperationCall, TechnicalError
from app.adapters.contract import (
    OperationStatus,
    ResetMarker,
    RestoreStartSettingsParams,
    Role,
    StartWriteState,
    VersionResult,
    WriteStartSettingsParams,
)
from app.adapters.v17 import adapter as v17_adapter
from app.adapters.v17 import executor_start
from app.adapters.v17.start_operations import APPLY_CHANGE_SET
from app.adapters.v17.start_set import MANAGED_START_VARIABLES, START_VALUE_DIR, START_VARIABLE_BY_KEY
from app.config.volume import ManagedVolume
from app.executor_link import ExecutorError, stage_spam_file
from app.schemas.capabilities import Capability
from app.services.start_adoption import is_start_setting
from app.settings.registry import KEY_MESSAGE_SIZE_LIMIT, default_registry
from tests.executor_world import RUNNING, ExecutorWorld, executor_module

CLAMAV = "services.clamav.enabled"
CLAMAV_FILE = "ENABLE_CLAMAV"
SIZE_FILE = "POSTFIX_MESSAGE_SIZE_LIMIT"
START_FILES = tuple(f"{START_VALUE_DIR}/{name}" for name in MANAGED_START_VARIABLES)
SECOND_CALL = 2
CONFIRMED = VersionResult(version="17.0.0", confirmed=True)
ANTIVIRUS = "etc/rspamd/local.d/antivirus.conf"
CLAMAV_ON_PROGRAMS = (
    "clamav                           RUNNING   pid 9, uptime 0:00:02\n"
    "rspamd                           RUNNING   pid 8, uptime 0:01:00\n"
)


def check(condition: object, message: str = "check failed") -> None:
    if not condition:
        pytest.fail(message)


def check_equal(actual: object, expected: object) -> None:
    if actual != expected:
        pytest.fail(f"expected {expected!r}, got {actual!r}")


class StubWrappers:
    """The executor never starts a real wrapper in these tests."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.effect: Any = None

    def run(self, name: str) -> Any:
        self.calls.append(name)
        if self.effect is not None:
            self.effect()
        return executor_module.WrapperRun(0, "")


class Rig:
    """A world with a real executor, the volume of its managed directory and the executor operations on top."""

    def __init__(self, world: ExecutorWorld) -> None:
        self.world = world
        self.fs = world.root / "fs"
        (self.fs / "etc").mkdir(parents=True)
        (self.fs / "etc" / "group").write_text("clamav:x:110:\n")
        self.wrappers = StubWrappers()
        world.executor.wrappers = self.wrappers
        world.executor.monitor = executor_module.Monitor(root=self.fs)
        for name, text in (("ENABLE_CLAMAV", "0"), ("POSTFIX_MESSAGE_SIZE_LIMIT", "20000000")):
            (world.paths.active / name).write_text(text)
            (world.paths.active / name).chmod(0o644)
        self.volume = ManagedVolume(world.paths.managed_dir, START_FILES)
        self.operations = executor_start.ExecutorStartSettingsOperations(self.volume, link=world.link)

    def active(self, name: str) -> str | None:
        path = self.world.paths.active / name
        return path.read_text() if path.exists() else None

    def staged(self) -> list[str]:
        return sorted(path.name for path in self.world.link.staging_dir.iterdir())

    def write(self, settings: dict[str, Any], before: dict[str, str | None]) -> Any:
        params = WriteStartSettingsParams(settings=settings, expected_before=before, order=list(settings))
        return self.operations.write(params)


@pytest.fixture
def rig(executor_world: ExecutorWorld) -> Rig:
    return Rig(executor_world)


# --- write path ---------------------------------------------------------------------------------------------


def test_the_write_stages_the_value_and_the_executor_activates_it(rig: Rig) -> None:
    seen: dict[str, Any] = {}

    def snapshot() -> None:
        seen["active"] = rig.active(SIZE_FILE)
        seen["staged"] = rig.staged()

    rig.world.executor.after_read = snapshot

    result = rig.write({KEY_MESSAGE_SIZE_LIMIT: 5_000_000}, {KEY_MESSAGE_SIZE_LIMIT: "20000000"})

    # Until the executor has read the staged file, the active file still holds the old text.
    check_equal(seen, {"active": "20000000", "staged": [SIZE_FILE]})
    check_equal(rig.active(SIZE_FILE), "5000000")
    check_equal((result.state, result.written, result.removed), (StartWriteState.APPLIED, [KEY_MESSAGE_SIZE_LIMIT], []))


def test_the_manager_cannot_create_a_file_in_the_active_directory(rig: Rig) -> None:
    rig.world.executor.after_read = lambda: check_equal(rig.active(CLAMAV_FILE), "0")

    rig.write({CLAMAV: True}, {CLAMAV: "0"})

    check_equal(rig.active(CLAMAV_FILE), "1")
    check_equal(rig.wrappers.calls, [])


def test_the_write_is_refused_when_the_active_file_changed_after_the_plan(rig: Rig) -> None:
    (rig.world.paths.active / SIZE_FILE).write_text("30000000")
    (rig.world.paths.active / SIZE_FILE).chmod(0o644)

    with pytest.raises(FunctionalError, match="differs from the state observed before"):
        rig.write({KEY_MESSAGE_SIZE_LIMIT: 5_000_000}, {KEY_MESSAGE_SIZE_LIMIT: "20000000"})

    check_equal(rig.staged(), [])
    check_equal(rig.active(SIZE_FILE), "30000000")


def test_a_reset_is_refused_without_staging_anything(rig: Rig) -> None:
    with pytest.raises(FunctionalError, match="cannot be reset"):
        rig.write({CLAMAV: ResetMarker(reset=True)}, {CLAMAV: "0"})

    check_equal(rig.staged(), [])


def test_a_refusal_of_the_executor_fails_the_write_and_puts_the_earlier_key_back(rig: Rig) -> None:
    calls: list[int] = []

    def refuse_second() -> None:
        calls.append(1)
        if len(calls) == SECOND_CALL:
            message = "refused by the test"
            raise executor_module.RefusedError(message)

    rig.world.executor.after_read = refuse_second

    with pytest.raises(TechnicalError) as caught:
        rig.write(
            {KEY_MESSAGE_SIZE_LIMIT: 5_000_000, CLAMAV: True},
            {KEY_MESSAGE_SIZE_LIMIT: "20000000", CLAMAV: "0"},
        )

    check_equal(caught.value.data.state, StartWriteState.ROLLED_BACK)
    check_equal(rig.active(SIZE_FILE), "20000000")
    check_equal(rig.active(CLAMAV_FILE), "0")


def test_a_wrapper_with_exit_code_zero_and_a_measured_deviation_is_a_failed_write(rig: Rig) -> None:
    rig.world.paths.setup_marker.write_text("")

    def stray_change() -> None:
        (rig.fs / "etc" / "postfix").mkdir(exist_ok=True)
        (rig.fs / "etc" / "postfix" / "main.cf").write_text("mydestination =\n")

    rig.wrappers.effect = stray_change

    with pytest.raises(TechnicalError, match=r"deviations: unexpected change of /etc/postfix/main\.cf"):
        rig.write({CLAMAV: True}, {CLAMAV: "0"})

    check_equal(rig.wrappers.calls, ["clamav-on", "clamav-off"])
    check_equal(rig.active(CLAMAV_FILE), "0")


def test_a_failed_write_is_a_failed_operation_of_the_adapter_not_a_success(rig: Rig) -> None:
    rig.world.executor.allowed_uids = frozenset()
    adapter = executor_start.ExecutorAdapterV17(rig.volume, version=lambda: CONFIRMED, link=rig.world.link)
    call = OperationCall(
        operation="write-start-settings",
        parameters={"settings": {CLAMAV: True}, "expected_before": {CLAMAV: "0"}, "order": [CLAMAV]},
        role=Role.ADMINISTRATOR,
        grant=ApplyGrant(change_set_id=1, plan_id="plan-1"),
    )

    result = adapter.run_operation(call)

    check(result.status is not OperationStatus.SUCCEEDED, f"a refused write ended as {result.status}")
    check_equal(rig.active(CLAMAV_FILE), "0")


def test_restore_activates_the_text_each_file_had_before_the_change_set(rig: Rig) -> None:
    token = APPLY_CHANGE_SET.set(7)
    try:
        rig.write({KEY_MESSAGE_SIZE_LIMIT: 5_000_000}, {KEY_MESSAGE_SIZE_LIMIT: "20000000"})
        result = rig.operations.restore(RestoreStartSettingsParams(keys=[KEY_MESSAGE_SIZE_LIMIT]))
    finally:
        APPLY_CHANGE_SET.reset(token)

    check_equal(result.rolled_back, [KEY_MESSAGE_SIZE_LIMIT])
    check_equal(rig.active(SIZE_FILE), "20000000")


def test_restore_without_a_journal_entry_is_unclear_and_changes_nothing(rig: Rig) -> None:
    token = APPLY_CHANGE_SET.set(8)
    try:
        with pytest.raises(FunctionalError) as caught:
            rig.operations.restore(RestoreStartSettingsParams(keys=[KEY_MESSAGE_SIZE_LIMIT]))
    finally:
        APPLY_CHANGE_SET.reset(token)

    check_equal(caught.value.data.unclear, [KEY_MESSAGE_SIZE_LIMIT])
    check_equal(rig.staged(), [])


def test_the_executor_adapter_is_registered_for_the_exact_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(registry.REAL_ADAPTERS, "17.0.0", registry.REAL_ADAPTERS["17.0.0"])
    executor_start.register_executor_adapter()

    spec = registry.REAL_ADAPTERS["17.0.0"]
    adapter = spec.create(ManagedVolume(Path("/nonexistent"), START_FILES), version=lambda: CONFIRMED, probe=None)

    check(isinstance(adapter, executor_start.ExecutorAdapterV17), f"the registered adapter is {type(adapter).__name__}")


# --- running observation -----------------------------------------------------------------------------------


def _list_programs(rig: Rig, lines: str) -> None:
    original = rig.world.supervisor.status
    rig.world.supervisor.status = lambda program=None: original(program) + (lines if program is None else "")


def _clamav_on(rig: Rig) -> None:
    rig.world.supervisor.state = RUNNING
    rig.fs.joinpath("etc/rspamd/local.d").mkdir(parents=True)
    (rig.fs / ANTIVIRUS).write_text("enabled = true;\n")
    (rig.fs / "etc/amavis/conf.d").mkdir(parents=True)
    (rig.fs / "etc/amavis/conf.d/61-dms_auto_generated").write_text("use strict;\n1;  # ensure a defined return\n")
    (rig.fs / "etc/cron.d").mkdir(parents=True)
    (rig.fs / "etc/cron.d/clamav-freshclam").write_text("17 1 * * * clamav freshclam\n")
    (rig.fs / "etc/logrotate.d").mkdir(parents=True)
    (rig.fs / "etc/logrotate.d/clamav-daemon").write_text("{}\n")
    (rig.fs / "etc/group").write_text("clamav:x:110:_rspamd\n")
    _list_programs(rig, CLAMAV_ON_PROGRAMS)


def test_the_clamav_reading_is_known_only_with_a_confirmed_target_state(rig: Rig) -> None:
    [unknown] = rig.operations.running([CLAMAV])
    check_equal((unknown.state, unknown.value), ("unknown", None))

    _clamav_on(rig)
    [known] = rig.operations.running([CLAMAV])

    check_equal((known.state, known.value, known.source), ("known", True, "executor"))
    check(known.started_at is not None and known.observed_at is not None and known.started_at <= known.observed_at)


def test_the_postgrey_reading_is_known_only_when_fragment_program_and_port_agree(rig: Rig) -> None:
    postgrey = "services.postgrey.enabled"
    rig.world.supervisor.state = RUNNING
    rig.world.executor.read_restrictions = lambda: "permit_mynetworks, check_policy_service inet:127.0.0.1:10023"
    rig.world.executor.port_open = lambda _port: True
    _list_programs(rig, "postgrey   RUNNING   pid 5, uptime 0:00:01\n")
    [known] = rig.operations.running([postgrey])
    check_equal((known.state, known.value, known.source), ("known", True, "executor"))
    rig.world.executor.port_open = lambda _port: False
    [unknown] = rig.operations.running([postgrey])
    check_equal((unknown.state, unknown.value), ("unknown", None))


def test_the_dovecot_protocol_readings_follow_their_ports_and_need_a_running_dovecot(rig: Rig) -> None:
    keys = ["services.pop3.enabled", "services.managesieve.enabled"]
    rig.world.supervisor.state = RUNNING
    rig.world.executor.port_open = lambda port: port == executor_module.DOVECOT_PORTS["pop3"]
    _list_programs(rig, "dovecot   RUNNING   pid 5, uptime 0:00:01\n")
    pop3, sieve = rig.operations.running(keys)
    check_equal([(pop3.state, pop3.value), (sieve.state, sieve.value)], [("known", True), ("known", False)])
    _list_programs(rig, "dovecot   STOPPED   Not started\n")
    check_equal([reading.state for reading in rig.operations.running(keys)], ["unknown", "unknown"])


def test_the_rspamd_group_readings_come_from_one_observation_and_are_unknown_when_a_check_is_missing(rig: Rig) -> None:
    keys = [
        "spam.greylisting.enabled",
        "spam.learning.auto.enabled",
        "spam.move_to_junk.enabled",
        "spam.check_authenticated.enabled",
        "spam.hfilter.enabled",
        "spam.hfilter.hostname_unknown_score",
        "spam.mark_as_read.enabled",
    ]
    rig.world.supervisor.state = RUNNING
    rig.world.executor.read_configdump = lambda section: (
        "greylist {\n enabled = true;\n}\n" if section == "greylist" else None
    )
    readings = {reading.key: reading for reading in rig.operations.running(keys)}
    check_equal(
        (readings[keys[0]].state, readings[keys[0]].value, readings[keys[0]].source), ("unknown", None, "executor")
    )
    check_equal(readings[keys[3]].state, "unknown")
    check_equal([readings[key].state for key in keys[4:]], ["unknown"] * 3)


def test_the_host_name_filter_and_mark_as_read_readings_come_from_the_files_with_running_services(rig: Rig) -> None:
    keys = ["spam.hfilter.enabled", "spam.hfilter.hostname_unknown_score", "spam.mark_as_read.enabled"]
    rig.world.supervisor.state = RUNNING
    (rig.world.paths.active / "ENABLE_RSPAMD").write_text("1")
    _list_programs(rig, "rspamd   RUNNING   pid 7, uptime 0:00:01\ndovecot   RUNNING   pid 8, uptime 0:00:01\n")
    rig.world.executor.read_configdump = lambda _section: None
    local_d, after = rig.fs / "etc/rspamd/local.d", rig.fs / "usr/lib/dovecot/sieve-global/after"
    local_d.mkdir(parents=True)
    after.mkdir(parents=True)
    (local_d / "hfilter_group.conf").write_text("symbols {\n  X {\n    score = 9; # tag\n  }\n}\n")
    (after / "60-spam_mark_as_read.svbin").write_text("x")
    sieve = rig.fs / "etc/dovecot/conf.d/90-sieve.conf"
    sieve.parent.mkdir(parents=True)
    sieve.write_text("sieve_script spam_mark_as_read {\n  type = after\n}\n")
    readings = {reading.key: reading for reading in rig.operations.running(keys)}
    check_equal(
        [(k, readings[k].state, readings[k].value) for k in keys],
        [(keys[0], "known", True), (keys[1], "known", 9), (keys[2], "known", True)],
    )
    check("not a scored message" in readings[keys[0]].covers)
    (local_d / "hfilter_group.conf").unlink()
    readings = {reading.key: reading for reading in rig.operations.running(keys)}
    check_equal(
        [(readings[k].state, readings[k].value) for k in keys], [("known", False), ("unknown", None), ("known", True)]
    )


class RecordingLink:
    """The real link that remembers the area of every read-state request."""

    def __init__(self, link: Any) -> None:
        self._link = link
        self.areas: list[str] = []

    def call(self, operation: str, params: Any = None, **kwargs: Any) -> Any:
        if operation == "read-state":
            self.areas.append(params["area"])
        return self._link.call(operation, params, **kwargs)


def test_every_observed_key_is_read_with_one_request_per_area(rig: Rig) -> None:
    link = RecordingLink(rig.world.link)
    operations = executor_start.ExecutorStartSettingsOperations(rig.volume, link=link)
    keys = list(executor_start.OBSERVED_KEYS)
    rig.world.supervisor.state = RUNNING
    readings = operations.running(keys)
    check_equal([reading.key for reading in readings], keys)
    check_equal(
        sorted(link.areas), ["clamav", "dovecot", "message_size", "postfix", "reports", "rspamd", "services", "srs"]
    )
    rig.world.stop()
    link.areas.clear()
    failed = operations.running(keys)
    check(all(reading.state == "unknown" for reading in failed))
    check_equal(len(link.areas), len(set(link.areas)))


def test_an_unreachable_executor_gives_an_unknown_reading_not_an_error(rig: Rig) -> None:
    rig.world.stop()

    [reading] = rig.operations.running([CLAMAV])

    check_equal((reading.state, reading.value), ("unknown", None))


def test_the_message_size_reading_comes_from_the_executor_observation(rig: Rig) -> None:
    now = datetime.now(UTC)
    rig.world.executor.observe_size = lambda: executor_module.RunningObservation(
        KEY_MESSAGE_SIZE_LIMIT, "known", 52_428_800, now, now, "ehlo_size"
    )

    [reading] = rig.operations.running([KEY_MESSAGE_SIZE_LIMIT])

    check_equal((reading.state, reading.value, reading.source), ("known", 52_428_800, "executor"))


def test_the_postfix_group_readings_come_from_one_observation_and_an_empty_relay_host_is_unknown(
    rig: Rig,
) -> None:
    rig.world.supervisor.state = RUNNING
    _list_programs(rig, "postfix   RUNNING   pid 6, uptime 0:00:01\n")
    rig.world.executor.read_postconf = lambda: {
        "smtpd_sender_login_maps": "",
        "mua_sender_restrictions": "reject",
        "tls_high_cipherlist": "DEFAULT",
        "postscreen_dnsbl_sites": "",
        "postscreen_greet_action": "enforce",
        "postscreen_bare_newline_action": "enforce",
        "mailbox_size_limit": "0",
        "virtual_mailbox_limit": "0",
        "relayhost": "",
        "dms_smtpd_sender_restrictions": "check_sender_access hash:/etc/postfix/x, reject_unknown_client_hostname",
    }
    keys = ["relay.default_host", "smtp.postscreen.action", "tls.level", "smtp.reject_unknown_client_hostname.enabled"]
    readings = {reading.key: reading for reading in rig.operations.running(keys)}
    check_equal((readings[keys[0]].state, readings[keys[0]].value), ("unknown", None))
    check_equal((readings[keys[1]].state, readings[keys[1]].value), ("known", "enforce"))
    check_equal(readings[keys[2]].state, "unknown")
    check_equal((readings[keys[3]].state, readings[keys[3]].value), ("known", True))
    check("not the refusal of a message" in readings[keys[3]].covers)


def test_an_empty_relay_host_and_an_empty_exclusion_list_are_written_as_empty_files(rig: Rig) -> None:
    for name, text in (("DEFAULT_RELAY_HOST", "relay.example.test"), ("SRS_EXCLUDE_DOMAINS", "example.org")):
        (rig.world.paths.active / name).write_text(text)
        (rig.world.paths.active / name).chmod(0o644)

    result = rig.write(
        {"relay.default_host": ResetMarker(reset=True), "forwarding.srs.exclude_domains": []},
        {"relay.default_host": "relay.example.test", "forwarding.srs.exclude_domains": "example.org"},
    )

    check_equal(result.state, StartWriteState.APPLIED)
    check_equal((rig.active("DEFAULT_RELAY_HOST"), rig.active("SRS_EXCLUDE_DOMAINS")), ("", ""))


def test_the_srs_readings_come_from_one_observation(rig: Rig) -> None:
    rig.world.supervisor.state = RUNNING
    _list_programs(rig, "postsrsd   RUNNING   pid 6, uptime 0:00:01\n")
    (rig.fs / "etc" / "default").mkdir()
    (rig.fs / "etc" / "default" / "postsrsd").write_text("SRS_DOMAIN=example.org\nSRS_EXCLUDE_DOMAINS=a.example\n")
    rig.world.executor.read_srs = lambda: {
        "sender_canonical_maps": "tcp:localhost:10001",
        "sender_canonical_classes": "header_sender",
        "recipient_canonical_maps": "tcp:localhost:10002",
        "recipient_canonical_classes": "envelope_recipient,header_recipient",
    }
    rig.world.executor.port_open = lambda port: port in (10001, 10002)
    keys = ["forwarding.srs.enabled", "forwarding.srs.exclude_domains", "forwarding.srs.sender_classes"]

    readings = {reading.key: reading for reading in rig.operations.running(keys)}

    check_equal(
        [(readings[key].state, readings[key].value) for key in keys],
        [("known", True), ("known", ["a.example"]), ("known", "header_sender")],
    )


def test_the_report_readings_come_from_the_reports_area_and_an_empty_trigger_is_unknown(rig: Rig) -> None:
    rig.world.supervisor.state = RUNNING
    _list_programs(rig, "cron   RUNNING   pid 6, uptime 0:00:01\n")
    (rig.fs / "etc" / "logrotate.d").mkdir(parents=True)
    (rig.fs / "etc" / "logrotate.d" / "maillog").write_text("/x {\n  rotate 7\n  monthly\n}\n")
    keys = ["logs.rotation.interval", "logs.rotation.count", "reports.pflogsumm.trigger", "reports.logwatch.interval"]
    readings = {reading.key: reading for reading in rig.operations.running(keys)}
    check_equal(
        [(readings[key].state, readings[key].value) for key in keys],
        [("known", "monthly"), ("known", 7), ("unknown", None), ("known", "none")],
    )


def test_the_optional_report_variables_reset_to_empty_files_and_the_others_cannot_be_reset(rig: Rig) -> None:
    before = {
        "reports.pflogsumm.trigger": "daily_cron",
        "reports.pflogsumm.recipient": "a@example.org",
        "reports.pflogsumm.sender": "s@example.org",
        "reports.logwatch.recipient": "a@example.org",
        "reports.logwatch.sender": "s@example.org",
        "reports.recipient": "a@example.org",
        "reports.sender": "s@example.org",
    }
    names = (
        "PFLOGSUMM_TRIGGER",
        "PFLOGSUMM_RECIPIENT",
        "PFLOGSUMM_SENDER",
        "LOGWATCH_RECIPIENT",
        "LOGWATCH_SENDER",
        "REPORT_RECIPIENT",
        "REPORT_SENDER",
    )
    for name, text in zip(names, before.values(), strict=True):
        (rig.world.paths.active / name).write_text(text)
        (rig.world.paths.active / name).chmod(0o644)
    result = rig.write(dict.fromkeys(before, ResetMarker(reset=True)), before)
    check_equal(result.state, StartWriteState.APPLIED)
    check_equal([rig.active(name) for name in names], [""] * len(names))
    for key in ("logs.rotation.interval", "logs.rotation.count", "reports.logwatch.interval"):
        with pytest.raises(FunctionalError, match="cannot be reset"):
            rig.write({key: ResetMarker(reset=True)}, {key: "x"})


def test_adapter_executor_and_registry_handle_the_same_start_variables() -> None:
    adapter = {START_VARIABLE_BY_KEY[key].name for key in executor_start.OBSERVED_KEYS}
    executor = set(executor_module.HANDLERS)
    for variables, _program in executor_module.CONVERGENT.values():
        executor |= set(variables)
    # The registry has no start-key list of its own since the Unknown states; the start settings are its restart class.
    registry_names = {START_VARIABLE_BY_KEY[d.key].name for d in default_registry().definitions if is_start_setting(d)}
    check_equal(adapter, executor)
    check_equal(adapter, registry_names)


# --- anti-spam lists and training -----------------------------------------------------------------------------
RULE_SYMBOLS = "MANAGER_ALLOW_SENDER MANAGER_BLOCK_IP"
ALLOW_LIST = {"score": -10, "entries": [{"kind": "sender", "value": "a@example.org"}]}
BLOCK_LIST = {"score": 10, "entries": [{"kind": "ip", "value": "192.0.2.7"}]}
EMPTY_ALLOW = {"score": -10, "entries": []}
EMPTY_BLOCK = {"score": 10, "entries": []}


class SpamRig:
    def __init__(self, world: ExecutorWorld) -> None:
        self.world = world
        world.paths.managed_dir.chmod(0o755)
        world.paths.spam_staging.mkdir(mode=0o700)
        world.supervisor.state = RUNNING
        status = world.supervisor.status
        world.supervisor.status = lambda program=None: status(program) + "rspamd   RUNNING   pid 8, uptime 0:01:00\n"
        self.dump = ""
        self.learned = [0, 0]
        self.learns: list[tuple[str, bytes]] = []
        executor = world.executor
        executor.read_configdump = lambda _section: self.dump
        executor.run_lists_wrapper = lambda: executor_module.WrapperRun(0, "rspamd-lists-apply: reloaded")
        executor.read_learned = lambda: (self.learned[0], self.learned[1])
        executor.learn = self._learn
        volume = ManagedVolume(world.paths.managed_dir, START_FILES)
        self.adapter = executor_start.ExecutorAdapterV17(volume, version=lambda: CONFIRMED, link=world.link)

    def _learn(self, verdict: str, data: bytes) -> bool:
        self.learns.append((verdict, data))
        self.learned[0 if verdict == "spam" else 1] += 1
        return True

    def run(self, operation: str, parameters: dict[str, Any], role: Role = Role.ADMINISTRATOR) -> Any:
        return self.adapter.run_operation(OperationCall(operation=operation, parameters=parameters, role=role))

    def set_rules(self, allow: dict[str, Any] = EMPTY_ALLOW, block: dict[str, Any] = EMPTY_BLOCK) -> Any:
        return self.run("set-spam-rules", {"allow": allow, "block": block})


@pytest.fixture
def spam(executor_world: ExecutorWorld, monkeypatch: pytest.MonkeyPatch) -> SpamRig:
    # The capabilities stay unproven in the product until the gate evidence exists; the handlers are tested as proven.
    unproven = tuple(
        c
        for c in vars(v17_adapter)["_UNPROVEN_CAPABILITIES"]
        if c not in (Capability.SPAM_RULES, Capability.SPAM_TRAINING)
    )
    monkeypatch.setattr(v17_adapter, "_UNPROVEN_CAPABILITIES", unproven)
    monkeypatch.setattr(v17_adapter, "_UNIMPLEMENTED_CAPABILITIES", frozenset())
    return SpamRig(executor_world)


def test_a_list_change_is_applied_only_when_the_dump_shows_exactly_the_expected_symbols(spam: SpamRig) -> None:
    spam.dump = "symbols: MANAGER_ALLOW_SENDER; MANAGER_BLOCK_IP;"
    result = spam.set_rules(ALLOW_LIST, BLOCK_LIST)
    check_equal(result.status, OperationStatus.SUCCEEDED)
    check_equal(
        (
            result.data.model_dump()["applied"],
            result.data.model_dump()["reloaded"],
            result.data.model_dump()["entries"],
        ),
        (True, True, 2),
    )


def test_a_removed_entry_is_not_applied_while_the_dump_still_shows_its_symbol(spam: SpamRig) -> None:
    spam.dump = "symbols: MANAGER_ALLOW_SENDER; MANAGER_BLOCK_IP;"
    spam.set_rules(ALLOW_LIST, BLOCK_LIST)
    result = spam.set_rules(ALLOW_LIST)
    check_equal(result.status, OperationStatus.SUCCEEDED)
    check_equal(result.data.model_dump()["applied"], False)
    check("effect is unknown" in result.data.model_dump()["reason"], str(result.data))
    spam.dump = "symbols: MANAGER_ALLOW_SENDER;"
    check_equal(spam.set_rules(ALLOW_LIST).data.model_dump()["applied"], True)


def test_emptying_both_lists_is_applied_only_when_no_manager_symbol_is_left(spam: SpamRig) -> None:
    spam.dump = RULE_SYMBOLS
    check_equal(spam.set_rules().data.model_dump()["applied"], False)
    spam.dump = ""
    check_equal(spam.set_rules().data.model_dump()["applied"], True)


def test_the_lists_are_read_back_from_the_executor_with_the_symbols_rspamd_shows(spam: SpamRig) -> None:
    spam.dump = RULE_SYMBOLS
    spam.set_rules(ALLOW_LIST, BLOCK_LIST)
    data = spam.run("read-spam-rules", {}, Role.READ_ONLY).data.model_dump()
    check_equal(data["allow"]["entries"], [{"kind": "sender", "value": "a@example.org"}])
    check_equal(data["block"]["entries"], [{"kind": "ip", "value": "192.0.2.7/32"}])
    check_equal(sorted(data["loaded_symbols"]), sorted(RULE_SYMBOLS.split()))


def test_training_stages_the_message_and_teaches_it_once(spam: SpamRig) -> None:
    message = "From: a@example.org\nSubject: x\n\nbody\n"
    result = spam.run("train-spam", {"message": message, "verdict": "ham"}, Role.OPERATOR)
    check_equal(result.status, OperationStatus.SUCCEEDED)
    check_equal(spam.learns, [("ham", message.encode())])
    check_equal(spam.learned, [0, 1])


def test_concurrent_trainings_learn_each_message_with_its_own_verdict(spam: SpamRig) -> None:
    first_learning, second_may_stage = threading.Event(), threading.Event()
    original = spam.world.executor.learn

    def slow_learn(verdict: str, data: bytes) -> bool:
        first_learning.set()
        second_may_stage.wait(0.3)
        return original(verdict, data)

    spam.world.executor.learn = slow_learn
    calls = {"spam": "Subject: a\n\nspam body\n", "ham": "Subject: b\n\nham body\n"}
    results: dict[str, Any] = {}

    def train(verdict: str) -> None:
        results[verdict] = spam.run("train-spam", {"message": calls[verdict], "verdict": verdict}, Role.OPERATOR)

    threads = [threading.Thread(target=train, args=("spam",))]
    threads[0].start()
    first_learning.wait(2)
    threads.append(threading.Thread(target=train, args=("ham",)))
    threads[1].start()
    for thread in threads:
        thread.join(5)
    check_equal(sorted(spam.learns), sorted((v, m.encode()) for v, m in calls.items()))
    check_equal({v: r.status for v, r in results.items()}, dict.fromkeys(calls, OperationStatus.SUCCEEDED))


def test_a_refused_list_is_a_failed_operation_and_leaves_no_rules_file(spam: SpamRig) -> None:
    entry = {"kind": "ip", "value": "not-an-address"}
    result = spam.set_rules(block={"score": 10, "entries": [entry]})
    check(result.status is not OperationStatus.SUCCEEDED, f"a bad entry ended as {result.status}")
    check(not (spam.world.paths.managed_dir / "rspamd" / "manager-lists.json").exists())


def test_staging_without_the_spam_directory_fails_closed_with_a_named_reason(executor_world: ExecutorWorld) -> None:
    with pytest.raises(ExecutorError, match="staging directory is missing"):
        stage_spam_file(executor_world.link, "rules.json", b"{}")
