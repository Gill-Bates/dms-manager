#!/usr/bin/env python3
#
# tests/adapters/test_simulated_adapter.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""SimulatedDmsAdapter: simulation mark, Apply-only configuration, translation, counters."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import pytest

from app.adapters.base import (
    ApplyGrant,
    DmsRepr,
    ExecutionNotPermittedError,
    NotTranslatableError,
    OperationCall,
    OperationResult,
)
from app.adapters.contract import OperationStatus, Role, StartWriteState
from app.adapters.registry import registered_adapters
from app.adapters.simulated import (
    STARTING_PROPOSAL_ENV,
    CounterQueryError,
    SimulatedDmsAdapter,
    SimulationOptions,
)
from app.schemas.domain import ObservationState

GRANT = ApplyGrant(change_set_id=7, plan_id="plan-7")
QUOTA_LIMIT = 1024
CRYPT_VALUE = "$6$salt$verysecrethashvalue"


def read(adapter: SimulatedDmsAdapter, name: str, **parameters: Any) -> OperationResult:
    return adapter.run_operation(OperationCall(operation=name, parameters=parameters, role=Role.ADMINISTRATOR))


def change(adapter: SimulatedDmsAdapter, name: str, **parameters: Any) -> OperationResult:
    return adapter.run_operation(
        OperationCall(operation=name, parameters=parameters, role=Role.ADMINISTRATOR, grant=GRANT)
    )


def test_only_the_simulated_adapter_is_registered() -> None:
    adapters = registered_adapters()
    assert sorted(adapters) == ["simulated"]
    assert adapters["simulated"].simulated is True


def test_every_result_carries_the_simulation_mark_whatever_its_status() -> None:
    adapter = SimulatedDmsAdapter()
    results = [
        read(adapter, "list-mailboxes"),
        read(adapter, "read-quota-usage", address="a@example.org"),
        change(adapter, "delete-mailbox", address="missing@example.org"),
        read(adapter, "no-such-operation"),
    ]
    adapter.fail_counter_queries()
    results.append(read(adapter, "read-spam-statistics"))
    slow = SimulatedDmsAdapter(options=SimulationOptions(timeout_for=lambda _definition: 0.0))
    results.append(read(slow, "list-domains"))
    statuses = {result.status for result in results}
    assert {OperationStatus.SUCCEEDED, OperationStatus.FAILED, OperationStatus.UNSUPPORTED} <= statuses
    assert all(result.simulated is True for result in results)


def test_a_timed_out_simulated_result_is_marked_too() -> None:
    class Slow(SimulatedDmsAdapter):
        def _list_domains(self, _params: Any) -> list[Any]:
            time.sleep(0.3)
            return []

    adapter = Slow(options=SimulationOptions(timeout_for=lambda _definition: 0.05))
    result = read(adapter, "list-domains")
    assert result.status is OperationStatus.TIMED_OUT
    assert result.simulated is True


def test_configuration_runs_only_inside_an_apply_and_reads_change_nothing() -> None:
    adapter = SimulatedDmsAdapter()
    before = adapter.state.snapshot()
    with pytest.raises(ExecutionNotPermittedError):
        adapter.run_operation(
            OperationCall(
                operation="create-mailbox",
                parameters={"address": "a@example.org", "password_hash": CRYPT_VALUE},
                role=Role.ADMINISTRATOR,
            )
        )
    for name in ("list-domains", "list-mailboxes", "list-aliases", "read-service-status", "read-deployment-state"):
        assert read(adapter, name).status is OperationStatus.SUCCEEDED
    adapter.read_state(["spam.greylisting.enabled", "mailbox.a@example.org.quota"])
    assert adapter.state.snapshot() == before


