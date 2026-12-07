#!/usr/bin/env python3
#
# app/services/diagnostics.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DNS and TLS diagnostics as Operational_Action (Requirements 16.4 to 16.6, 42.10).

The checks reach the network, never DMS: no adapter, no Change_Set and no Desired_State are involved. An
action needs its own permission, runs directly and is audited with its outcome (26.1).
Each query is bounded by ``DiagnosticsOptions.timeout`` and reported as "timeout" when it runs out.
"""

from __future__ import annotations

import ipaddress
import re
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from app.auth.roles import PERMISSION_OPERATIONAL_ACTION
from app.db.sqlite.repositories import AuditEvent
from app.services.dkim_record import key_usable, parse_tags, public_key
from app.services.dns_resolver import DnsQueryError, DnsResolver, DnsTimeoutError, MxRecord
from app.services.ports import Actor, AuditSink, PermissionChecker
from app.services.tls_probe import CertificateInfo, TlsMode, TlsProbe, TlsProbeError, TlsTimeoutError

ACTION_DNS = "diagnostics.dns"
ACTION_TLS = "diagnostics.tls"
RESULT_COMPLETE = "success"
RESULT_PARTIAL = "partial"
DEFAULT_TIMEOUT_SECONDS = 10.0

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOSTNAME = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*\Z")
_MAX_NAME_LENGTH = 253
_DKIM_PREFIX = "v=dkim1"
_SPF_PREFIX = "v=spf1"
_DMARC_PREFIX = "v=dmarc1"
_SPF_TERM = re.compile(
    r"[+\-~?]?(?:all|(?:include|exists):\S+|(?:a|mx)(?::[^\s/]+)?(?:/\d{1,3}){0,2}|ptr(?::\S+)?"
    r"|ip4:[0-9.]+(?:/\d{1,2})?|ip6:[0-9a-f:.]+(?:/\d{1,3})?)"
    r"|[a-z][a-z0-9_.-]*=\S*",
    re.IGNORECASE,
)
_DMARC_POLICIES = frozenset({"none", "quarantine", "reject"})
_MALFORMED = "malformed entry"
_WORKERS = 4
_MAX_ENDPOINTS = 8
_MAX_PORT = 65535
_DEADLINE_GRACE_SECONDS = 2.0
_NO_ANSWER = "no answer within the time limit"


class CheckStatus(StrEnum):
    CORRECT = "correct"
    DIVERGENT = "mismatch"
    MISSING = "missing"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"


class DiagnosticsError(Exception):
    """A diagnostics request is rejected before anything runs; ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class DnsExpectations:
    """Expected values; an absent value only requires that a well-formed record exists."""

    mx_hosts: tuple[str, ...] = ()
    spf: str | None = None
    dkim_selector: str | None = None
    dkim_record: str | None = None
    dmarc: str | None = None


@dataclass(frozen=True)
class DnsCheckItem:
    record: str
    name: str
    status: CheckStatus
    expected: str | None
    actual: str | None
    detail: str = ""


@dataclass(frozen=True)
class TlsEndpoint:
    service: str
    host: str
    port: int
    mode: TlsMode


@dataclass(frozen=True)
class TlsCheckItem:
    service: str
    host: str
    port: int
    status: CheckStatus
    not_after: datetime | None = None
    days_remaining: int | None = None
    hostname_match: bool | None = None
    detail: str = ""


@dataclass(frozen=True)
class DnsReport:
    domain: str
    items: tuple[DnsCheckItem, ...]


@dataclass(frozen=True)
class TlsReport:
    domain: str
    items: tuple[TlsCheckItem, ...]


def default_endpoints(host: str) -> tuple[TlsEndpoint, ...]:
    """Submission with STARTTLS and IMAPS; other ports are the caller's choice."""
    return (
        TlsEndpoint("smtp", host, 587, TlsMode.SMTP_STARTTLS),
        TlsEndpoint("imap", host, 993, TlsMode.IMPLICIT),
    )


@dataclass(frozen=True)
class DiagnosticsDependencies:
    resolver: DnsResolver
    tls_probe: TlsProbe
    permissions: PermissionChecker
    audit: AuditSink


@dataclass(frozen=True)
class DiagnosticsOptions:
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


def normalize_host(name: str) -> str:
    return name.strip().lower().rstrip(".")


def hostname_matches(host: str, names: Iterable[str]) -> bool:
    """Exact match, or a ``*.`` wildcard covering exactly one leftmost label."""
    wanted = normalize_host(host)
    for raw in names:
        name = normalize_host(raw)
        if name == wanted:
            return True
        if name.startswith("*.") and "." in wanted and wanted.split(".", 1)[1] == name[2:] and name[2:]:
            return True
    return False


