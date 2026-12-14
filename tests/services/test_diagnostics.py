#!/usr/bin/env python3
#
# tests/services/test_diagnostics.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DNS and TLS diagnostics: target/actual evaluation with stubbed resolvers, time limit and audit."""

from __future__ import annotations

import base64
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.db.sqlite.repositories import AuditEvent
from app.services.diagnostics import (
    ACTION_DNS,
    ACTION_TLS,
    DEFAULT_TIMEOUT_SECONDS,
    PERMISSION_OPERATIONAL_ACTION,
    CheckStatus,
    DiagnosticsDependencies,
    DiagnosticsError,
    DiagnosticsOptions,
    DiagnosticsService,
    DnsExpectations,
    TlsEndpoint,
    default_endpoints,
    evaluate_dkim,
    evaluate_dmarc,
    evaluate_spf,
    hostname_matches,
)
from app.services.dns_resolver import DnsQueryError, DnsTimeoutError, MxRecord
from app.services.ports import Actor, AuditWriteError, PermissionDeniedError
from app.services.tls_probe import CertificateInfo, SocketTlsProbe, TlsMode, TlsProbeError, TlsTimeoutError
from tests.services.doubles import ADMIN, FailingAudit, ScriptedPermissions

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
DOMAIN = "example.org"
SPF = "v=spf1 mx -all"
DMARC = "v=DMARC1; p=reject"
KEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAyUxYVVJUTZdnLKPPfpp6M0BdYs+/jLfNiuXqVGEaOszJdUjl5CTxnr0xKzsq"
    "uOvXtw9mfxRmKh9tpt/Qf+F0sV+YuyBMFcYnxA5AZNxiEkIkxInWbK0Puh6sXcFTKmSjvHQNFpu1eOtAtAzlyQx5kbqNtKoxrdpErpKm"
    "48rxK0ovN/Ilne6Wv7EgLydxj3IM7ljrXa3SmZSbjNUBZPUYo34ldO9qEbjHTh8vYsM6QTo8zsCEgbo8PsJWwQdR0n6jGqoca5w3+X3w"
    "UPG5ZJRE4AwmPJ+bV8JXg+UyqypHuS0KzhMXfcx4vo+yUZCE16Bvg9yzvHBO45bBIoBHAdFB0QIDAQAB"
)


class StubResolver:
    def __init__(self, mx=None, txt=None, errors=None):
        self.mx_records = mx or {}
        self.txt_records = txt or {}
        self.errors = errors or {}
        self.timeouts: list[float] = []

    def mx(self, name, timeout):
        self.timeouts.append(timeout)
        if name in self.errors:
            raise self.errors[name]
        return self.mx_records.get(name, [])

    def txt(self, name, timeout):
        self.timeouts.append(timeout)
        if name in self.errors:
            raise self.errors[name]
        return self.txt_records.get(name, [])


class StubProbe:
    def __init__(self, answers):
        self.answers = answers
        self.calls: list[tuple[str, int, TlsMode, float]] = []

    def fetch(self, host, port, mode, timeout):
        self.calls.append((host, port, mode, timeout))
        answer = self.answers[(host, port)]
        if isinstance(answer, Exception):
            raise answer
        return answer


class RecordingAudit:
    def __init__(self):
        self.events: list[AuditEvent] = []

    def record(self, event):
        self.events.append(event)


def build(resolver=None, probe=None, audit=None, permissions=None, options=None):
    audit = audit or RecordingAudit()
    service = DiagnosticsService(
        DiagnosticsDependencies(
            resolver=resolver or StubResolver(),
            tls_probe=probe or StubProbe({}),
            permissions=permissions or ScriptedPermissions({ADMIN.name: frozenset({PERMISSION_OPERATIONAL_ACTION})}),
            audit=audit,
        ),
        options or DiagnosticsOptions(now=lambda: NOW),
    )
    return service, audit


