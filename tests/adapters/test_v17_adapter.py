#!/usr/bin/env python3
#
# tests/adapters/test_v17_adapter.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsAdapterV17 over a temporary managed volume: the proven operations, the write lock and the limits."""

from __future__ import annotations

import logging
import os
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.adapters.base import (
    ApplyGrant,
    Availability,
    DmsRepr,
    NotTranslatableError,
    OperationCall,
    OperationExecutor,
    TechnicalError,
)
from app.adapters.capability_matrix import Evidence, load_matrix
from app.adapters.contract import (
    OperationStatus,
    Role,
    ServiceObservation,
    ServiceRole,
    StartWriteState,
    VersionResult,
)
from app.adapters.stale_cache import CachedRspamd, CachedServiceProbe
from app.adapters.v17 import (
    IN_PLACE_FILES,
    MANAGED_FILES,
    SECRET_FILES,
    DmsAdapterV17,
    MailServiceProbe,
    StartProfile,
    service_probe,
)
from app.adapters.v17 import adapter as adapter_module
from app.adapters.v17.adapter import DEPLOYMENT_REASON, LOG_ACCESS_REASON
from app.adapters.v17.service_probe import ProgramProbe, ServiceCheck, combined, has_failure
from app.adapters.v17.sources import V17Sources
from app.adapters.v17.start_probe import MESSAGE_SIZE_KEY, RunningObservation
from app.adapters.v17.start_set import MANAGED_START_VARIABLES, START_VALUE_DIR
from app.adapters.version_declaration import (
    PENDING_REASON,
    REVIEWED_RELEASES,
    Declaration,
    ProbeReadings,
    VersionAttestation,
)
from app.config.inplace import ProtectedFiles
from app.config.manager import UnsafeTargetError
from app.config.volume import LockTimeoutError, ManagedInstaller, ManagedVolume
from app.config.volume_journal import ConfigSnapshotJournal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ConfigSnapshotRepository
from app.executor_link import ExecutorLink, ExecutorUnavailableError
from app.provisioning.tls import generate_self_signed
from app.schemas.capabilities import Capability
from app.schemas.domain import ObservationState
from app.security.crypto import KeyRing
from app.services.actual_state import ActualStateReader
from app.settings.registry import default_registry
from tests.executor_world import ExecutorWorld
from tests.fake_installer import attached

SECOND_ROUND = 2
GRANT = ApplyGrant(change_set_id=1, plan_id="plan-1")
QUOTA_2K = 2048
BAD_HASH = "plain-secret"
HASH = "{SHA512-CRYPT}$6$salt$abcdefghijklmnopqrstuvwxyz"
OTHER_HASH = "{SHA512-CRYPT}$6$salt$zyxwvutsrqponmlkjihgfedcba"
CONFIRMED = VersionResult(version="17.0.0", confirmed=True)
CONTROL_HASH = "{SHA512-CRYPT}$6$s$h\x07"


def _adapter(root: Path, version: VersionResult = CONFIRMED, **options: Any) -> DmsAdapterV17:
    return DmsAdapterV17(attached(ManagedVolume(root, MANAGED_FILES), root), version=lambda: version, **options)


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


class _QuotaFailingVolume(ManagedVolume):
    """Fails every write to the named files, so a quota write and the undo of the mailbox can be broken."""

    def __init__(self, *args: Any, failing: set[str], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.failing = failing

    def update(self, name: str, change: Callable[[str], str]) -> None:
        if name in self.failing:
            raise LockTimeoutError(0.1)
        super().update(name, change)


def test_a_failed_quota_write_leaves_no_mailbox_behind(root: Path) -> None:
    volume = attached(_QuotaFailingVolume(root, MANAGED_FILES, failing={"dovecot-quotas.cf"}), root)
    adapter = DmsAdapterV17(volume, version=lambda: CONFIRMED)
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=HASH, quota_bytes=1024)
    assert result.status is not OperationStatus.SUCCEEDED
    assert "a@example.test" not in (root / "postfix-accounts.cf").read_text()


def test_a_mailbox_that_stays_without_its_quota_is_reported_as_such(root: Path) -> None:
    volume = attached(_QuotaFailingVolume(root, MANAGED_FILES, failing={"dovecot-quotas.cf"}), root)
    adapter = DmsAdapterV17(volume, version=lambda: CONFIRMED)
    original = volume.update

    def update(name: str, change: Callable[[str], str]) -> None:
        # The first accounts write (the create) works; the undo of it fails like the quota write.
        if name == "postfix-accounts.cf" and (root / name).exists():
            raise LockTimeoutError(0.1)
        original(name, change)

    volume.update = update  # type: ignore[method-assign]
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=HASH, quota_bytes=1024)
    assert result.status is OperationStatus.FAILED
    assert "without its quota limit" in str(result)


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