def test_mailbox_alias_and_quota_operations_change_the_in_memory_state() -> None:
    adapter = SimulatedDmsAdapter()
    assert change(adapter, "create-mailbox", address="a@example.org", password_hash=CRYPT_VALUE).status is (
        OperationStatus.SUCCEEDED
    )
    assert change(adapter, "create-mailbox", address="a@example.org", password_hash=CRYPT_VALUE).functional_error == (
        "mailbox_exists"
    )
    change(adapter, "set-quota-target", address="a@example.org", limit_bytes=QUOTA_LIMIT)
    change(adapter, "set-alias", source="b@example.org", targets=["a@example.org"])
    values = adapter.read_state(
        ["mailbox.a@example.org.quota", "alias.b@example.org.targets", "mailbox.zz@example.org.quota"]
    )
    assert values["mailbox.a@example.org.quota"].value == QUOTA_LIMIT
    assert values["alias.b@example.org.targets"].value == ["a@example.org"]
    assert values["mailbox.zz@example.org.quota"].state is ObservationState.UNKNOWN
    domains = read(adapter, "list-domains").data
    assert [domain.name for domain in domains] == ["example.org"]
    assert change(adapter, "delete-alias", source="nope@example.org").functional_error == "alias_not_found"
    change(adapter, "set-alias", source="c@example.org", targets=["b@example.org"])
    aliases_before = dict(adapter.state.aliases)
    assert change(adapter, "set-alias", source="a@example.org", targets=["c@example.org"]).functional_error == (
        "alias_loop"
    )
    assert adapter.state.aliases == aliases_before
    assert change(adapter, "delete-mailbox", address="nope@example.org").functional_error == "mailbox_not_found"


def test_a_self_alias_is_a_loop_but_a_catch_all_never_closes_one() -> None:
    adapter = SimulatedDmsAdapter()
    assert change(adapter, "set-alias", source="a@example.org", targets=["a@example.org"]).functional_error == (
        "alias_loop"
    )
    assert adapter.state.aliases == {}
    change(adapter, "set-alias", source="@example.org", targets=["b@example.org"], kind="catch_all")
    result = change(adapter, "set-alias", source="b@example.org", targets=["c@example.org"])
    assert result.status is OperationStatus.SUCCEEDED
    assert set(adapter.state.aliases) == {("catch_all", "@example.org"), ("address", "b@example.org")}


def test_no_result_exposes_a_password_hash() -> None:
    adapter = SimulatedDmsAdapter()
    results = [
        change(adapter, "create-mailbox", address="a@example.org", password_hash=CRYPT_VALUE),
        change(adapter, "set-mailbox-password", address="a@example.org", password_hash=CRYPT_VALUE + "x"),
        change(adapter, "create-mailbox", address="a@example.org", password_hash=CRYPT_VALUE),
        read(adapter, "list-mailboxes"),
        read(adapter, "read-state", keys=["mailbox.a@example.org.exists", "mailbox.a@example.org.password_hash"]),
    ]
    assert "verysecrethash" not in " ".join(repr(result) for result in results)
    assert adapter.read_state(["mailbox.a@example.org.password_hash"])["mailbox.a@example.org.password_hash"].state == (
        ObservationState.UNKNOWN
    )


def test_translation_follows_the_starting_proposal_names() -> None:
    adapter = SimulatedDmsAdapter()
    assert adapter.to_dms("spam.greylisting.enabled", True) == DmsRepr(
        target="file:start", name="RSPAMD_GREYLISTING", value="1"
    )
    assert adapter.to_dms("spam.learning.auto.enabled", False).value == "0"
    assert adapter.to_dms("services.rspamd.enabled", True).name == "ENABLE_RSPAMD"
    assert STARTING_PROPOSAL_ENV["RSPAMD_LEARN"] == "0"


def test_values_without_a_proven_back_translation_are_unknown() -> None:
    adapter = SimulatedDmsAdapter()
    keys = ["services.rspamd.enabled", "spam.learning.auto.enabled", "dkim.signing.engine"]
    for key, value in adapter.read_state(keys).items():
        assert value.state is ObservationState.UNKNOWN, key
        assert value.value is None
    with pytest.raises(NotTranslatableError):
        adapter.to_dms("dkim.signing.engine", "rspamd")
    with pytest.raises(NotTranslatableError):
        adapter.to_dms("domain.example.org.exists", True)
    assert adapter.from_dms("spam.greylisting.enabled", DmsRepr(target="env", name="X", value="maybe")).state is (
        ObservationState.UNKNOWN
    )


@pytest.mark.usefixtures("legacy_container_recreate")
def test_a_deployment_export_changes_the_declared_environment_but_not_the_running_one() -> None:
    adapter = SimulatedDmsAdapter()
    result = change(adapter, "export-deployment", settings={"services.opendmarc.enabled": True})
    assert result.status is OperationStatus.SUCCEEDED
    assert result.data.reference.startswith("simulated-export-")
    assert adapter.state.env["ENABLE_OPENDMARC"] == "1"
    assert adapter.state.running_env["ENABLE_OPENDMARC"] == "0"
    running = {v.key: v for v in read(adapter, "read-deployment-state").data}
    assert running["services.opendmarc.enabled"].value is False
    adapter.simulate_recreate()
    running = {v.key: v for v in read(adapter, "read-deployment-state").data}
    assert running["services.opendmarc.enabled"].value is True
    status = {s.service: s for s in read(adapter, "read-service-status").data}
    assert status["rspamd"].state == "active"
    assert status["rspamd"].role.value == "monitored"
    assert status["opendkim"].state == "inactive"
    assert status["opendkim"].observation.value == "disabled"
    assert status["smtp"].role.value == "core"
    assert status["smtp"].observation.value == "not_observable"
    aged = datetime(2026, 1, 1, tzinfo=UTC)
    adapter.state.service_checked_at = aged
    assert {s.service: s.checked_at for s in read(adapter, "read-service-status").data}["rspamd"] == aged


