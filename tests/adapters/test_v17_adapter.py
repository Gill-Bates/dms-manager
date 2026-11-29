#!/usr/bin/env python3
#
# tests/adapters/test_v17_adapter.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsAdapterV17 over a temporary managed volume: the proven operations, the write lock and the limits."""

from __future__ import annotations

import socket
import time
from pathlib import Path
from typing import Any

import pytest

from app.adapters.base import ApplyGrant, Availability, DmsRepr, NotTranslatableError, OperationCall, TechnicalError
from app.adapters.contract import OperationStatus, Role, VersionResult
from app.adapters.stale_cache import CachedRspamd, CachedServiceProbe
from app.adapters.v17 import MANAGED_FILES, SECRET_FILES, DmsAdapterV17, TcpServiceProbe
from app.adapters.v17.sources import V17Sources
from app.adapters.version_declaration import REVIEWED_RELEASES, Declaration, ProbeReadings, VersionAttestation
from app.config.volume import ManagedVolume
from app.config.volume_journal import ConfigSnapshotJournal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ConfigSnapshotRepository
from app.schemas.capabilities import Capability
from app.schemas.domain import ObservationState
from app.security.crypto import KeyRing
from app.services.actual_state import ActualStateReader
from app.settings.registry import default_registry

GRANT = ApplyGrant(change_set_id=1, plan_id="plan-1")
QUOTA_2K = 2048
BAD_HASH = "plain-secret"
HASH = "{SHA512-CRYPT}$6$salt$abcdefghijklmnopqrstuvwxyz"
OTHER_HASH = "{SHA512-CRYPT}$6$salt$zyxwvutsrqponmlkjihgfedcba"
CONFIRMED = VersionResult(version="17.0.0", confirmed=True)


def _adapter(root: Path, version: VersionResult = CONFIRMED, **options: Any) -> DmsAdapterV17:
    return DmsAdapterV17(ManagedVolume(root, MANAGED_FILES), version=lambda: version, **options)


def _call(adapter: DmsAdapterV17, name: str, **parameters: Any) -> Any:
    call = OperationCall(operation=name, parameters=parameters, role=Role.ADMINISTRATOR, grant=GRANT)
    return adapter.run_operation(call)


def _ok(adapter: DmsAdapterV17, name: str, **parameters: Any) -> Any:
    result = _call(adapter, name, **parameters)
    assert result.status is OperationStatus.SUCCEEDED, result
    return result.data


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path


def test_a_mailbox_with_password_and_quota_is_written_to_the_files_and_listed(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH, quota_bytes=5 * 1024**2)
    assert (root / "postfix-accounts.cf").read_text() == f"a@example.test|{HASH}\n"
    assert (root / "dovecot-quotas.cf").read_text() == f"a@example.test:{5 * 1024**2}B\n"
    mailboxes = _ok(adapter, "list-mailboxes")
    assert [(m.address, m.quota.limit_bytes) for m in mailboxes] == [("a@example.test", 5 * 1024**2)]
    assert [d.name for d in _ok(adapter, "list-domains")] == ["example.test"]
    assert (root / ".manager.lock").exists()
    assert not list(root.glob(".mgr-*"))


def test_an_existing_mailbox_is_a_business_error_and_changes_nothing(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)
    before = (root / "postfix-accounts.cf").read_bytes()
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=OTHER_HASH)
    assert result.functional_error == "mailbox_exists"
    assert (root / "postfix-accounts.cf").read_bytes() == before


def test_a_domain_outside_the_allowed_set_is_refused(root: Path) -> None:
    adapter = _adapter(root, allowed_domains=frozenset({"example.test"}))
    result = _call(adapter, "create-mailbox", address="a@other.test", password_hash=HASH)
    assert result.functional_error == "domain_not_allowed"
    assert not (root / "postfix-accounts.cf").exists()


def test_only_a_sha512_crypt_hash_is_accepted_and_never_echoed(root: Path) -> None:
    adapter = _adapter(root)
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=BAD_HASH)
    assert result.status is OperationStatus.FAILED
    assert result.technical_error == "unexpected_response"
    assert BAD_HASH not in result.message
    assert not (root / "postfix-accounts.cf").exists()