def full_dns() -> StubResolver:
    return StubResolver(
        mx={DOMAIN: [MxRecord(20, "mx2.example.org."), MxRecord(10, "MX1.example.org.")]},
        txt={
            DOMAIN: ["unrelated", SPF],
            f"mail._domainkey.{DOMAIN}": [f"v=DKIM1; k=rsa; p={KEY}"],
            f"_dmarc.{DOMAIN}": [DMARC],
        },
    )


def by_record(report) -> dict:
    return {item.record: item for item in report.items}


def check_dns(service, expectations=None, *, actor=ADMIN):
    return service.check_dns(actor, DOMAIN, expectations)


EXPECTED = DnsExpectations(
    mx_hosts=("mx1.example.org", "mx2.example.org"),
    spf=SPF,
    dkim_selector="mail",
    dkim_record=f"v=DKIM1; p={KEY}",
    dmarc=DMARC,
)


def test_matching_records_are_correct_with_expected_and_actual_values():
    service, _ = build(full_dns())
    items = by_record(check_dns(service, EXPECTED))
    assert {item.status for item in items.values()} == {CheckStatus.CORRECT}
    assert items["MX"].actual == "10 mx1.example.org, 20 mx2.example.org"
    assert items["MX"].expected == "mx1.example.org, mx2.example.org"
    assert items["SPF"].actual == SPF
    assert items["SPF"].expected == SPF


def test_absent_records_are_missing_and_keep_their_expected_value():
    service, _ = build(StubResolver())
    items = by_record(check_dns(service, EXPECTED))
    assert {item.status for item in items.values()} == {CheckStatus.MISSING}
    assert items["SPF"].expected == SPF
    assert items["SPF"].actual is None


def test_differing_records_are_divergent():
    resolver = StubResolver(
        mx={DOMAIN: [MxRecord(10, "other.example.net.")]},
        txt={
            DOMAIN: ["v=spf1 -all"],
            f"mail._domainkey.{DOMAIN}": ["v=DKIM1; p=OTHERKEY"],
            f"_dmarc.{DOMAIN}": ["v=DMARC1; p=none"],
        },
    )
    items = by_record(check_dns(build(resolver)[0], EXPECTED))
    assert {item.status for item in items.values()} == {CheckStatus.DIVERGENT}
    assert items["DMARC"].actual == "v=DMARC1; p=none"


def test_two_spf_records_are_divergent_even_without_an_expected_value():
    resolver = StubResolver(txt={DOMAIN: [SPF, "v=spf1 -all"]})
    item = by_record(check_dns(build(resolver)[0]))["SPF"]
    assert item.status is CheckStatus.DIVERGENT
    assert "multiple" in item.detail


def test_without_expected_values_a_well_formed_record_is_correct_and_a_revoked_dkim_key_is_not():
    resolver = full_dns()
    resolver.txt_records[f"mail._domainkey.{DOMAIN}"] = ["v=DKIM1; p="]
    items = by_record(check_dns(build(resolver)[0], DnsExpectations(dkim_selector="mail")))
    assert items["SPF"].status is CheckStatus.CORRECT
    assert items["DMARC"].status is CheckStatus.CORRECT
    assert items["DKIM"].status is CheckStatus.DIVERGENT


@pytest.mark.parametrize(
    ("evaluate", "record"),
    [
        (evaluate_spf, "v=spf1garbage"),
        (evaluate_spf, "v=spf1 mx bogus!term -all"),
        (evaluate_spf, "v=spf1 ip4:999.999.999.999 -all"),
        (evaluate_spf, "v=spf1 ip4:192.0.2.0/33 -all"),
        (evaluate_spf, "v=spf1 ip6:2001:zz::1 -all"),
        (evaluate_dmarc, "v=DMARC1foobar; p=reject"),
        (evaluate_dmarc, "v=dmarc1; p=reject"),
        (evaluate_dmarc, "v=DMARC1; p=sometimes"),
        (evaluate_dkim, "p=not-a-valid-dkim-record"),
        (evaluate_dkim, "k=rsa; v=DKIM1; p=" + KEY),
    ],
)
def test_without_expected_values_a_malformed_record_is_divergent(evaluate, record):
    status, _, actual, detail = evaluate(None, [record])
    assert status is CheckStatus.DIVERGENT
    assert actual == record
    assert detail