def test_a_deployment_export_rejects_unmanaged_and_wrongly_classified_settings_and_broken_dependencies() -> None:
    adapter = SimulatedDmsAdapter()
    before = adapter.state.snapshot()
    unmanaged = change(adapter, "export-deployment", settings={"unknown.key": True})
    runtime = change(adapter, "export-deployment", settings={"mailbox.a@example.org.quota": 5})
    start_setting = change(adapter, "export-deployment", settings={"spam.greylisting.enabled": True})
    assert unmanaged.functional_error == "setting_not_managed"
    assert runtime.functional_error == "setting_not_managed"
    assert start_setting.functional_error == "setting_not_managed"
    assert adapter.state.snapshot() == before


def test_a_configuration_change_by_an_external_writer_changes_the_fingerprint() -> None:
    adapter = SimulatedDmsAdapter()
    baseline = adapter.fingerprint()
    assert read(adapter, "detect-config-change", baseline_fingerprint=baseline).data.changed is False
    adapter.state.env["RSPAMD_GREYLISTING"] = "1"
    assert read(adapter, "detect-config-change", baseline_fingerprint=baseline).data.changed is True


def test_a_start_value_file_change_changes_the_fingerprint_and_runtime_state_does_not() -> None:
    adapter = SimulatedDmsAdapter()
    baseline = adapter.fingerprint()
    adapter.state.running_started_at = datetime(2026, 1, 1, tzinfo=UTC)
    assert read(adapter, "detect-config-change", baseline_fingerprint=baseline).data.changed is False
    adapter.state.start_values["POSTMASTER_ADDRESS"] = "postmaster@example.test"
    assert read(adapter, "detect-config-change", baseline_fingerprint=baseline).data.changed is True


def test_counters_support_reset_and_query_failures_with_source_simulated() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.advance_counters(scanned=10, spam=3, inbound=7, outbound=2)
    snapshot = adapter.read_counters()
    assert (snapshot.scanned, snapshot.spam, snapshot.inbound, snapshot.outbound) == (10, 3, 7, 2)
    assert snapshot.source == "simulated"
    statistics = read(adapter, "read-spam-statistics").data
    assert (statistics.scanned, statistics.actions) == (10, {"spam": 3})
    adapter.reset_counters()
    assert adapter.read_counters().scanned == 0
    adapter.fail_counter_queries()
    with pytest.raises(CounterQueryError):
        adapter.read_counters()
    failed = read(adapter, "read-spam-statistics")
    assert failed.status is OperationStatus.FAILED
    assert failed.technical_error == "interface_unreachable"
    adapter.fail_counter_queries(failing=False)
    assert adapter.read_counters().scanned == 0


def test_logs_come_from_the_simulated_buffer_and_are_bounded() -> None:
    adapter = SimulatedDmsAdapter()
    for index in range(5):
        adapter.append_log("smtp", f"line {index}")
    lines = read(adapter, "read-logs", category="smtp", max_lines=2).data.lines
    assert lines == ["line 3", "line 4"]
    assert read(adapter, "read-logs", category="imap").data.lines == []


def test_dkim_status_stays_unknown_in_the_simulation() -> None:
    adapter = SimulatedDmsAdapter()
    assert read(adapter, "read-dkim-status", domain="example.org").data.state.value == "unknown"


def test_log_tail_delivers_only_appended_lines_and_bounds_a_burst() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.append_log("imap", "old")
    baseline = read(adapter, "read-log-tail", category="imap").data
    assert baseline.lines == [] and baseline.position == "1"
    adapter.append_log("imap", "new one")
    adapter.append_log("imap", "new two")
    fresh = read(adapter, "read-log-tail", category="imap", position=baseline.position).data
    assert fresh.lines == ["new one", "new two"] and not fresh.gap
    burst = read(adapter, "read-log-tail", category="imap", position=fresh.position, max_lines=1)
    assert burst.data.lines == [] and not burst.data.gap
    adapter.append_log("imap", "a")
    adapter.append_log("imap", "b")
    bounded = read(adapter, "read-log-tail", category="imap", position=fresh.position, max_lines=1).data
    assert bounded.lines == ["b"] and bounded.gap
    adapter.state.logs["imap"] = ["restarted"]
    restarted = read(adapter, "read-log-tail", category="imap", position=bounded.position).data
    assert restarted.restarted and restarted.lines == ["restarted"]