def test_password_change_replaces_only_the_hash_and_keeps_comments_and_other_lines(root: Path) -> None:
    (root / "postfix-accounts.cf").write_text(f"# managed\nb@example.test|{HASH}\na@example.test|{HASH}|extra\n")
    adapter = _adapter(root)
    _ok(adapter, "set-mailbox-password", address="a@example.test", password_hash=OTHER_HASH)
    assert (root / "postfix-accounts.cf").read_text() == (
        f"# managed\nb@example.test|{HASH}\na@example.test|{OTHER_HASH}|extra\n"
    )
    assert _call(adapter, "set-mailbox-password", address="x@example.test", password_hash=HASH).functional_error == (
        "mailbox_not_found"
    )


def test_deleting_a_mailbox_removes_its_account_and_quota_entry(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH, quota_bytes=1024)
    _ok(adapter, "create-mailbox", address="b@example.test", password_hash=HASH, quota_bytes=2048)
    _ok(adapter, "delete-mailbox", address="a@example.test")
    assert (root / "postfix-accounts.cf").read_text() == f"b@example.test|{HASH}\n"
    assert (root / "dovecot-quotas.cf").read_text() == "b@example.test:2048B\n"
    assert _call(adapter, "delete-mailbox", address="a@example.test").functional_error == "mailbox_not_found"


def test_quota_target_is_set_changed_and_removed(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)
    _ok(adapter, "set-quota-target", address="a@example.test", limit_bytes=3 * 1024**2)
    _ok(adapter, "set-quota-target", address="a@example.test", limit_bytes=1024**2)
    assert (root / "dovecot-quotas.cf").read_text() == f"a@example.test:{1024**2}B\n"
    _ok(adapter, "set-quota-target", address="a@example.test", limit_bytes=None)
    assert (root / "dovecot-quotas.cf").read_text() == ""
    assert _call(adapter, "set-quota-target", address="x@example.test", limit_bytes=1).functional_error == (
        "mailbox_not_found"
    )


def test_alias_kinds_are_written_listed_read_back_and_deleted(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "set-alias", source="info@example.test", targets=["a@example.test", "b@example.test"])
    _ok(adapter, "set-alias", source="@example.test", kind="catch_all", targets=["a@example.test"])
    _ok(adapter, "set-alias", source=r"^sales\..*@example\.test$", kind="regex", targets=["b@example.test"])
    assert "info@example.test a@example.test,b@example.test" in (root / "postfix-virtual.cf").read_text()
    assert (root / "postfix-regexp.cf").read_text().startswith("/^sales")
    aliases = {(a.kind.value, a.source): a.targets for a in _ok(adapter, "list-aliases")}
    assert aliases[("address", "info@example.test")] == ["a@example.test", "b@example.test"]
    assert aliases[("catch_all", "@example.test")] == ["a@example.test"]
    values = adapter.read_state(["alias.info@example.test.targets"])
    assert values["alias.info@example.test.targets"].value == ["a@example.test", "b@example.test"]
    _ok(adapter, "delete-alias", source="info@example.test")
    assert _call(adapter, "delete-alias", source="info@example.test").functional_error == "alias_not_found"
    _ok(adapter, "delete-alias", source=r"^sales\..*@example\.test$", kind="regex")
    assert (root / "postfix-regexp.cf").read_text() == ""


def test_an_alias_loop_is_refused(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "set-alias", source="a@example.test", targets=["b@example.test"])
    result = _call(adapter, "set-alias", source="b@example.test", targets=["a@example.test"])
    assert result.functional_error == "alias_loop"


def test_read_state_reports_the_files_and_unknown_for_a_credential(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH, quota_bytes=QUOTA_2K)
    state = adapter.read_state(
        ["mailbox.a@example.test.exists", "mailbox.z@example.test.exists", "mailbox.a@example.test.quota"]
    )
    assert state["mailbox.a@example.test.exists"].value is True
    assert state["mailbox.z@example.test.exists"].value is False
    assert state["mailbox.a@example.test.quota"].value == QUOTA_2K
    credential = adapter.read_state(["mailbox.a@example.test.password_hash"])["mailbox.a@example.test.password_hash"]
    assert credential.state is ObservationState.UNKNOWN