@pytest.mark.parametrize(
    ("evaluate", "record"),
    [
        (evaluate_spf, "v=spf1 ip4:192.0.2.0/24 ip6:2001:db8::/32 a:mail.example.org/24 include:_spf.example.net ~all"),
        (evaluate_spf, "v=spf1 redirect=_spf.example.org"),
        (evaluate_dmarc, "v=DMARC1; p=quarantine; rua=mailto:dmarc@example.org"),
        (evaluate_dkim, f"v=DKIM1; h=sha256; k=rsa; p={KEY}"),
        (evaluate_dkim, f"k=rsa; p={KEY}"),
    ],
)
def test_without_expected_values_common_well_formed_records_are_correct(evaluate, record):
    assert evaluate(None, [record])[0] is CheckStatus.CORRECT


def test_split_dkim_key_with_whitespace_matches_the_expected_key():
    resolver = full_dns()
    resolver.txt_records[f"mail._domainkey.{DOMAIN}"] = [f"v=DKIM1; p={KEY[:10]} {KEY[10:]}"]
    assert by_record(check_dns(build(resolver)[0], EXPECTED))["DKIM"].status is CheckStatus.CORRECT


@pytest.mark.parametrize(
    "record",
    [
        "v=DKIM1; p=AAAA",
        "v=DKIM1; k=ed25519; p=AAAA",
        "v=DKIM1; k=rsa; p=" + KEY[:-8] + "AAAA",
        "v=DKIM1; k=other; p=" + KEY,
    ],
)
def test_unusable_dkim_key_is_never_correct(record):
    status, _, _, detail = evaluate_dkim(None, [record])
    assert status is CheckStatus.DIVERGENT
    assert detail == "malformed entry"


def test_ed25519_dkim_key_is_correct():
    key = base64.b64encode(bytes(range(32))).decode()
    assert evaluate_dkim(None, [f"v=DKIM1; k=ed25519; p={key}"])[0] is CheckStatus.CORRECT


def test_dkim_without_selector_cannot_be_queried():
    item = by_record(check_dns(build(full_dns())[0]))["DKIM"]
    assert item.status is CheckStatus.UNAVAILABLE


def test_a_query_without_answer_is_a_timeout_and_the_limit_is_ten_seconds():
    resolver = full_dns()
    resolver.errors[DOMAIN] = DnsTimeoutError(DOMAIN)
    service, _ = build(resolver)
    items = by_record(check_dns(service, EXPECTED))
    assert items["MX"].status is CheckStatus.TIMEOUT
    assert items["SPF"].status is CheckStatus.TIMEOUT
    assert items["DKIM"].status is CheckStatus.CORRECT
    assert set(resolver.timeouts) == {DEFAULT_TIMEOUT_SECONDS} == {10.0}


def test_a_failing_resolver_is_reported_as_not_queryable():
    resolver = full_dns()
    resolver.errors[f"_dmarc.{DOMAIN}"] = DnsQueryError("SERVFAIL")
    assert by_record(check_dns(build(resolver)[0], EXPECTED))["DMARC"].status is CheckStatus.UNAVAILABLE


def test_permission_is_checked_first_and_nothing_runs_or_is_audited_without_it():
    resolver = full_dns()
    service, audit = build(resolver)
    with pytest.raises(PermissionDeniedError):
        check_dns(service, actor=Actor("nobody"))
    assert resolver.timeouts == []
    assert audit.events == []


@pytest.mark.parametrize("domain", ["", "exa mple.org", "-bad.org", "a..b", "x" * 64 + ".org", "example.org/../x"])
def test_invalid_domain_names_are_rejected_before_any_query(domain):
    resolver = StubResolver()
    service, _ = build(resolver)
    with pytest.raises(DiagnosticsError) as raised:
        service.check_dns(ADMIN, domain)
    assert raised.value.code == "invalid_domain"
    assert resolver.timeouts == []