def _spf_well_formed(record: str) -> bool:
    version, *terms = record.split()
    return version.lower() == _SPF_PREFIX and all(_spf_term_valid(term) for term in terms)


def _spf_term_valid(term: str) -> bool:
    if not _SPF_TERM.fullmatch(term):
        return False
    mechanism = term.lstrip("+-~?").lower()
    if not mechanism.startswith(("ip4:", "ip6:")):
        return True
    try:
        ipaddress.ip_network(mechanism[4:], strict=False)
    except ValueError:
        return False
    return True


def _dkim_key_well_formed(record: str) -> bool:
    return key_usable(record)


def _dkim_well_formed(record: str) -> bool:
    first_key, _, first_value = record.split(";", 1)[0].partition("=")
    if "v" in parse_tags(record) and (first_key.strip().lower() != "v" or first_value.strip().lower() != "dkim1"):
        return False
    return _dkim_key_well_formed(record)


def _dmarc_well_formed(record: str) -> bool:
    first_key, _, first_value = record.split(";", 1)[0].partition("=")
    policy = parse_tags(record).get("p")
    return (
        first_key.strip().lower() == "v"
        and first_value.strip() == "DMARC1"
        and policy is not None
        and policy.lower() in _DMARC_POLICIES
    )


Verdict = tuple[CheckStatus, str | None, str | None, str]


def evaluate_mx(expected: Sequence[str], records: Sequence[MxRecord]) -> Verdict:
    expected_text = ", ".join(expected) or None
    if not records:
        return CheckStatus.MISSING, expected_text, None, ""
    ordered = sorted(records, key=lambda record: (record.preference, record.host))
    actual_text = ", ".join(f"{record.preference} {normalize_host(record.host)}" for record in ordered)
    if not expected:
        return CheckStatus.CORRECT, None, actual_text, ""
    wanted = {normalize_host(host) for host in expected}
    found = {normalize_host(record.host) for record in records}
    status = CheckStatus.CORRECT if wanted == found else CheckStatus.DIVERGENT
    return status, expected_text, actual_text, ""


def evaluate_spf(expected: str | None, texts: Sequence[str]) -> Verdict:
    records = [text for text in texts if text.strip().lower().startswith(_SPF_PREFIX)]
    if not records:
        return CheckStatus.MISSING, expected, None, ""
    if len(records) > 1:
        return CheckStatus.DIVERGENT, expected, " | ".join(records), "multiple SPF records"
    actual = records[0].strip()
    if not _spf_well_formed(actual):
        return CheckStatus.DIVERGENT, expected, actual, _MALFORMED
    if expected is None or " ".join(expected.lower().split()) == " ".join(actual.lower().split()):
        return CheckStatus.CORRECT, expected, actual, ""
    return CheckStatus.DIVERGENT, expected, actual, ""


def evaluate_dkim(expected: str | None, texts: Sequence[str]) -> Verdict:
    records = [text for text in texts if text.strip().lower().startswith(_DKIM_PREFIX) or "p=" in text.lower()]
    if not records:
        return CheckStatus.MISSING, expected, None, ""
    if len(records) > 1:
        return CheckStatus.DIVERGENT, expected, " | ".join(records), "multiple DKIM records"
    actual = records[0].strip()
    key = public_key(actual)
    if not key:
        return CheckStatus.DIVERGENT, expected, actual, "key empty (revoked)"
    if not _dkim_well_formed(actual):
        return CheckStatus.DIVERGENT, expected, actual, _MALFORMED
    if expected is None or public_key(expected) == key:
        return CheckStatus.CORRECT, expected, actual, ""
    return CheckStatus.DIVERGENT, expected, actual, ""


def _dmarc_not_single(expected: str | None, texts: Sequence[str], records: Sequence[str]) -> Verdict:
    """No DMARC record: missing, or a mismatch when other TXT data sits at the name; several are a mismatch."""
    if records:
        return CheckStatus.DIVERGENT, expected, " | ".join(records), "multiple DMARC records"
    others = [text.strip() for text in texts if text.strip()]
    if others:
        return CheckStatus.DIVERGENT, expected, " | ".join(others), "no record starts with v=DMARC1"
    return CheckStatus.MISSING, expected, None, ""