def test_translation_round_trips_for_the_proven_file_settings(root: Path) -> None:
    adapter = _adapter(root)
    cases = [
        ("mailbox.a@example.test.quota", 4096),
        ("mailbox.a@example.test.exists", True),
        ("alias.info@example.test.targets", ["a@example.test", "b@example.test"]),
    ]
    for key, value in cases:
        assert adapter.from_dms(key, adapter.to_dms(key, value)).value == value
    foreign = DmsRepr(target="file:dovecot-quotas.cf", name="other@example.test", value="1B")
    assert adapter.from_dms("mailbox.a@example.test.quota", foreign).state is ObservationState.UNKNOWN


def test_a_deployment_setting_is_not_translated_into_the_volume(root: Path) -> None:
    with pytest.raises(NotTranslatableError):
        _adapter(root).to_dms("services.rspamd.enabled", True)


@pytest.mark.parametrize(
    "version",
    [
        VersionResult(version=None, confirmed=False),
        VersionResult(version="17.0.0", confirmed=False),
        VersionResult(version="16.0.0", confirmed=True),
    ],
)
def test_without_a_confirmed_supported_version_writing_is_locked_and_reading_still_works(
    root: Path, version: VersionResult
) -> None:
    (root / "postfix-accounts.cf").write_text(f"a@example.test|{HASH}\n")
    adapter = _adapter(root, version)
    result = _call(adapter, "create-mailbox", address="b@example.test", password_hash=HASH)
    assert result.status is OperationStatus.UNSUPPORTED
    assert (root / "postfix-accounts.cf").read_text() == f"a@example.test|{HASH}\n"
    assert [m.address for m in _ok(adapter, "list-mailboxes")] == ["a@example.test"]
    states = {o.capability: o.state for o in adapter.detect_capabilities()}
    assert states[Capability.MAILBOX_MANAGEMENT] is Availability.UNKNOWN


def test_operations_the_gate_did_not_prove_answer_unsupported_without_touching_the_volume(root: Path) -> None:
    adapter = _adapter(root)
    for name, parameters in [
        ("read-logs", {"category": "smtp"}),
        ("read-deployment-state", {}),
        ("read-spam-statistics", {}),
        ("read-quota-usage", {"address": "a@example.test"}),
        ("list-queue", {}),
    ]:
        assert _call(adapter, name, **parameters).status is OperationStatus.UNSUPPORTED, name
    assert list(root.iterdir()) == []
    states = {o.capability: o.state for o in adapter.detect_capabilities()}
    assert states[Capability.MAIL_QUEUE] is Availability.UNAVAILABLE
    assert states[Capability.MAILBOX_MANAGEMENT] is Availability.AVAILABLE


def test_the_adapter_is_not_simulated_and_results_carry_no_simulation_mark(root: Path) -> None:
    adapter = _adapter(root)
    assert adapter.simulated is False
    assert _call(adapter, "list-mailboxes").simulated is False


def test_an_external_edit_is_detected_by_the_fingerprint_and_not_overwritten(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)
    baseline = adapter.fingerprint()
    assert _ok(adapter, "detect-config-change", baseline_fingerprint=baseline).changed is False
    foreign = f"a@example.test|{HASH}\nevil@example.test|{HASH}\n"
    (root / "postfix-accounts.cf").write_text(foreign)
    assert _ok(adapter, "detect-config-change", baseline_fingerprint=baseline).changed is True
    result = _call(adapter, "create-mailbox", address="b@example.test", password_hash=HASH)
    assert result.status is OperationStatus.FAILED
    assert result.technical_error == "unexpected_response"
    assert (root / "postfix-accounts.cf").read_text() == foreign


def test_a_broken_file_is_reported_not_rewritten(root: Path) -> None:
    (root / "postfix-accounts.cf").write_text("not an account line\n")
    adapter = _adapter(root)
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)
    assert result.technical_error == "unexpected_response"
    assert (root / "postfix-accounts.cf").read_text() == "not an account line\n"