def test_audit_entry_names_action_domain_actor_and_outcome():
    service, audit = build(full_dns())
    check_dns(service, EXPECTED)
    assert audit.events == [
        AuditEvent(actor="admin", action=ACTION_DNS, result="success", target=DOMAIN, source_ip="10.0.0.1")
    ]


def test_a_timeout_makes_the_audited_outcome_partial_and_an_audit_failure_withholds_the_report():
    resolver = full_dns()
    resolver.errors[DOMAIN] = DnsTimeoutError(DOMAIN)
    service, audit = build(resolver)
    check_dns(service, EXPECTED)
    assert audit.events[0].result == "partial"
    failing, _ = build(full_dns(), audit=FailingAudit())
    with pytest.raises(AuditWriteError):
        check_dns(failing, EXPECTED)


def certificate(names=("mail.example.org",), *, valid_days=30, started_days=-1) -> CertificateInfo:
    return CertificateInfo(names, NOW + timedelta(days=started_days), NOW + timedelta(days=valid_days))


def tls(answers):
    probe = StubProbe(answers)
    service, audit = build(probe=probe)
    report = service.check_tls(ADMIN, DOMAIN, default_endpoints("mail.example.org"))
    return report, probe, audit


def test_valid_certificate_reports_expiry_and_hostname_match_for_smtp_and_imap():
    report, probe, _ = tls(
        {("mail.example.org", 587): certificate(), ("mail.example.org", 993): certificate(("*.example.org",))}
    )
    assert [(item.service, item.status, item.hostname_match, item.days_remaining) for item in report.items] == [
        ("smtp", CheckStatus.CORRECT, True, 30),
        ("imap", CheckStatus.CORRECT, True, 30),
    ]
    assert report.items[0].not_after == NOW + timedelta(days=30)
    assert {call[3] for call in probe.calls} == {10.0}


@pytest.mark.parametrize(
    ("cert", "detail"),
    [
        (certificate(valid_days=-2, started_days=-90), "expired"),
        (certificate(valid_days=90, started_days=1), "not yet valid"),
        (certificate(("other.example.org",)), "hostname"),
    ],
)
def test_expired_future_or_foreign_certificates_are_divergent(cert, detail):
    report, _, _ = tls({("mail.example.org", 587): cert, ("mail.example.org", 993): certificate()})
    assert report.items[0].status is CheckStatus.DIVERGENT
    assert detail in report.items[0].detail
    assert report.items[1].status is CheckStatus.CORRECT


def test_tls_timeout_and_refused_connection_are_reported_per_endpoint_and_audited_partial():
    report, _, audit = tls(
        {("mail.example.org", 587): TlsTimeoutError("x"), ("mail.example.org", 993): TlsProbeError("OSError")}
    )
    assert [item.status for item in report.items] == [CheckStatus.TIMEOUT, CheckStatus.UNAVAILABLE]
    assert [event.action for event in audit.events] == [ACTION_TLS]
    assert audit.events[0].result == "partial"


def test_tls_check_needs_permission_and_an_endpoint():
    probe = StubProbe({})
    service, _ = build(probe=probe)
    with pytest.raises(PermissionDeniedError):
        service.check_tls(Actor("nobody"), DOMAIN, default_endpoints("mail.example.org"))
    with pytest.raises(DiagnosticsError):
        service.check_tls(ADMIN, DOMAIN, [])
    assert probe.calls == []


@pytest.mark.parametrize("port", [0, -1, 65536, 70000])
def test_tls_check_rejects_a_port_outside_the_valid_range_before_any_probe(port):
    probe = StubProbe({})
    service, _ = build(probe=probe)
    with pytest.raises(DiagnosticsError) as raised:
        service.check_tls(ADMIN, DOMAIN, [TlsEndpoint("smtp", "mail.example.org", port, TlsMode.IMPLICIT)])
    assert raised.value.code == "invalid_port"
    assert probe.calls == []