def evaluate_dmarc(expected: str | None, texts: Sequence[str]) -> Verdict:
    records = [text for text in texts if text.strip().lower().startswith(_DMARC_PREFIX)]
    if len(records) != 1:
        return _dmarc_not_single(expected, texts, records)
    actual = records[0].strip()
    found = parse_tags(actual)
    if "p" not in found:
        return CheckStatus.DIVERGENT, expected, actual, "policy (p) missing"
    if not _dmarc_well_formed(actual):
        return CheckStatus.DIVERGENT, expected, actual, _MALFORMED
    if expected is None:
        return CheckStatus.CORRECT, None, actual, ""
    wanted = parse_tags(expected)
    matches = all(found.get(tag, "").lower() == value.lower() for tag, value in wanted.items())
    return (CheckStatus.CORRECT if matches else CheckStatus.DIVERGENT), expected, actual, ""


def evaluate_certificate(host: str, certificate: CertificateInfo, now: datetime) -> tuple[CheckStatus, int, bool, str]:
    """Validity period and hostname only; the chain is not judged (see tls_probe)."""
    match = hostname_matches(host, certificate.names)
    days = (certificate.not_after - now).days
    if now < certificate.not_before:
        return CheckStatus.DIVERGENT, days, match, "certificate not yet valid"
    if now > certificate.not_after:
        return CheckStatus.DIVERGENT, days, match, "certificate expired"
    if not match:
        return CheckStatus.DIVERGENT, days, match, "hostname does not match"
    return CheckStatus.CORRECT, days, match, ""


def _dns_timeout(record: str, name: str) -> DnsCheckItem:
    return DnsCheckItem(record, name, CheckStatus.TIMEOUT, None, None, _NO_ANSWER)


def _tls_timeout(endpoint: TlsEndpoint) -> TlsCheckItem:
    return TlsCheckItem(
        endpoint.service,
        normalize_host(endpoint.host),
        endpoint.port,
        CheckStatus.TIMEOUT,
        detail=_NO_ANSWER,
    )


def _valid_domain(domain: str) -> str:
    name = normalize_host(domain)
    if not name or len(name) > _MAX_NAME_LENGTH or not _HOSTNAME.match(name):
        raise DiagnosticsError("invalid_domain", "The domain name is invalid.")
    return name