def test_log_tail_needs_the_operator_role() -> None:
    adapter = SimulatedDmsAdapter()
    with pytest.raises(ExecutionNotPermittedError):
        adapter.run_operation(
            OperationCall(operation="read-log-tail", parameters={"category": "imap"}, role=Role.READ_ONLY)
        )


SIZE_KEY = "mail.message_size_limit"
GREYLIST_KEY = "spam.greylisting.enabled"
SIZE_FILE = "POSTFIX_MESSAGE_SIZE_LIMIT"
GREYLIST_FILE = "RSPAMD_GREYLISTING"
NEW_SIZE = 52428800


def write_start(adapter: SimulatedDmsAdapter, settings: dict[str, Any], **before: str | None) -> OperationResult:
    return change(
        adapter,
        "write-start-settings",
        settings=settings,
        expected_before={key: before.get(key) for key in settings},
        order=list(settings),
    )


def test_start_settings_translate_to_the_value_file_representation_and_back() -> None:
    adapter = SimulatedDmsAdapter()
    representation = adapter.to_dms(SIZE_KEY, NEW_SIZE)
    assert representation == DmsRepr(target="file:start", name=SIZE_FILE, value=str(NEW_SIZE))
    assert adapter.from_dms(SIZE_KEY, representation).value == NEW_SIZE
    assert adapter.from_dms(SIZE_KEY, DmsRepr(target="env", name=SIZE_FILE, value="1")).state is (
        ObservationState.UNKNOWN
    )


def test_a_written_start_value_is_running_only_after_a_recreate_not_after_a_restart() -> None:
    adapter = SimulatedDmsAdapter()
    started = adapter.state.running_started_at
    written = write_start(adapter, {SIZE_KEY: NEW_SIZE, GREYLIST_KEY: {"reset": True}}, **{SIZE_KEY: None})
    assert written.status is OperationStatus.SUCCEEDED
    assert adapter.state.start_values == {SIZE_FILE: str(NEW_SIZE)}
    stored = {r.key: r for r in read(adapter, "read-start-settings", keys=[SIZE_KEY, GREYLIST_KEY]).data}
    assert (stored[SIZE_KEY].value, stored[SIZE_KEY].value_source) == (NEW_SIZE, "user_override")
    assert stored[GREYLIST_KEY].value_source == "never_set"
    running = read(adapter, "read-running-settings", keys=[SIZE_KEY, GREYLIST_KEY]).data
    assert [(r.key, r.state) for r in running] == [(SIZE_KEY, "known"), (GREYLIST_KEY, "not_observable")]
    assert running[0].value != NEW_SIZE
    adapter.restart()
    assert read(adapter, "read-running-settings", keys=[SIZE_KEY]).data[0].value != NEW_SIZE
    adapter.recreate()
    after = read(adapter, "read-running-settings", keys=[SIZE_KEY]).data[0]
    assert after.value == NEW_SIZE
    assert after.started_at > started


def test_a_write_against_a_changed_value_file_changes_nothing() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.state.start_values[SIZE_FILE] = "1"
    result = write_start(adapter, {SIZE_KEY: NEW_SIZE}, **{SIZE_KEY: "2"})
    assert result.functional_error == "external_change"
    assert adapter.state.start_values == {SIZE_FILE: "1"}


def test_a_recreate_between_two_files_shows_only_the_first_one_and_a_failed_write_is_restored() -> None:
    adapter = SimulatedDmsAdapter()
    seen: list[dict[str, Any]] = []

    def recreate_after_first(key: str) -> None:
        adapter.recreate()
        seen.append(dict(adapter.state.running))
        if key == GREYLIST_KEY:
            message = "simulated failure"
            raise RuntimeError(message)

    adapter.start.after_file_written = recreate_after_first
    failed = write_start(adapter, {SIZE_KEY: NEW_SIZE, GREYLIST_KEY: True})
    assert seen[0][SIZE_KEY] == NEW_SIZE
    assert seen[0][GREYLIST_KEY] is False
    assert failed.status is OperationStatus.FAILED
    assert adapter.state.start_values == {}
    adapter.start.after_file_written = None
    restored = change(adapter, "restore-start-settings", keys=[SIZE_KEY, GREYLIST_KEY])
    assert restored.status is OperationStatus.SUCCEEDED
    assert adapter.state.start_values == {}