@pytest.mark.parametrize(
    ("host", "names", "expected"),
    [
        ("mail.example.org", ["MAIL.example.org."], True),
        ("mail.example.org", ["*.example.org"], True),
        ("a.mail.example.org", ["*.example.org"], False),
        ("example.org", ["*.example.org"], False),
        ("mail.example.org", [], False),
    ],
)
def test_hostname_matching_follows_single_label_wildcards(host, names, expected):
    assert hostname_matches(host, names) is expected


def _self_signed(host: str, tmp_path: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=10))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return cert_path, key_path


@contextmanager
def loopback_server(handler: Callable[[socket.socket], None]) -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(5)

    def serve() -> None:
        try:
            connection, _ = server.accept()
            with connection:
                handler(connection)
        except OSError, ssl.SSLError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        server.close()
        thread.join(timeout=5)


def _server_context(tmp_path: Path) -> ssl.SSLContext:
    cert_path, key_path = _self_signed("localhost", tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


def test_socket_probe_reads_the_certificate_of_an_implicit_tls_endpoint(tmp_path):
    context = _server_context(tmp_path)

    def handler(connection):
        with context.wrap_socket(connection, server_side=True) as secured:
            secured.recv(1)

    with loopback_server(handler) as port:
        info = SocketTlsProbe().fetch("127.0.0.1", port, TlsMode.IMPLICIT, 5.0)
    assert info.names == ("localhost",)
    assert info.not_after > datetime.now(UTC)


def test_socket_probe_runs_smtp_starttls_before_the_handshake(tmp_path):
    context = _server_context(tmp_path)

    def handler(connection):
        reader = connection.makefile("rb")
        connection.sendall(b"220 ready\r\n")
        reader.readline()
        connection.sendall(b"250-hello\r\n250 STARTTLS\r\n")
        assert reader.readline().strip() == b"STARTTLS"
        connection.sendall(b"220 go ahead\r\n")
        with context.wrap_socket(connection, server_side=True) as secured:
            secured.recv(1)

    with loopback_server(handler) as port:
        info = SocketTlsProbe().fetch("127.0.0.1", port, TlsMode.SMTP_STARTTLS, 5.0)
    assert info.names == ("localhost",)


def test_socket_probe_gives_up_when_the_server_stays_silent_within_the_limit():
    release = threading.Event()

    with loopback_server(lambda _connection: release.wait(5)) as port:
        with pytest.raises(TlsTimeoutError):
            SocketTlsProbe().fetch("127.0.0.1", port, TlsMode.SMTP_STARTTLS, 0.3)
        release.set()


def test_socket_probe_reports_a_refused_starttls_as_probe_error():
    def handler(connection):
        connection.sendall(b"220 ready\r\n")
        connection.makefile("rb").readline()
        connection.sendall(b"250 ok\r\n")
        connection.makefile("rb").readline()
        connection.sendall(b"502 no\r\n")

    with loopback_server(handler) as port, pytest.raises(TlsProbeError):
        SocketTlsProbe().fetch("127.0.0.1", port, TlsMode.SMTP_STARTTLS, 5.0)


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "100.64.0.1"])
def test_a_public_only_probe_refuses_private_loopback_and_metadata_targets(host: str) -> None:
    with pytest.raises(TlsProbeError, match="not a public address"):
        SocketTlsProbe(public_only=True).fetch(host, 443, TlsMode.IMPLICIT, 1.0)


DEADLINE_BOUND = 5.0


def test_a_tls_probe_that_never_answers_is_a_timeout_item_within_the_deadline() -> None:
    release = threading.Event()

    class HangingProbe:
        def fetch(self, host, _port, _mode, _timeout):
            release.wait(10)
            raise TlsProbeError(host)

    service, audit = build(probe=HangingProbe(), options=DiagnosticsOptions(timeout=0.2, now=lambda: NOW))
    started = time.monotonic()
    try:
        report = service.check_tls(ADMIN, DOMAIN, default_endpoints("mail.example.org"))
    finally:
        release.set()
    assert time.monotonic() - started < DEADLINE_BOUND
    assert {item.status for item in report.items} == {CheckStatus.TIMEOUT}
    assert audit.events[-1].result == "partial"


