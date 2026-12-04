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
from app.adapters.contract import OperationStatus, Role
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
        target="env", name="RSPAMD_GREYLISTING", value="1"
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


def test_a_deployment_export_changes_the_declared_environment_but_not_the_running_one() -> None:
    adapter = SimulatedDmsAdapter()
    result = change(adapter, "export-deployment", settings={"services.fail2ban.enabled": True})
    assert result.status is OperationStatus.SUCCEEDED
    assert result.data.reference.startswith("simulated-export-")
    assert adapter.state.env["ENABLE_FAIL2BAN"] == "1"
    assert adapter.state.running_env["ENABLE_FAIL2BAN"] == "0"
    running = {v.key: v for v in read(adapter, "read-deployment-state").data}
    assert running["services.fail2ban.enabled"].value is False
    adapter.simulate_recreate()
    running = {v.key: v for v in read(adapter, "read-deployment-state").data}
    assert running["services.fail2ban.enabled"].value is True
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
    broken = change(
        adapter, "export-deployment", settings={"services.rspamd.enabled": False, "dkim.signing.engine": "rspamd"}
    )
    start_setting = change(adapter, "export-deployment", settings={"spam.greylisting.enabled": True})
    assert unmanaged.functional_error == "setting_not_managed"
    assert runtime.functional_error == "setting_not_managed"
    assert start_setting.functional_error == "setting_not_managed"
    assert broken.functional_error == "dependency_violated"
    assert adapter.state.snapshot() == before


def test_a_configuration_change_by_an_external_writer_changes_the_fingerprint() -> None:
    adapter = SimulatedDmsAdapter()
    baseline = adapter.fingerprint()
    assert read(adapter, "detect-config-change", baseline_fingerprint=baseline).data.changed is False
    adapter.state.env["RSPAMD_GREYLISTING"] = "1"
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