def test_a_failed_write_puts_a_stored_value_back_and_removes_a_missing_one_and_reports_foreign_text_as_unclear() -> (
    None
):
    adapter = SimulatedDmsAdapter()
    adapter.state.start_values[GREYLIST_FILE] = "0"

    def fail_after_second(key: str) -> None:
        if key == GREYLIST_KEY:
            message = "simulated failure"
            raise RuntimeError(message)

    adapter.start.after_file_written = fail_after_second
    failed = write_start(adapter, {SIZE_KEY: NEW_SIZE, GREYLIST_KEY: True}, **{GREYLIST_KEY: "0"})
    assert (failed.status, failed.technical_error) == (OperationStatus.FAILED, "unexpected_response")
    assert (failed.data.state, failed.data.rolled_back, failed.data.unclear) == (
        StartWriteState.ROLLED_BACK,
        [SIZE_KEY, GREYLIST_KEY],
        [],
    )
    assert adapter.state.start_values == {GREYLIST_FILE: "0"}

    def foreign_then_fail(key: str) -> None:
        adapter.state.start_values[SIZE_FILE] = "7"
        raise RuntimeError(key)

    adapter.start.after_file_written = foreign_then_fail
    unclear = write_start(adapter, {SIZE_KEY: NEW_SIZE})
    assert (unclear.data.state, unclear.data.unclear, unclear.data.rolled_back) == (
        StartWriteState.UNCLEAR,
        [SIZE_KEY],
        [],
    )
    assert adapter.state.start_values[SIZE_FILE] == "7"


def test_an_invalid_value_file_reads_as_unknown_and_a_restore_leaves_a_foreign_change_in_place() -> None:
    adapter = SimulatedDmsAdapter()
    adapter.state.start_values.update({SIZE_FILE: "007", GREYLIST_FILE: ""})
    readings = read(adapter, "read-start-settings", keys=[SIZE_KEY, GREYLIST_KEY, "mailbox.a@example.org.quota"]).data
    assert [(r.state, r.value, r.error) for r in readings] == [
        ("unknown", None, "invalid_value_file"),
        ("unknown", None, "invalid_value_file"),
        ("unknown", None, "setting_not_managed"),
    ]
    adapter.state.start_values.clear()
    assert write_start(adapter, {SIZE_KEY: NEW_SIZE, GREYLIST_KEY: True}).status is OperationStatus.SUCCEEDED
    adapter.state.start_values[GREYLIST_FILE] = "0"
    restored = change(adapter, "restore-start-settings", keys=[SIZE_KEY, GREYLIST_KEY])
    assert (restored.functional_error, restored.data.rolled_back, restored.data.unclear) == (
        "external_change",
        [SIZE_KEY],
        [GREYLIST_KEY],
    )
    assert adapter.state.start_values == {GREYLIST_FILE: "0"}


def test_a_fixed_service_switch_reads_from_the_wizard_file_and_a_missing_file_is_unknown_not_the_default() -> None:
    adapter = SimulatedDmsAdapter()
    keys = ["services.rspamd.enabled", "services.pop3.enabled", "services.imap.enabled", "services.clamav.enabled"]
    readings = {r.key: r for r in read(adapter, "read-start-settings", keys=keys).data}
    assert (readings["services.rspamd.enabled"].value, readings["services.rspamd.enabled"].value_source) == (
        True,
        "profile_fixed",
    )
    assert readings["services.pop3.enabled"].value is False
    assert (readings["services.imap.enabled"].state, readings["services.imap.enabled"].error) == (
        "unknown",
        "setting_not_managed",
    )
    assert readings["services.clamav.enabled"].value_source == "never_set"
    del adapter.state.wizard_files["ENABLE_RSPAMD"]
    missing = read(adapter, "read-start-settings", keys=["services.rspamd.enabled"]).data[0]
    assert (missing.state, missing.value, missing.error) == ("unknown", None, "value_file_missing")


def test_an_unset_service_stamp_is_fixed_by_the_first_read() -> None:
    adapter = SimulatedDmsAdapter()
    first = {s.service: s.checked_at for s in read(adapter, "read-service-status").data}
    second = {s.service: s.checked_at for s in read(adapter, "read-service-status").data}
    assert first == second