def test_a_public_only_probe_bounds_a_hanging_name_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr("socket.getaddrinfo", lambda *_args, **_kwargs: release.wait(10))
    started = time.monotonic()
    try:
        with pytest.raises(TlsTimeoutError):
            SocketTlsProbe(public_only=True).fetch("slow.example.org", 443, TlsMode.IMPLICIT, 0.3)
    finally:
        release.set()
    assert time.monotonic() - started < DEADLINE_BOUND


def test_blocked_name_resolutions_hold_a_bounded_number_of_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    calls: list[str] = []

    def blocking_lookup(host: str, *_args: object, **_kwargs: object) -> list:
        calls.append(host)
        release.wait()
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("203.0.113.7", 443))]

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr("socket.getaddrinfo", blocking_lookup)
    monkeypatch.setattr("app.services.tls_probe._RESOLVE_SLOTS", slots)
    probe = SocketTlsProbe(public_only=True)
    try:
        with pytest.raises(TlsTimeoutError):
            probe.fetch("hang.example.org", 443, TlsMode.IMPLICIT, 0.2)
        with pytest.raises(TlsProbeError, match="pending address lookups") as refused:
            probe.fetch("next.example.org", 443, TlsMode.IMPLICIT, 5)
        assert not isinstance(refused.value, TlsTimeoutError)
        assert calls == ["hang.example.org"]
    finally:
        release.set()
    assert slots.acquire(timeout=5)
    slots.release()


WORKER_LIMIT = 4


def endpoints_of(count: int) -> list[TlsEndpoint]:
    return [TlsEndpoint(f"s{index}", "mail.example.org", 1000 + index, TlsMode.IMPLICIT) for index in range(count)]


def test_an_oversized_endpoint_list_is_rejected_before_any_probe():
    probe = StubProbe({})
    service, audit = build(probe=probe)
    with pytest.raises(DiagnosticsError) as raised:
        service.check_tls(ADMIN, DOMAIN, endpoints_of(9))
    assert raised.value.code == "too_many_endpoints"
    assert probe.calls == [] and audit.events == []


class BlockingProbe:
    def __init__(self):
        self.release = threading.Event()
        self.started = 0

    def fetch(self, *_):
        self.started += 1
        self.release.wait(10)
        return certificate()


def test_blocked_probes_keep_their_slots_so_repeated_requests_cannot_pile_up_threads():
    probe = BlockingProbe()
    service, _ = build(probe=probe, options=DiagnosticsOptions(timeout=0.05, now=lambda: NOW))
    try:
        report = service.check_tls(ADMIN, DOMAIN, endpoints_of(8))
        assert {item.status for item in report.items} == {CheckStatus.TIMEOUT}
        with pytest.raises(DiagnosticsError) as raised:
            service.check_tls(ADMIN, DOMAIN, endpoints_of(5))
        assert raised.value.code == "busy"
        assert probe.started <= WORKER_LIMIT
    finally:
        probe.release.set()


def test_an_unexpected_worker_exception_propagates_and_frees_the_slots():
    class Exploding:
        def fetch(self, *_):
            raise RuntimeError("boom")

    service, audit = build(probe=Exploding())
    for _ in range(3):
        with pytest.raises(RuntimeError):
            service.check_tls(ADMIN, DOMAIN, endpoints_of(8))
    assert audit.events == []


def test_other_txt_data_at_the_dmarc_name_is_a_mismatch_and_no_data_is_missing():
    status, _, actual, detail = evaluate_dmarc(None, ["google-site-verification=abc"])
    assert status is CheckStatus.DIVERGENT
    assert actual == "google-site-verification=abc"
    assert "v=DMARC1" in detail
    assert evaluate_dmarc(None, [])[0] is CheckStatus.MISSING
    assert evaluate_dmarc(None, ["  "])[0] is CheckStatus.MISSING