class DiagnosticsService:
    def __init__(self, dependencies: DiagnosticsDependencies, options: DiagnosticsOptions | None = None) -> None:
        self._deps = dependencies
        self._options = options or DiagnosticsOptions()
        # Shared pool and slots: a probe past the deadline keeps its slot, so repeated requests cannot pile up threads.
        self._pool = ThreadPoolExecutor(max_workers=_WORKERS)
        self._slots = threading.BoundedSemaphore(_MAX_ENDPOINTS)

    def check_dns(self, actor: Actor, domain: str, expectations: DnsExpectations | None = None) -> DnsReport:
        name = _valid_domain(domain)
        expected = expectations or DnsExpectations()
        if expected.dkim_selector is not None and not _HOSTNAME.match(expected.dkim_selector.lower()):
            raise DiagnosticsError("invalid_selector", "The DKIM selector is invalid.")
        self._authorize(actor)
        selector = None if expected.dkim_selector is None else expected.dkim_selector.lower()
        checks: list[tuple[Callable[[], DnsCheckItem], Callable[[], DnsCheckItem]]] = [
            (lambda: self._mx(name, expected), lambda: _dns_timeout("MX", name)),
            (lambda: self._txt("SPF", name, expected.spf, evaluate_spf), lambda: _dns_timeout("SPF", name)),
            (lambda: self._dkim(name, expected), lambda: _dns_timeout("DKIM", f"{selector}._domainkey.{name}")),
            (
                lambda: self._txt("DMARC", f"_dmarc.{name}", expected.dmarc, evaluate_dmarc),
                lambda: _dns_timeout("DMARC", f"_dmarc.{name}"),
            ),
        ]
        items = self._run(checks)
        self._audit(actor, ACTION_DNS, name, items)
        return DnsReport(name, tuple(items))

    def check_tls(self, actor: Actor, domain: str, endpoints: Sequence[TlsEndpoint]) -> TlsReport:
        name = _valid_domain(domain)
        if not endpoints:
            raise DiagnosticsError("no_endpoint", "No endpoint is given for the TLS check.")
        if len(endpoints) > _MAX_ENDPOINTS:
            raise DiagnosticsError("too_many_endpoints", f"At most {_MAX_ENDPOINTS} endpoints can be checked at once.")
        for endpoint in endpoints:
            _valid_domain(endpoint.host)
            if not 1 <= endpoint.port <= _MAX_PORT:
                raise DiagnosticsError("invalid_port", "The port must be between 1 and 65535.")
        self._authorize(actor)
        items = self._run(
            [
                (lambda endpoint=endpoint: self._tls(endpoint), lambda endpoint=endpoint: _tls_timeout(endpoint))
                for endpoint in endpoints
            ]
        )
        self._audit(actor, ACTION_TLS, name, items)
        return TlsReport(name, tuple(items))

    def _authorize(self, actor: Actor) -> None:
        self._deps.permissions.require(actor, PERMISSION_OPERATIONAL_ACTION)

    def _run[T](self, checks: Sequence[tuple[Callable[[], T], Callable[[], T]]]) -> list[T]:
        """Parallel, so one slow query does not add its limit to the next; a check past the deadline times out."""
        deadline = time.monotonic() + self._options.timeout + _DEADLINE_GRACE_SECONDS
        acquired = 0
        for _ in checks:
            if not self._slots.acquire(blocking=False):
                for _ in range(acquired):
                    self._slots.release()
                raise DiagnosticsError("busy", "Too many diagnostics are still running; try again shortly.")
            acquired += 1
        futures = []
        try:
            for check, on_timeout in checks:
                future = self._pool.submit(check)
                future.add_done_callback(lambda _: self._slots.release())
                futures.append((future, on_timeout))
            results: list[T] = []
            for future, on_timeout in futures:
                try:
                    results.append(future.result(timeout=max(0.0, deadline - time.monotonic())))
                except FutureTimeoutError:
                    future.cancel()
                    results.append(on_timeout())
            return results
        finally:
            for future, _ in futures:
                future.cancel()
            for _ in range(acquired - len(futures)):
                self._slots.release()

    def _audit(self, actor: Actor, action: str, domain: str, items: Sequence[DnsCheckItem | TlsCheckItem]) -> None:
        complete = all(item.status not in {CheckStatus.TIMEOUT, CheckStatus.UNAVAILABLE} for item in items)
        self._deps.audit.record(
            AuditEvent(
                actor=actor.name,
                action=action,
                result=RESULT_COMPLETE if complete else RESULT_PARTIAL,
                target=domain,
                source_ip=actor.source_ip,
            )
        )

    def _mx(self, domain: str, expected: DnsExpectations) -> DnsCheckItem:
        def evaluate(records: list[MxRecord]) -> Verdict:
            return evaluate_mx(expected.mx_hosts, records)

        return self._query(
            "MX",
            domain,
            ", ".join(expected.mx_hosts) or None,
            lambda: self._deps.resolver.mx(domain, self._options.timeout),
            evaluate,
        )

    def _dkim(self, domain: str, expected: DnsExpectations) -> DnsCheckItem:
        if expected.dkim_selector is None:
            return DnsCheckItem(
                "DKIM", domain, CheckStatus.UNAVAILABLE, expected.dkim_record, None, "no selector given"
            )
        return self._txt(
            "DKIM", f"{expected.dkim_selector.lower()}._domainkey.{domain}", expected.dkim_record, evaluate_dkim
        )

    def _txt(
        self, record: str, name: str, expected: str | None, evaluate: Callable[[str | None, Sequence[str]], Verdict]
    ) -> DnsCheckItem:
        return self._query(
            record,
            name,
            expected,
            lambda: self._deps.resolver.txt(name, self._options.timeout),
            lambda texts: evaluate(expected, texts),
        )

    @staticmethod
    def _query[T](
        record: str, name: str, expected: str | None, fetch: Callable[[], T], evaluate: Callable[[T], Verdict]
    ) -> DnsCheckItem:
        try:
            status, expected_text, actual_text, detail = evaluate(fetch())
        except DnsTimeoutError:
            return DnsCheckItem(record, name, CheckStatus.TIMEOUT, expected, None, _NO_ANSWER)
        except DnsQueryError as error:
            return DnsCheckItem(record, name, CheckStatus.UNAVAILABLE, expected, None, f"Query failed: {error}")
        return DnsCheckItem(record, name, status, expected_text, actual_text, detail)

    def _tls(self, endpoint: TlsEndpoint) -> TlsCheckItem:
        host = normalize_host(endpoint.host)
        try:
            certificate = self._deps.tls_probe.fetch(host, endpoint.port, endpoint.mode, self._options.timeout)
        except TlsTimeoutError:
            return _tls_timeout(endpoint)
        except TlsProbeError as error:
            return TlsCheckItem(
                endpoint.service,
                host,
                endpoint.port,
                CheckStatus.UNAVAILABLE,
                detail=f"Connection failed: {error}",
            )
        status, days, match, detail = evaluate_certificate(host, certificate, self._options.now())
        return TlsCheckItem(endpoint.service, host, endpoint.port, status, certificate.not_after, days, match, detail)