def test_service_status_is_unknown_without_a_probe_and_only_active_where_the_port_answers(root: Path) -> None:
    states = {s.service: s.state for s in _ok(_adapter(root), "read-service-status")}
    assert set(states.values()) == {"unknown"}
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    try:
        probe = TcpServiceProbe("127.0.0.1")
        assert probe() == {} or probe() == {"imap": "active"}
    finally:
        listener.close()
    active = _ok(_adapter(root, probe=lambda: {"imap": "active"}), "read-service-status")
    assert {s.service: s.state for s in active}["imap"] == "active"
    assert {s.service: s.state for s in active}["rspamd"] == "unknown"


def test_a_granted_write_snapshots_the_previous_content_under_the_change_set_of_its_grant(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    change_set = ChangeSetRepository(database).create("op", None)
    snapshots = ConfigSnapshotRepository(database)
    journal = ConfigSnapshotJournal(snapshots, secret_files=SECRET_FILES, keyring=keyring)
    adapter = DmsAdapterV17(ManagedVolume(root, MANAGED_FILES, journal=journal), version=lambda: CONFIRMED)
    call = OperationCall(
        operation="create-mailbox",
        parameters={"address": "a@example.test", "password_hash": HASH},
        role=Role.ADMINISTRATOR,
        grant=ApplyGrant(change_set_id=change_set, plan_id="plan-1"),
    )
    assert adapter.run_operation(call).status is OperationStatus.SUCCEEDED
    assert {row["file"] for row in snapshots.for_change_set(change_set)} >= {"postfix-accounts.cf"}


def test_the_lock_reason_is_none_for_a_confirmed_version_and_a_text_otherwise(root: Path) -> None:
    assert _adapter(root).version_lock_reason() is None
    assert _adapter(root, VersionResult(version=None, confirmed=False)).version_lock_reason()


def test_the_running_configuration_stays_not_observable_without_a_proven_path(root: Path) -> None:
    reader = ActualStateReader(_adapter(root), default_registry())
    state = reader.read_running(["services.clamav.enabled"])
    assert state.values["services.clamav.enabled"].state is ObservationState.NOT_OBSERVABLE
    assert state.complete


def test_a_bare_sha512_crypt_hash_of_the_manager_is_stored_behind_the_scheme_prefix(root: Path) -> None:
    bare = "$6$salt$" + "a" * 20
    adapter = _adapter(root)
    key = "mailbox.hash@example.test.password_hash"
    assert adapter.to_dms(key, bare).value == "{SHA512-CRYPT}" + bare
    with pytest.raises(NotTranslatableError):
        adapter.to_dms(key, "plain-text")


def test_page_reads_trigger_no_network_probe_until_a_fresh_check_is_asked_for(tmp_path: Path) -> None:

    counts = {"version": 0, "service": 0, "rspamd": 0}

    def version_probe() -> ProbeReadings:
        counts["version"] += 1
        return ProbeReadings("IMAP4rev1", "starttls,size,8bitmime")

    def service_probe() -> dict[str, str]:
        counts["service"] += 1
        return {"imap": "active"}

    class Controller:
        def statistics(self) -> Any:
            counts["rspamd"] += 1
            raise TechnicalError("interface_unreachable", "no controller in this test")

    attestation = VersionAttestation(
        Declaration("17.0.0", REVIEWED_RELEASES["17.0.0"]), version_probe, cache_seconds=3600, background=True
    )
    adapter = DmsAdapterV17(
        ManagedVolume(tmp_path, MANAGED_FILES),
        version=attestation,
        probe=CachedServiceProbe(service_probe),
        sources=V17Sources(rspamd=CachedRspamd(Controller())),
    )
    # A page's reads: capability status, tile values and lists; each may only start a background read.
    for _ in range(5):
        adapter.detect_capabilities()
        adapter.detect_version()
        _call(adapter, "list-mailboxes")
        _call(adapter, "list-domains")
        _call(adapter, "read-service-status")
        _call(adapter, "read-spam-statistics")
    time.sleep(0.2)
    background = dict(counts)
    assert background["version"] <= 1
    assert background["service"] <= 1
    assert background["rspamd"] <= 1
    adapter.refresh_version()
    assert counts["version"] == background["version"] + 1