def test_local_alias_names_without_domain_are_skipped_and_the_valid_aliases_stay_listed(
    root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    virtual = "sales destination@example.test\ninfo@example.test a@example.test\n@other.test catch@example.test\n"
    (root / "postfix-virtual.cf").write_text(virtual)
    (root / "postfix-regexp.cf").write_text("/^x@example\\.test$/ a@example.test\n")
    adapter = _adapter(root)

    assert [d.name for d in _ok(adapter, "list-domains")] == ["example.test", "other.test"]
    with caplog.at_level(logging.WARNING):
        aliases = _ok(adapter, "list-aliases")
    assert [(a.kind.value, a.source) for a in aliases] == [
        ("address", "info@example.test"),
        ("catch_all", "@other.test"),
        ("regex", "^x@example\\.test$"),
    ]
    assert "1 local alias name(s)" in caplog.text
    assert "sales" in caplog.text
    assert (root / "postfix-virtual.cf").read_text() == virtual


def test_a_file_with_only_local_alias_names_lists_no_alias(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    (root / "postfix-virtual.cf").write_text("sales destination@example.test\nsupport other@example.test\n")
    adapter = _adapter(root)

    with caplog.at_level(logging.WARNING):
        assert _ok(adapter, "list-aliases") == []
    assert "2 local alias name(s)" in caplog.text
    assert (root / "postfix-virtual.cf").read_text() == "sales destination@example.test\nsupport other@example.test\n"


def test_a_regex_alias_with_back_references_is_listed_unchanged(root: Path) -> None:
    line = r"/^user-(.*)@example\.test$/i $1@other.example,${2}@other.example"
    (root / "postfix-regexp.cf").write_text(line + "\n")
    adapter = _adapter(root)

    aliases = _ok(adapter, "list-aliases")

    assert [(a.kind.value, a.targets) for a in aliases] == [("regex", ["$1@other.example", "${2}@other.example"])]
    assert (root / "postfix-regexp.cf").read_text() == line + "\n"


def test_updating_a_regex_alias_keeps_its_flags(root: Path) -> None:
    (root / "postfix-regexp.cf").write_text("/^sales@example\\.test$/i team@example.test\n")
    adapter = _adapter(root)

    _ok(adapter, "set-alias", source="^sales@example\\.test$", kind="regex", targets=["support@example.test"])

    assert (root / "postfix-regexp.cf").read_text() == "/^sales@example\\.test$/i support@example.test\n"


def test_a_regex_pattern_with_different_flags_is_ambiguous_and_nothing_is_written(root: Path) -> None:
    content = "/^a$/i x@example.test\n/^a$/ y@example.test\n"
    (root / "postfix-regexp.cf").write_text(content)
    adapter = _adapter(root)

    results = [
        _call(adapter, "set-alias", source="^a$", kind="regex", targets=["z@example.test"]),
        _call(adapter, "delete-alias", source="^a$", kind="regex"),
        _call(adapter, "list-aliases"),
    ]
    assert [r.technical_error for r in results] == ["unexpected_response"] * 3
    assert (root / "postfix-regexp.cf").read_text() == content


def test_an_alias_loop_is_refused(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "set-alias", source="a@example.test", targets=["b@example.test"])
    result = _call(adapter, "set-alias", source="b@example.test", targets=["a@example.test"])
    assert result.functional_error == "alias_loop"


def test_a_transitive_alias_loop_is_refused_and_leaves_the_file_unchanged(root: Path) -> None:
    adapter = _adapter(root)
    _ok(adapter, "set-alias", source="b@example.test", targets=["a@example.test"])
    _ok(adapter, "set-alias", source="c@example.test", targets=["b@example.test"])
    before = adapter.read_state(["alias.a@example.test.targets"])
    result = _call(adapter, "set-alias", source="a@example.test", targets=["c@example.test"])
    assert result.functional_error == "alias_loop"
    assert adapter.read_state(["alias.a@example.test.targets"]) == before


def test_a_self_alias_is_a_loop_but_a_catch_all_never_closes_one(root: Path) -> None:
    adapter = _adapter(root)
    before = {p.name: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = _call(adapter, "set-alias", source="a@example.test", targets=["a@example.test"])
    assert result.functional_error == "alias_loop"
    assert {p.name: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before

    _ok(adapter, "set-alias", source="@example.test", kind="catch_all", targets=["b@example.test"])
    _ok(adapter, "set-alias", source="b@example.test", targets=["c@example.test"])
    aliases = {a.source: a.targets for a in _ok(adapter, "list-aliases")}
    assert aliases == {"@example.test": ["b@example.test"], "b@example.test": ["c@example.test"]}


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
def test_without_a_confirmed_supported_version_writing_is_locked_and_the_file_parsing_is_blocked(
    root: Path, version: VersionResult
) -> None:
    (root / "postfix-accounts.cf").write_text(f"a@example.test|{HASH}\n")
    adapter = _adapter(root, version)
    result = _call(adapter, "create-mailbox", address="b@example.test", password_hash=HASH)
    assert result.status is OperationStatus.UNSUPPORTED
    assert (root / "postfix-accounts.cf").read_text() == f"a@example.test|{HASH}\n"
    blocked = _call(adapter, "list-mailboxes")
    assert blocked.status is OperationStatus.FAILED
    assert blocked.data is None
    assert blocked.message == adapter.version_lock_reason()
    assert blocked.technical_error == "version_unconfirmed"
    assert blocked.technical_detail == adapter.version_lock_state()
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
    assert states[Capability.MAIL_QUEUE_READ] is Availability.UNAVAILABLE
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


SHORT = 0.4
CHECKED_AT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


@contextmanager
def _listener(serve: Callable[[socket.socket], None], tls: ssl.SSLContext | None = None) -> Iterator[int]:
    """A one-connection TCP server on a free local port; ``serve`` talks to the accepted (optionally TLS) socket."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.settimeout(5)

    def run() -> None:
        try:
            connection, _ = server.accept()
            with connection:
                connection.settimeout(5)
                serve(tls.wrap_socket(connection, server_side=True) if tls else connection)
        except OSError:
            pass

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        server.close()
        thread.join(5)


def _smtp_server(greeting: bytes, ehlo: bytes = b"250-mail\r\n250 STARTTLS\r\n") -> Callable[[socket.socket], None]:
    def serve(connection: socket.socket) -> None:
        connection.sendall(greeting)
        buffer = b""
        while b"\r\n" not in buffer:
            chunk = connection.recv(256)
            if not chunk:
                return
            buffer += chunk
        connection.sendall(ehlo)
        connection.recv(256)

    return serve


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_smtp_is_active_only_after_the_greeting_and_ehlo() -> None:
    with _listener(_smtp_server(b"220 mail ESMTP\r\n")) as port:
        assert service_probe.check_smtp("127.0.0.1", port=port, timeout=2) == ("active", "220 greeting and EHLO 250")


def test_a_refused_connection_is_proof_of_an_outage_and_an_unanswered_one_is_not() -> None:
    assert service_probe.check_submission("127.0.0.1", port=_closed_port(), timeout=1) == (
        "inactive",
        "Connection refused",
    )
    with _listener(lambda _connection: time.sleep(SHORT * 3)) as port:
        state, detail = service_probe.check_smtp("127.0.0.1", port=port, timeout=SHORT)
    assert state == "unknown"
    assert detail.startswith("No answer within")


def test_a_refusing_greeting_is_unknown_not_inactive() -> None:
    with _listener(_smtp_server(b"554 go away\r\n")) as port:
        assert service_probe.check_smtp("127.0.0.1", port=port, timeout=2) == ("unknown", "Greeting 554")


def _submission_server(context: ssl.SSLContext, *, advertise: bool) -> Callable[[socket.socket], None]:
    def serve(connection: socket.socket) -> None:
        connection.sendall(b"220 mail\r\n")
        connection.recv(256)
        connection.sendall(b"250-mail\r\n250 STARTTLS\r\n" if advertise else b"250 mail\r\n")
        if not advertise or connection.recv(256) == b"":
            return
        connection.sendall(b"220 go ahead\r\n")
        with context.wrap_socket(connection, server_side=True) as secured:
            secured.recv(256)
            secured.sendall(b"250 mail\r\n")
            secured.recv(256)

    return serve


def test_submission_needs_a_starttls_handshake(tmp_path: Path) -> None:
    context = _tls_context(tmp_path)
    with _listener(_submission_server(context, advertise=True)) as port:
        state, detail = service_probe.check_submission("127.0.0.1", port=port, timeout=3)
    assert (state, detail) == ("active", "220 greeting, EHLO 250 and STARTTLS handshake")
    with _listener(_submission_server(context, advertise=False)) as port:
        assert service_probe.check_submission("127.0.0.1", port=port, timeout=2) == (
            "unknown",
            "STARTTLS not advertised",
        )


def test_a_failing_ehlo_is_unknown() -> None:
    with _listener(_smtp_server(b"220 mail\r\n", b"502 no\r\n")) as port:
        assert service_probe.check_smtp("127.0.0.1", port=port, timeout=2) == ("unknown", "EHLO answered 502")


def _tls_context(tmp_path: Path) -> ssl.SSLContext:
    certificate, key = generate_self_signed("mail.example.test")
    (tmp_path / "cert.pem").write_bytes(certificate)
    (tmp_path / "key.pem").write_bytes(key)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    return context


def _imap_server(welcome: bytes) -> Callable[[socket.socket], None]:
    def serve(connection: socket.socket) -> None:
        connection.sendall(welcome)
        for answer in (b"* CAPABILITY IMAP4rev1\r\n", b"* BYE\r\n"):
            command = connection.recv(256)
            if not command:
                return
            connection.sendall(answer + command.split()[0] + b" OK done\r\n")

    return serve


def test_imaps_is_active_after_a_tls_session_and_an_ok_welcome(tmp_path: Path) -> None:
    with _listener(_imap_server(b"* OK [CAPABILITY IMAP4rev1] Dovecot ready.\r\n"), _tls_context(tmp_path)) as port:
        assert service_probe.check_imaps("127.0.0.1", port=port, timeout=2) == (
            "active",
            "TLS session and IMAP welcome",
        )


def test_imaps_without_a_usable_welcome_or_tls_is_unknown_and_a_closed_port_is_inactive(tmp_path: Path) -> None:
    with _listener(_imap_server(b"* NO later\r\n"), _tls_context(tmp_path)) as port:
        assert service_probe.check_imaps("127.0.0.1", port=port, timeout=2)[0] == "unknown"
    with _listener(lambda connection: connection.sendall(b"* OK plain\r\n")) as port:
        assert service_probe.check_imaps("127.0.0.1", port=port, timeout=2)[0] == "unknown"
    assert service_probe.check_imaps("127.0.0.1", port=_closed_port(), timeout=1)[0] == "inactive"


def _http_answer(status: bytes, body: bytes) -> Callable[[socket.socket], None]:
    def serve(connection: socket.socket) -> None:
        connection.recv(1024)
        head = b"HTTP/1.1 " + status + b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n"
        connection.sendall(head + body)

    return serve


def test_rspamd_is_active_on_a_pong_and_unknown_on_any_other_answer() -> None:
    with _listener(_http_answer(b"200 OK", b"pong\r\n")) as port:
        assert service_probe.check_rspamd_ping("127.0.0.1", port, timeout=2)[0] == "active"
    with _listener(_http_answer(b"200 OK", b"<html>")) as port:
        assert service_probe.check_rspamd_ping("127.0.0.1", port, timeout=2)[0] == "unknown"
    with _listener(_http_answer(b"503 Unavailable", b"")) as port:
        assert service_probe.check_rspamd_ping("127.0.0.1", port, timeout=2)[0] == "unknown"
    assert service_probe.check_rspamd_ping("127.0.0.1", _closed_port(), timeout=1)[0] == "inactive"


def _profile(root: Path, **values: str) -> StartProfile:
    (root / "start").mkdir(exist_ok=True)
    for name, value in values.items():
        (root / "start" / name).write_text(value)
    return StartProfile(root)


def test_the_start_profile_reads_switches_and_rejects_unsafe_files(root: Path) -> None:
    profile = _profile(root, ENABLE_RSPAMD="1", ENABLE_CLAMAV="0", ENABLE_AMAVIS="maybe", ENABLE_POP3="1" * 64)
    (root / "outside").write_text("1")
    (root / "start" / "ENABLE_FETCHMAIL").symlink_to(root / "outside")
    (root / "start" / "ENABLE_GETMAIL").mkdir()
    assert profile.enabled("ENABLE_RSPAMD") is True
    assert profile.enabled("ENABLE_CLAMAV") is False
    for variable in ("ENABLE_AMAVIS", "ENABLE_POP3", "ENABLE_FETCHMAIL", "ENABLE_GETMAIL", "ENABLE_MISSING"):
        assert profile.enabled(variable) is None


def test_the_mail_probe_checks_the_core_services_and_rspamd_only_when_the_profile_enables_it(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    def fake(name: str) -> Callable[..., tuple[str, str]]:
        def check(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
            called.append(name)
            return "active", name

        return check

    for name, function in {
        "smtp": "check_smtp",
        "submission": "check_submission",
        "imap": "check_imaps",
        "rspamd": "check_rspamd_ping",
    }.items():
        monkeypatch.setattr(service_probe, function, fake(name))
    probe = MailServiceProbe("h", _profile(root, ENABLE_RSPAMD="0"), rspamd=("h", 1), clock=lambda: CHECKED_AT)
    assert set(probe()) == {"smtp", "submission", "imap"}
    assert probe()["smtp"] == ServiceCheck("active", CHECKED_AT, "smtp")
    enabled = MailServiceProbe("h", _profile(root, ENABLE_RSPAMD="1"), rspamd=("h", 1))
    assert set(enabled()) == {"smtp", "submission", "imap", "rspamd"}
    switched_off = MailServiceProbe("h", _profile(root, ENABLE_RSPAMD="0", ENABLE_IMAP="0"), rspamd=("h", 1))
    assert set(switched_off()) == {"smtp", "submission", "imap"}


def test_an_unreadable_rspamd_switch_is_an_unknown_check_and_counts_as_a_failure(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for function in ("check_smtp", "check_submission", "check_imaps", "check_rspamd_ping"):
        monkeypatch.setattr(service_probe, function, lambda *_a, **_k: ("active", "ok"))
    checks = MailServiceProbe("h", _profile(root), rspamd=("h", 1), clock=lambda: CHECKED_AT)()
    assert checks["rspamd"].state == "unknown"
    assert service_probe.has_failure(checks)


def _states(adapter: DmsAdapterV17) -> dict[str, Any]:
    return {s.service: s for s in _ok(adapter, "read-service-status")}


def _profiled(root: Path, probe: Any = None, **values: str) -> DmsAdapterV17:
    return _adapter(root, probe=probe, sources=V17Sources(profile=_profile(root, **values)))


def test_service_status_without_a_probe_is_not_observable_and_never_active(root: Path) -> None:
    states = _states(_adapter(root))
    assert list(states)[:3] == ["smtp", "submission", "rspamd"]
    assert {s.state for s in states.values()} == {"unknown"}
    assert {s.observation for s in states.values()} == {ServiceObservation.NOT_OBSERVABLE}
    assert states["smtp"].role is ServiceRole.CORE
    assert states["rspamd"].role is ServiceRole.MONITORED
    assert states["opendkim"].role is ServiceRole.OTHER


def test_service_status_reports_network_and_supervisord_checks_and_not_own_programs_apart(root: Path) -> None:
    checks = {
        "smtp": ServiceCheck("active", CHECKED_AT, "220 greeting and EHLO 250"),
        "submission": ServiceCheck("inactive", CHECKED_AT, "Connection refused"),
        "imap": ServiceCheck("unknown", CHECKED_AT, "No answer within 5 s"),
        "rspamd": ServiceCheck("active", CHECKED_AT, "Ping answered"),
        "program:clamav": ServiceCheck("inactive", CHECKED_AT, "Supervisord: STOPPED"),
    }
    states = _states(_profiled(root, lambda: checks, ENABLE_RSPAMD="1", ENABLE_CLAMAV="1"))
    assert (states["smtp"].state, states["smtp"].observation) == ("active", ServiceObservation.CHECKED)
    assert states["smtp"].checked_at == CHECKED_AT
    assert (states["submission"].state, states["submission"].observation) == ("inactive", ServiceObservation.CHECKED)
    assert (states["imap"].state, states["imap"].observation) == ("unknown", ServiceObservation.UNAVAILABLE)
    assert states["rspamd"].state == "active"
    # A stopped program is an observed state, whatever its ENABLE_* file says.
    assert (states["clamav"].state, states["clamav"].observation) == ("inactive", ServiceObservation.CHECKED)
    assert states["clamav"].detail == "Supervisord: STOPPED"
    assert (states["opendkim"].state, states["opendkim"].observation) == ("unknown", ServiceObservation.UNAVAILABLE)
    assert states["pop3"].observation is ServiceObservation.NOT_OBSERVABLE
    assert states["pop3"].state == "unknown"


def test_a_service_before_its_first_check_is_unavailable_and_says_so(root: Path) -> None:
    states = _states(_profiled(root, CachedServiceProbe(dict), ENABLE_RSPAMD="1"))
    assert states["smtp"].observation is ServiceObservation.UNAVAILABLE
    assert states["smtp"].detail == "No check has run yet"
    assert states["smtp"].checked_at is None
    assert states["opendkim"].observation is ServiceObservation.UNAVAILABLE
    assert states["pop3"].observation is ServiceObservation.NOT_OBSERVABLE


def test_a_failing_probe_after_a_success_is_unavailable_not_the_older_active(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes: list[Any] = [{"smtp": ServiceCheck("active", CHECKED_AT, "ok")}, OSError("probe broke")]

    def load() -> Any:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    probe = CachedServiceProbe(load, ttl=3600)
    now = _fake_clock(monkeypatch)
    adapter = _profiled(root, probe)
    probe.refresh()
    assert _states(adapter)["smtp"].state == "active"
    with pytest.raises(OSError, match="probe broke"):
        probe.refresh()
    now[0] += 6
    failed = _states(adapter)["smtp"]
    assert (failed.state, failed.observation) == ("unknown", ServiceObservation.UNAVAILABLE)
    assert failed.detail == "The service check could not run"


def _fake_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [100.0]
    monkeypatch.setattr(adapter_module, "_clock", lambda: now[0])
    return now


def test_two_service_reads_within_five_seconds_ask_the_probe_once(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    now = _fake_clock(monkeypatch)

    def probe() -> dict[str, ServiceCheck]:
        calls.append(1)
        return _program_checks(clamav="RUNNING")

    adapter = _profiled(root, probe, ENABLE_CLAMAV="1")
    _states(adapter)
    now[0] += 4.9
    assert _states(adapter)["clamav"].state == "active"
    assert len(calls) == 1
    now[0] += 0.2
    _states(adapter)
    assert len(calls) == SECOND_ROUND


def test_a_failed_service_read_is_not_kept_and_is_retried_on_the_next_call(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_clock(monkeypatch)
    answers: list[Any] = [OSError("probe broke"), _program_checks(), _program_checks(clamav="RUNNING")]

    def probe() -> Any:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    adapter = _profiled(root, probe, ENABLE_CLAMAV="1")
    assert _states(adapter)["clamav"].observation is ServiceObservation.UNAVAILABLE
    assert _states(adapter)["clamav"].observation is ServiceObservation.UNAVAILABLE  # Supervisord answer missing
    assert _states(adapter)["clamav"].state == "active"
    assert not answers


def _program_checks(**states: str) -> dict[str, ServiceCheck]:
    return dict(ProgramProbe(lambda: states, clock=lambda: CHECKED_AT)())


@pytest.mark.parametrize(
    ("reported", "state", "observation", "detail"),
    [
        ("RUNNING", "active", ServiceObservation.CHECKED, "Supervisord: RUNNING"),
        ("STOPPED", "inactive", ServiceObservation.CHECKED, "Supervisord: STOPPED"),
        ("EXITED", "inactive", ServiceObservation.CHECKED, "Supervisord: EXITED"),
        ("FATAL", "inactive", ServiceObservation.CHECKED, "Supervisord: FATAL (failed)"),
        ("BACKOFF", "inactive", ServiceObservation.CHECKED, "Supervisord: BACKOFF (failed)"),
        ("STARTING", "unknown", ServiceObservation.UNAVAILABLE, "Supervisord: STARTING"),
    ],
)
def test_a_program_service_takes_its_state_from_supervisord(
    root: Path, reported: str, state: str, observation: ServiceObservation, detail: str
) -> None:
    checks = _program_checks(clamav=reported, postgrey="RUNNING", postsrsd=reported)
    # The start value file says the opposite: the observed program state wins.
    states = _states(_profiled(root, lambda: checks, ENABLE_CLAMAV="0" if reported == "RUNNING" else "1"))
    assert (states["clamav"].state, states["clamav"].observation, states["clamav"].detail) == (
        state,
        observation,
        detail,
    )
    assert states["clamav"].checked_at == CHECKED_AT
    assert (states["postgrey"].state, states["postgrey"].observation) == ("active", ServiceObservation.CHECKED)
    assert (states["srs"].state, states["srs"].observation, states["srs"].detail) == (state, observation, detail)
    assert states["srs"].checked_at == CHECKED_AT
    assert states["srs"].role is ServiceRole.OTHER


def test_every_mapped_program_has_its_own_state(root: Path) -> None:
    names = ("opendkim", "opendmarc", "amavis", "postgrey", "clamav", "fail2ban", "fetchmail", "getmail")
    states = _states(_adapter(root, probe=lambda: _program_checks(**dict.fromkeys(names, "RUNNING"))))
    assert {name: states[name].state for name in names} == dict.fromkeys(names, "active")


def test_an_unreadable_supervisord_answer_makes_every_program_service_unavailable(root: Path) -> None:
    def unreachable() -> dict[str, str]:
        message = "the privileged executor is not reachable"
        raise ExecutorUnavailableError(message)

    states = _states(_adapter(root, probe=ProgramProbe(unreachable, clock=lambda: CHECKED_AT)))
    for name in ("clamav", "postgrey", "opendkim", "fetchmail", "srs"):
        assert (states[name].state, states[name].observation) == ("unknown", ServiceObservation.UNAVAILABLE), name
        assert states[name].detail == "No Supervisord answer"


def test_a_program_missing_from_the_answer_is_unavailable_not_stopped(root: Path) -> None:
    states = _states(_adapter(root, probe=lambda: _program_checks(clamav="RUNNING")))
    assert states["clamav"].state == "active"
    assert states["postgrey"].observation is ServiceObservation.UNAVAILABLE
    assert states["srs"].observation is ServiceObservation.UNAVAILABLE


@pytest.mark.parametrize(
    ("name", "parent"),
    [("spamassassin", "amavis"), ("policyd_spf", "postfix")],
)
def test_a_service_without_a_program_of_its_own_is_not_observable_and_names_its_parent(
    root: Path, name: str, parent: str
) -> None:
    every_program = _program_checks(**dict.fromkeys(("dovecot", "amavis", "postfix", "clamav"), "RUNNING"))
    for probe in (None, lambda: every_program):
        state = _states(_adapter(root, probe=probe))[name]
        assert (state.state, state.observation) == ("unknown", ServiceObservation.NOT_OBSERVABLE)
        assert parent in (state.detail or "")


@pytest.mark.parametrize("name", ["pop3", "managesieve"])
def test_an_optional_listener_is_observed_and_a_refused_one_is_no_failed_round(root: Path, name: str) -> None:
    refused = {name: ServiceCheck("inactive", CHECKED_AT, "Connection refused")}
    state = _states(_adapter(root, probe=lambda: refused))[name]
    assert (state.state, state.observation) == ("inactive", ServiceObservation.CHECKED)
    assert not has_failure(refused)
    assert has_failure({name: ServiceCheck("unknown", CHECKED_AT, "Timed out")})


def test_rspamd_without_a_network_check_takes_the_supervisord_state(root: Path) -> None:
    states = _states(_adapter(root, probe=lambda: _program_checks(rspamd="STOPPED")))
    assert (states["rspamd"].state, states["rspamd"].observation) == ("inactive", ServiceObservation.CHECKED)
    ping = {"rspamd": ServiceCheck("active", CHECKED_AT, "Ping answered"), **_program_checks(rspamd="STOPPED")}
    assert _states(_adapter(root, probe=lambda: ping))["rspamd"].detail == "Ping answered"


def test_a_stopped_program_is_no_failed_round_but_an_unsettled_answer_is() -> None:
    settled = dict.fromkeys(
        ("rspamd", "opendkim", "opendmarc", "amavis", "postgrey", "getmail", "fetchmail", "postsrsd"), "RUNNING"
    )
    assert not has_failure(_program_checks(clamav="STOPPED", fail2ban="FATAL", **settled))
    assert has_failure(_program_checks(clamav="STARTING", fail2ban="FATAL", **settled))
    assert has_failure(_program_checks(clamav="RUNNING"))
    assert has_failure({"smtp": ServiceCheck("inactive", CHECKED_AT, "Connection refused")})


def test_the_combined_probe_merges_the_rounds_of_its_probes() -> None:
    one = {"smtp": ServiceCheck("active", CHECKED_AT, "ok")}
    two = {"program:clamav": ServiceCheck("active", CHECKED_AT, "ok")}
    assert set(combined(lambda: one, lambda: two)()) == {"smtp", "program:clamav"}


def test_only_unimplemented_capabilities_are_unsupported_whatever_the_sources_are(root: Path) -> None:
    expected = {
        Capability.QUOTA_USAGE,
        Capability.SPAM_TRAINING,
        Capability.MAIL_QUEUE_WRITE,
        Capability.RSPAMD,
        Capability.DEPLOYMENT_STATE_READ,
    }
    assert Capability.LOG_ACCESS not in expected
    assert _adapter(root).unsupported_capabilities() == expected
    wired = _adapter(root, sources=V17Sources(rspamd=object(), logs=object(), queue=object()))  # type: ignore[arg-type]
    assert wired.unsupported_capabilities() == expected
    assert Capability.SPAM_STATISTICS not in expected


@pytest.mark.parametrize("readable", [True, False])
def test_log_access_follows_the_readability_of_mail_log_at_runtime(root: Path, *, readable: bool) -> None:
    # A readable mail.log is proven access; DMS 17 can make it root:root 0640, which only then refuses with the reason.
    class Source:
        def readable(self) -> bool:
            return readable

    adapter = _adapter(root, sources=V17Sources(logs=Source()))  # type: ignore[arg-type]
    states = {o.capability: o.state for o in adapter.detect_capabilities()}
    assert states[Capability.LOG_ACCESS] is (Availability.AVAILABLE if readable else Availability.UNAVAILABLE)
    assert adapter.unsupported_reasons()[Capability.LOG_ACCESS] == LOG_ACCESS_REASON
    assert adapter.unreadable_reasons() == ({} if readable else {Capability.LOG_ACCESS: LOG_ACCESS_REASON})
    if not readable:
        for name, parameters in (("read-logs", {"category": "smtp"}), ("read-log-tail", {"category": "smtp"})):
            result = _call(adapter, name, **parameters)
            assert (result.status, result.message) == (OperationStatus.UNSUPPORTED, LOG_ACCESS_REASON), name


def test_the_capability_matrix_states_the_same_reason_for_log_access() -> None:
    matrix = load_matrix()
    entry = next(f for f in matrix.functions if f.id is Capability.LOG_ACCESS)
    assert entry.evidence is Evidence.UNVERIFIED
    assert any(LOG_ACCESS_REASON in text for text in entry.restrictions)


def test_a_granted_write_snapshots_the_previous_content_under_the_change_set_of_its_grant(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    change_set = ChangeSetRepository(database).create("op", None)
    snapshots = ConfigSnapshotRepository(database)
    journal = ConfigSnapshotJournal(snapshots, secret_files=SECRET_FILES, keyring=keyring)
    adapter = DmsAdapterV17(
        attached(ManagedVolume(root, MANAGED_FILES, journal=journal), root), version=lambda: CONFIRMED
    )
    call = OperationCall(
        operation="create-mailbox",
        parameters={"address": "a@example.test", "password_hash": HASH},
        role=Role.ADMINISTRATOR,
        grant=ApplyGrant(change_set_id=change_set, plan_id="plan-1"),
    )
    assert adapter.run_operation(call).status is OperationStatus.SUCCEEDED
    assert {row["file"] for row in snapshots.for_change_set(change_set)} >= {"postfix-accounts.cf"}


class _RecordingJournal:
    """Remembers which change set every journaled write was filed under."""

    def __init__(self) -> None:
        self.records: set[tuple[int, str]] = set()

    def last_known(self, _name: str) -> str | None:
        return None

    def last_change_set(self, _name: str) -> int | None:
        return None

    def record_before(self, change_set_id: int, name: str, _content: bytes | None) -> None:
        self.records.add((change_set_id, name))

    def record_after(self, change_set_id: int, name: str, _digest: str) -> None:
        self.records.add((change_set_id, name))


class _OverlappingVolume(ManagedVolume):
    """Holds the first quota write of apply A back until apply B is running, then reports its end."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.late_write_ended = threading.Event()
        self._release_late_write = threading.Event()
        self._held = False

    def update(self, name: str, change: Callable[[str], str]) -> None:
        if name == "dovecot-quotas.cf":
            self._held = True
            assert self._release_late_write.wait(10)
            try:
                super().update(name, change)
            finally:
                self.late_write_ended.set()
        else:
            if self._held:
                self._release_late_write.set()
                assert self.late_write_ended.wait(10)
            super().update(name, change)


def test_a_handler_that_outlives_its_timeout_cannot_write_under_the_change_set_of_a_later_apply(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = OperationExecutor.__init__
    # Only the first call must time out; the later apply gets a budget a loaded CI runner cannot exceed.
    budget = [0.3]

    def short_timeout(self: OperationExecutor, handlers: Any, **options: Any) -> None:
        original(self, handlers, **{**options, "timeout_for": lambda _definition: budget[0]})

    monkeypatch.setattr(OperationExecutor, "__init__", short_timeout)
    journal = _RecordingJournal()
    volume = attached(_OverlappingVolume(root, MANAGED_FILES, journal=journal), root)
    adapter = DmsAdapterV17(volume, version=lambda: CONFIRMED)

    def create(address: str, change_set: int, quota: int | None) -> OperationCall:
        return OperationCall(
            operation="create-mailbox",
            parameters={"address": address, "password_hash": HASH, "quota_bytes": quota},
            role=Role.ADMINISTRATOR,
            grant=ApplyGrant(change_set_id=change_set, plan_id=f"plan-{change_set}"),
        )

    first = adapter.run_operation(create("a@example.test", 100, QUOTA_2K))
    assert first.status is OperationStatus.TIMED_OUT
    budget[0] = 10.0
    second = adapter.run_operation(create("b@example.test", 101, None))
    assert second.status is OperationStatus.SUCCEEDED
    assert volume.late_write_ended.wait(10)
    assert journal.records == {(100, "postfix-accounts.cf"), (101, "postfix-accounts.cf")}
    assert not (root / "dovecot-quotas.cf").exists()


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


def test_writing_stays_locked_until_the_background_version_check_confirmed_the_declaration(tmp_path: Path) -> None:
    release = threading.Event()

    def version_probe() -> ProbeReadings:
        release.wait(5)
        return ProbeReadings("IMAP4rev1", "starttls,size,8bitmime")

    attestation = VersionAttestation(
        Declaration("17.0.0", REVIEWED_RELEASES["17.0.0"]), version_probe, cache_seconds=3600, background=True
    )
    adapter = DmsAdapterV17(attached(ManagedVolume(tmp_path, MANAGED_FILES), tmp_path), version=attestation)
    pending = _call(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)
    assert pending.status is OperationStatus.UNSUPPORTED
    assert adapter.version_lock_reason() == PENDING_REASON
    assert not (tmp_path / "postfix-accounts.cf").exists()
    release.set()
    adapter.refresh_version()
    assert adapter.version_lock_reason() is None
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)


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
        attached(ManagedVolume(tmp_path, MANAGED_FILES), tmp_path),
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
    # Measurement window: lets any wrongly started background probe finish before counting.
    time.sleep(0.2)
    background = dict(counts)
    assert background["version"] <= 1
    assert background["service"] <= 1
    assert background["rspamd"] <= 1
    adapter.refresh_version()
    assert counts["version"] == background["version"] + 1


MESSAGE = "mail.message_size_limit"
MAILBOX = "mail.mailbox_size_limit"
GREYLIST = "spam.greylisting.enabled"
START_FILES = tuple(f"{START_VALUE_DIR}/{name}" for name in MANAGED_START_VARIABLES)


class _FailingVolume(ManagedVolume):
    """Fails the update of one file, with ``error`` and after leaving ``foreign`` text behind if given.

    ``restore_fails`` also keeps the compensation from working.
    """

    def __init__(
        self,
        *args: Any,
        fail_on: str,
        restore_fails: bool = False,
        error: Exception | None = None,
        foreign: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._fail_on = fail_on
        self._restore_fails = restore_fails
        self._error = error or OSError(5, "disk error")
        self._foreign = foreign

    def update(self, name: str, change: Callable[[str], str]) -> None:
        if name == self._fail_on:
            if self._foreign is not None:
                super().update(name, lambda _current: self._foreign or "")
            raise self._error
        super().update(name, change)

    def restore(self, change_set_id: int, names: Any) -> list[str]:
        if self._restore_fails:
            raise OSError(5, "disk error")
        return super().restore(change_set_id, names)


def _start_adapter(
    root: Path, database: Database, keyring: KeyRing, volume_class: type[ManagedVolume] = ManagedVolume, **options: Any
) -> DmsAdapterV17:
    (root / START_VALUE_DIR).mkdir(mode=0o755)
    journal = ConfigSnapshotJournal(ConfigSnapshotRepository(database), secret_files=SECRET_FILES, keyring=keyring)
    volume_options = {
        key: options.pop(key) for key in ("fail_on", "restore_fails", "error", "foreign") if key in options
    }
    volume = attached(volume_class(root, (*MANAGED_FILES, *START_FILES), journal=journal, **volume_options), root)
    return DmsAdapterV17(volume, version=lambda: CONFIRMED, **options)


def _put_start_file(root: Path, name: str, text: str) -> None:
    path = root / "start" / name
    path.write_text(text)
    path.chmod(0o644)


def _start_call(adapter: DmsAdapterV17, database: Database, name: str, **parameters: Any) -> Any:
    change_set = ChangeSetRepository(database).create("op", None)
    grant = ApplyGrant(change_set_id=change_set, plan_id="plan-1")
    return adapter.run_operation(
        OperationCall(operation=name, parameters=parameters, role=Role.ADMINISTRATOR, grant=grant)
    )


def _write(adapter: DmsAdapterV17, database: Database, settings: dict[str, Any], before: dict[str, Any]) -> Any:
    order = list(settings)
    return _start_call(
        adapter, database, "write-start-settings", settings=settings, expected_before=before, order=order
    )


def test_start_settings_are_written_read_and_reset_through_their_value_files(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(root, database, keyring)
    written = _write(adapter, database, {MESSAGE: 5_000_000, GREYLIST: True}, {MESSAGE: None, GREYLIST: None})
    assert written.status is OperationStatus.SUCCEEDED
    assert (written.data.state, written.data.written, written.data.removed) == (
        StartWriteState.APPLIED,
        [MESSAGE, GREYLIST],
        [],
    )
    assert (root / "start/POSTFIX_MESSAGE_SIZE_LIMIT").read_text() == "5000000"
    assert (root / "start/RSPAMD_GREYLISTING").read_text() == "1"
    _put_start_file(root, "POSTFIX_MAILBOX_SIZE_LIMIT", "abc")
    readings = _ok(adapter, "read-start-settings", keys=[MESSAGE, GREYLIST, MAILBOX, "mailbox.a@example.test.quota"])
    assert [(r.key, r.state, r.value, r.value_source, r.error) for r in readings] == [
        (MESSAGE, "known", 5_000_000, "user_override", None),
        (GREYLIST, "known", True, "user_override", None),
        (MAILBOX, "unknown", None, None, "invalid_value_file"),
        ("mailbox.a@example.test.quota", "unknown", None, None, "setting_not_managed"),
    ]
    reset = _write(adapter, database, {GREYLIST: {"reset": True}}, {GREYLIST: "1"})
    assert (reset.data.state, reset.data.removed) == (StartWriteState.APPLIED, [GREYLIST])
    assert not (root / "start/RSPAMD_GREYLISTING").exists()
    never_set = _ok(adapter, "read-start-settings", keys=[GREYLIST])[0]
    assert (never_set.state, never_set.value, never_set.value_source) == ("known", None, "never_set")


def test_a_start_write_refuses_a_changed_base_and_invalid_input_without_writing(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(root, database, keyring)
    _put_start_file(root, "RSPAMD_GREYLISTING", "1")
    changed = _write(adapter, database, {MESSAGE: 5_000_000, GREYLIST: False}, {MESSAGE: None, GREYLIST: "0"})
    assert (changed.status, changed.functional_error) == (OperationStatus.FAILED, "external_change")
    assert changed.data.state is StartWriteState.UNCHANGED
    invalid = _write(adapter, database, {MESSAGE: -1}, {MESSAGE: None})
    assert invalid.functional_error == "invalid_value"
    unmanaged = _write(adapter, database, {"services.rspamd.enabled": True}, {"services.rspamd.enabled": None})
    assert unmanaged.functional_error == "setting_not_managed"
    assert not (root / "start/POSTFIX_MESSAGE_SIZE_LIMIT").exists()
    assert (root / "start/RSPAMD_GREYLISTING").read_text() == "1"


@pytest.mark.parametrize(
    ("restore_fails", "state"), [(False, StartWriteState.ROLLED_BACK), (True, StartWriteState.RESIDUAL)]
)
def test_a_failed_start_write_restores_in_reverse_and_reports_the_state_read_back(
    root: Path, database: Database, keyring: KeyRing, restore_fails: bool, state: StartWriteState
) -> None:
    adapter = _start_adapter(
        root, database, keyring, _FailingVolume, fail_on="start/RSPAMD_GREYLISTING", restore_fails=restore_fails
    )
    result = _write(adapter, database, {MESSAGE: 5_000_000, GREYLIST: True}, {MESSAGE: None, GREYLIST: None})
    assert (result.status, result.technical_error) == (OperationStatus.FAILED, "unexpected_response")
    assert result.data.state is state
    assert result.data.written == [MESSAGE]
    expected = (
        {"rolled_back": [MESSAGE], "residual": []} if not restore_fails else {"rolled_back": [], "residual": [MESSAGE]}
    )
    assert (result.data.rolled_back, result.data.residual) == (expected["rolled_back"], expected["residual"])
    assert (root / "start/POSTFIX_MESSAGE_SIZE_LIMIT").exists() is restore_fails
    assert not (root / "start/RSPAMD_GREYLISTING").exists()


def test_running_settings_come_from_the_ehlo_reader_and_are_otherwise_not_observable(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    now = datetime.now(UTC)
    observation = RunningObservation(MESSAGE_SIZE_KEY, "known", 5_000_000, now, now, "ehlo_size")
    adapter = _start_adapter(root, database, keyring, sources=V17Sources(running=lambda: observation))
    readings = {r.key: r for r in _ok(adapter, "read-running-settings", keys=[MESSAGE, MAILBOX])}
    assert (readings[MESSAGE].state, readings[MESSAGE].value, readings[MESSAGE].source) == (
        "known",
        5_000_000,
        "ehlo_size",
    )
    assert readings[MESSAGE].covers
    assert (readings[MAILBOX].state, readings[MAILBOX].value) == ("not_observable", None)
    unwired = _adapter(root)
    assert _ok(unwired, "read-running-settings", keys=[MESSAGE])[0].state == "not_observable"


def test_start_settings_translate_to_a_value_file_and_back_and_stay_locked_without_a_confirmed_version(
    root: Path,
) -> None:
    adapter = _adapter(root)
    for key, value, name in [
        (MESSAGE, 5_000_000, "POSTFIX_MESSAGE_SIZE_LIMIT"),
        (GREYLIST, True, "RSPAMD_GREYLISTING"),
    ]:
        representation = adapter.to_dms(key, value)
        assert (representation.target, representation.name) == ("file:start", name)
        assert adapter.from_dms(key, representation).value == value
    foreign = DmsRepr(target="file:start", name="RSPAMD_LEARN", value="1")
    assert adapter.from_dms(GREYLIST, foreign).state is ObservationState.UNKNOWN
    assert adapter.from_dms(MESSAGE, adapter.to_dms(MESSAGE, 1).model_copy(update={"value": "007"})).state is (
        ObservationState.UNKNOWN
    )
    assert {o.capability: o.state for o in adapter.detect_capabilities()}[Capability.START_SETTINGS] is (
        Availability.AVAILABLE
    )
    locked = _adapter(root, VersionResult(version="17.0.0", confirmed=False))
    assert {o.capability: o.state for o in locked.detect_capabilities()}[Capability.START_SETTINGS] is (
        Availability.UNKNOWN
    )
    params = {"settings": {GREYLIST: True}, "expected_before": {GREYLIST: None}, "order": [GREYLIST]}
    assert _call(locked, "write-start-settings", **params).status is OperationStatus.UNSUPPORTED
    assert _call(locked, "read-start-settings", keys=[GREYLIST]).technical_error == "version_unconfirmed"


def test_a_failed_start_write_puts_a_stored_value_back_and_removes_a_value_that_was_missing(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(root, database, keyring, _FailingVolume, fail_on="start/RSPAMD_GREYLISTING")
    _put_start_file(root, "POSTFIX_MAILBOX_SIZE_LIMIT", "1000000")
    settings = {MESSAGE: 5_000_000, MAILBOX: 6_000_000, GREYLIST: True}
    result = _write(adapter, database, settings, {MESSAGE: None, MAILBOX: "1000000", GREYLIST: None})
    assert result.technical_error == "unexpected_response"
    assert (result.data.state, result.data.rolled_back, result.data.residual) == (
        StartWriteState.ROLLED_BACK,
        [MESSAGE, MAILBOX],
        [],
    )
    assert not (root / "start/POSTFIX_MESSAGE_SIZE_LIMIT").exists()
    assert (root / "start/POSTFIX_MAILBOX_SIZE_LIMIT").read_text() == "1000000"


def test_a_failed_start_write_that_leaves_foreign_text_is_unclear_when_it_cannot_be_restored(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(
        root, database, keyring, _FailingVolume, fail_on="start/RSPAMD_GREYLISTING", restore_fails=True, foreign="7"
    )
    result = _write(adapter, database, {MESSAGE: 5_000_000, GREYLIST: True}, {MESSAGE: None, GREYLIST: None})
    assert (result.status, result.technical_error) == (OperationStatus.FAILED, "unexpected_response")
    assert (result.data.state, result.data.residual, result.data.unclear) == (
        StartWriteState.UNCLEAR,
        [MESSAGE],
        [GREYLIST],
    )
    assert (root / "start/RSPAMD_GREYLISTING").read_text() == "7"


def test_a_start_target_that_becomes_unsafe_during_the_write_is_reported_with_the_state_read_back(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(
        root,
        database,
        keyring,
        _FailingVolume,
        fail_on="start/RSPAMD_GREYLISTING",
        error=UnsafeTargetError("start/RSPAMD_GREYLISTING is a symlink"),
    )
    result = _write(adapter, database, {MESSAGE: 5_000_000, GREYLIST: True}, {MESSAGE: None, GREYLIST: None})
    assert (result.status, result.functional_error) == (OperationStatus.FAILED, "unsafe_target")
    assert (result.data.state, result.data.rolled_back) == (StartWriteState.ROLLED_BACK, [MESSAGE])
    assert not (root / "start/POSTFIX_MESSAGE_SIZE_LIMIT").exists()


def test_an_unsafe_or_unreadable_start_file_is_unknown_and_refuses_a_write_before_any_change(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(root, database, keyring)
    (root / "outside").write_text("1")
    (root / "start/RSPAMD_GREYLISTING").symlink_to(root / "outside")
    _put_start_file(root, "RSPAMD_LEARN", "")
    (root / "start/POSTFIX_MAILBOX_SIZE_LIMIT").write_bytes(b"\xff\xfe")
    (root / "start/POSTFIX_MAILBOX_SIZE_LIMIT").chmod(0o644)
    _put_start_file(root, "POSTFIX_MESSAGE_SIZE_LIMIT", "007")
    readings = _ok(adapter, "read-start-settings", keys=[GREYLIST, "spam.learning.auto.enabled", MAILBOX, MESSAGE])
    assert [(r.state, r.value, r.error) for r in readings] == [
        ("unknown", None, "unsafe_target"),
        ("unknown", None, "invalid_value_file"),
        ("unknown", None, "invalid_value_file"),
        ("unknown", None, "invalid_value_file"),
    ]
    refused = _write(adapter, database, {GREYLIST: True}, {GREYLIST: None})
    assert (refused.functional_error, refused.data.state) == ("unsafe_target", StartWriteState.UNCHANGED)


def test_restoring_start_settings_puts_back_what_the_apply_wrote_and_leaves_a_foreign_change(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(root, database, keyring)
    grant = ApplyGrant(change_set_id=ChangeSetRepository(database).create("op", None), plan_id="plan-1")

    def call(name: str, **parameters: Any) -> Any:
        return adapter.run_operation(
            OperationCall(operation=name, parameters=parameters, role=Role.ADMINISTRATOR, grant=grant)
        )

    settings = {MESSAGE: 5_000_000, GREYLIST: True}
    written = call(
        "write-start-settings", settings=settings, expected_before={MESSAGE: None, GREYLIST: None}, order=list(settings)
    )
    assert written.status is OperationStatus.SUCCEEDED
    (root / "start/RSPAMD_GREYLISTING").write_text("0")
    restored = call("restore-start-settings", keys=[MESSAGE, GREYLIST])
    assert (restored.status, restored.functional_error) == (OperationStatus.FAILED, "external_change")
    assert (restored.data.state, restored.data.rolled_back, restored.data.unclear) == (
        StartWriteState.UNCLEAR,
        [MESSAGE],
        [GREYLIST],
    )
    assert not (root / "start/POSTFIX_MESSAGE_SIZE_LIMIT").exists()
    assert (root / "start/RSPAMD_GREYLISTING").read_text() == "0"
    assert call("restore-start-settings", keys=["services.rspamd.enabled"]).functional_error == "setting_not_managed"


def test_a_fixed_service_switch_reads_from_the_value_file_the_wizard_wrote_and_cannot_be_written(
    root: Path, database: Database, keyring: KeyRing
) -> None:
    adapter = _start_adapter(root, database, keyring, sources=V17Sources(profile=StartProfile(root)))
    rspamd, fetchmail = "services.rspamd.enabled", "services.fetchmail.enabled"
    assert [(r.state, r.error) for r in _ok(adapter, "read-start-settings", keys=[rspamd, fetchmail])] == [
        ("unknown", "value_file_unavailable"),
        ("unknown", "value_file_unavailable"),
    ]
    _put_start_file(root, "ENABLE_RSPAMD", "1")
    _put_start_file(root, "ENABLE_FETCHMAIL", "yes")
    first, second = _ok(adapter, "read-start-settings", keys=[rspamd, fetchmail])
    assert (first.state, first.value, first.value_source) == ("known", True, "profile_fixed")
    assert (second.state, second.error) == ("unknown", "value_file_unavailable")
    refused = _write(adapter, database, {rspamd: False}, {rspamd: "1"})
    assert refused.functional_error == "setting_not_managed"
    assert (root / "start/ENABLE_RSPAMD").read_text() == "1"


def test_the_deployment_state_read_is_not_feasible_in_the_matrix_and_the_adapter(root: Path) -> None:
    capability = Capability.DEPLOYMENT_STATE_READ
    entry = next(f for f in load_matrix().functions if f.id is capability)
    assert entry.evidence is Evidence.NOT_FEASIBLE
    assert any(DEPLOYMENT_REASON in text for text in entry.restrictions)
    adapter = _adapter(root)
    assert adapter.unsupported_reasons()[capability] == DEPLOYMENT_REASON
    assert capability in adapter.unsupported_capabilities()
    assert _call(adapter, "read-deployment-state").status is OperationStatus.UNSUPPORTED


@pytest.mark.parametrize(
    ("file_name", "seed", "operation", "parameters"),
    [
        (
            "postfix-virtual.cf",
            "a@example.test b@example.test",
            "set-alias",
            {"source": "a@example.test", "targets": ["c@example.test"]},
        ),
        (
            "postfix-virtual.cf",
            "a@example.test b@example.test\nz@example.test y@example.test",
            "delete-alias",
            {"source": "a@example.test"},
        ),
        (
            "postfix-regexp.cf",
            "/^a.*@example\\.test$/ b@example.test",
            "set-alias",
            {"source": "^c.*@example\\.test$", "kind": "regex", "targets": ["b@example.test"]},
        ),
        (
            "postfix-accounts.cf",
            f"a@example.test|{HASH}\nb@example.test|{HASH}",
            "set-mailbox-password",
            {"address": "a@example.test", "password_hash": OTHER_HASH},
        ),
    ],
)
def test_an_edited_alias_file_always_ends_with_a_final_newline(
    root: Path, file_name: str, seed: str, operation: str, parameters: dict[str, Any]
) -> None:
    (root / file_name).write_text(seed)
    adapter = _adapter(root)
    _ok(adapter, operation, **parameters)
    assert (root / file_name).read_text().endswith("\n")


def test_an_edited_quota_file_ends_with_a_final_newline(root: Path) -> None:
    (root / "postfix-accounts.cf").write_text(f"a@example.test|{HASH}\n")
    (root / "dovecot-quotas.cf").write_text("a@example.test:1024B")
    _ok(_adapter(root), "set-quota-target", address="a@example.test", limit_bytes=2048)
    assert (root / "dovecot-quotas.cf").read_text() == "a@example.test:2048B\n"


def _executor_adapter(world: Any, link: Any = None) -> DmsAdapterV17:
    managed = world.paths.managed_dir
    (managed / "postfix-accounts.cf").write_text("")
    (managed / "dovecot-quotas.cf").write_text("")
    volume = ManagedVolume(
        managed,
        MANAGED_FILES,
        in_place=ProtectedFiles(IN_PLACE_FILES, os.geteuid()),
    )
    volume.install_through(ManagedInstaller.from_link(link or world.link, MANAGED_FILES))
    return DmsAdapterV17(volume, version=lambda: CONFIRMED)


@pytest.fixture
def executor_world(tmp_path: Path) -> Any:
    world = ExecutorWorld(tmp_path / "world")
    world.serve()
    yield world
    world.stop()


def test_a_mailbox_with_a_quota_is_installed_by_the_executor(executor_world: Any) -> None:
    adapter = _executor_adapter(executor_world)
    _ok(adapter, "create-mailbox", address="a@example.test", password_hash=HASH, quota_bytes=2048)
    managed = executor_world.paths.managed_dir
    assert (managed / "postfix-accounts.cf").read_text() == f"a@example.test|{HASH}\n"
    assert (managed / "dovecot-quotas.cf").read_text() == "a@example.test:2048B\n"


def test_a_refusal_of_the_executor_fails_the_operation_with_its_message(executor_world: Any) -> None:
    adapter = _executor_adapter(executor_world)
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=CONTROL_HASH)
    assert result.status is OperationStatus.FAILED
    assert "postfix-accounts.cf:1" in str(result)
    assert (executor_world.paths.managed_dir / "postfix-accounts.cf").read_text() == ""


def test_an_unreachable_executor_fails_the_operation_without_a_direct_write(
    executor_world: Any, tmp_path: Path
) -> None:
    gone = ExecutorLink(run_dir=tmp_path / "no-run", data_dir=executor_world.paths.data_dir, timeout=1.0)
    adapter = _executor_adapter(executor_world, gone)
    result = _call(adapter, "create-mailbox", address="a@example.test", password_hash=HASH)
    assert result.status is OperationStatus.FAILED
    assert "not reachable" in str(result)
    assert (executor_world.paths.managed_dir / "postfix-accounts.cf").read_text() == ""
