#!/usr/bin/env python3
#
# app/services/dns_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Cached DNS results per domain, the readiness verdict built from them and the SPF record builder.

Rendering never queries DNS: the cache is filled by explicit checks and by one bounded background refresh.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import TypeAdapter, ValidationError

from app.schemas.domain import DomainName
from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsReport
from app.services.dns_record_state import bounded

SPF_POLICIES = {"-all": "Reject others (-all)", "~all": "Soft fail others (~all)", "?all": "Neutral (?all)"}
_INCLUDE_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
_INCLUDE = re.compile(rf"{_INCLUDE_LABEL}(?:\.{_INCLUDE_LABEL})*")
_INCLUDE_MAX_LENGTH = 253
_SPF_MAX_LENGTH = 255
_BAD_POLICY = "Choose one of the listed SPF policies."
_BAD_INCLUDE = "Invalid include host: {}"
_BAD_ADDRESS = "Invalid IP address or network: {}"
_TOO_LONG = "The SPF record is too long for one DNS string; use fewer mechanisms."
_TOO_MANY_LOOKUPS = "The SPF record would exceed the limit of 10 DNS lookups; use fewer includes."


logger = logging.getLogger(__name__)
# MX, SPF, DKIM and DMARC are checked; PTR is not (the resolver has no reverse lookup).
READINESS_RECORDS = ("MX", "SPF", "DKIM", "DMARC")
RETRY_SECONDS = 60.0
# Domain checks run in the background and stay valid for a day; "Check DNS" refreshes one domain on demand.
CACHE_TTL_SECONDS = 24 * 60 * 60.0


@dataclass(frozen=True)
class DnsDomainStatus:
    spf: DnsCheckItem | None
    dkim: DnsCheckItem | None
    checked_at: float
    mx: DnsCheckItem | None = None
    dmarc: DnsCheckItem | None = None
    started_at: float = 0.0


def display_status(item: DnsCheckItem | None) -> str:
    """Return the status key of a cached lookup; a timeout or unavailable lookup is unknown, never a pass."""
    if item is None:
        return "unknown"
    match item.status:
        case CheckStatus.CORRECT:
            return "correct"
        case CheckStatus.DIVERGENT:
            return "mismatch"
        case CheckStatus.MISSING:
            return "missing"
        case _:
            return "unknown"


def dkim_display(item: DnsCheckItem | None) -> str:
    """Like ``display_status``, but a published key without a local key to compare is unknown, never correct."""
    key = display_status(item)
    if key == "correct" and item is not None and item.expected is None:
        return "unknown"
    return key


def mx_display(item: DnsCheckItem | None, mail_host: str = "") -> str:
    """Status key of the cached MX lookup; an answer that does not name the mail host is a mismatch."""
    key = display_status(item)
    if key == "correct" and mail_host and _mx_text(item, mail_host) is not None:
        return "mismatch"
    return key


class DnsStatusCache:
    """Bounded cache filled by explicit checks and background refreshes, without blocking page rendering."""

    def __init__(self, *, ttl_seconds: float = CACHE_TTL_SECONDS, max_entries: int = 256) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._entries: OrderedDict[str, DnsDomainStatus] = OrderedDict()
        self._lock = threading.Lock()

    def store(self, report: DnsReport, *, started_at: float | None = None) -> None:
        """Keep the report unless a check that started later already stored its result for the domain."""
        by_record = {item.record: item for item in report.items}
        now = time.monotonic()
        started = now if started_at is None else started_at
        status = DnsDomainStatus(
            by_record.get("SPF"), by_record.get("DKIM"), now, by_record.get("MX"), by_record.get("DMARC"), started
        )
        with self._lock:
            current = self._entries.get(report.domain)
            if current is not None and current.started_at > started:
                return
            self._entries[report.domain] = status
            self._entries.move_to_end(report.domain)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)

    def get(self, domain: str) -> DnsDomainStatus | None:
        with self._lock:
            status = self._entries.get(domain)
            if status is not None and time.monotonic() - status.checked_at > self._ttl:
                del self._entries[domain]
                return None
            return status


# One cache for the Domains page and the readiness check, so an explicit check also feeds the dashboard.
DNS_CACHE = DnsStatusCache()


def dns_verdict(status: DnsDomainStatus | None, mx_host: str = "") -> tuple[bool | None, str]:
    """Whether the published records are correct; a missing or timed-out lookup is never a pass.
    False names every missing or deviating record; None means at least one record could not be looked up.
    An MX answer passes only when it lists ``mx_host``, so an unattended explicit check cannot pass a foreign MX.
    """
    if status is None:
        return None, ""
    by_record = {"MX": status.mx, "SPF": status.spf, "DKIM": status.dkim, "DMARC": status.dmarc}
    mx = by_record["MX"]
    if mx is not None and mx.status is CheckStatus.CORRECT and mx_host:
        listed = {part.split()[-1].lower().rstrip(".") for part in (mx.actual or "").split(",") if part.strip()}
        if mx_host.lower().rstrip(".") not in listed:
            by_record["MX"] = DnsCheckItem("MX", mx.name, CheckStatus.DIVERGENT, mx_host, mx.actual)
    wrong = [
        f"{record} {'missing' if item.status is CheckStatus.MISSING else 'deviates'}"
        for record in READINESS_RECORDS
        if (item := by_record[record]) is not None and item.status in {CheckStatus.MISSING, CheckStatus.DIVERGENT}
    ]
    if wrong:
        return False, ", ".join(wrong)
    unknown = [
        record
        for record in READINESS_RECORDS
        if (item := by_record[record]) is None
        or item.status is not CheckStatus.CORRECT
        or (record == "DKIM" and item.expected is None)
    ]
    if unknown:
        unproven = by_record["DKIM"] is not None and by_record["DKIM"].status is CheckStatus.CORRECT
        if unknown == ["DKIM"] and unproven:
            return None, "DKIM could not be compared with a key on this server"
        return None, f"{', '.join(unknown)} could not be looked up"
    return True, ""


class DnsRefresher:
    """Runs one lookup per domain and at most ``max_running`` overall in daemon threads.

    A failed start is retried only after RETRY_SECONDS.
    """

    def __init__(
        self,
        cache: DnsStatusCache,
        *,
        retry_seconds: float = RETRY_SECONDS,
        max_domains: int = 16,
        max_running: int = 4,
    ) -> None:
        self._cache = cache
        self._retry = retry_seconds
        self._max = max_domains
        self._attempts: OrderedDict[str, float] = OrderedDict()
        self._running: set[str] = set()
        self._slots = threading.BoundedSemaphore(max_running)
        self._lock = threading.Lock()

    def request(self, domain: str, check: Callable[[], DnsReport]) -> bool:
        """Start the lookup when none runs and none was tried lately; returns whether a thread was started."""
        now = time.monotonic()
        if not self._slots.acquire(blocking=False):
            return False
        with self._lock:
            tried = self._attempts.get(domain)
            if domain in self._running or (tried is not None and now - tried < self._retry):
                self._slots.release()
                return False
            self._running.add(domain)
            self._attempts[domain] = now
            while len(self._attempts) > self._max:
                self._attempts.popitem(last=False)
        try:
            threading.Thread(target=self._run, args=(domain, check), name="dns-refresh", daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._running.discard(domain)
            self._slots.release()
            logger.warning("DNS refresh for %s could not start", domain, exc_info=True)
            return False
        return True

    def _run(self, domain: str, check: Callable[[], DnsReport]) -> None:
        started = time.monotonic()
        try:
            self._cache.store(check(), started_at=started)
        except Exception:
            logger.warning("DNS refresh for %s failed", domain, exc_info=True)
        finally:
            with self._lock:
                self._running.discard(domain)
            self._slots.release()


DNS_REFRESHER = DnsRefresher(DNS_CACHE)


@dataclass(frozen=True)
class DnsWarning:
    record: str
    text: str


_SPF_LOOKUP_LIMIT = 10
_SPF_LOOKUP_TERM = re.compile(r"^[+\-~?]?(?:include:|exists:|redirect=|a\b|mx\b|ptr\b)", re.IGNORECASE)


def parse_spf(record: str) -> dict[str, object] | None:
    """Builder settings of a published SPF record, or None when it holds a term the builder cannot express."""
    terms = record.split()
    if not terms or terms[0].lower() != "v=spf1":
        return None
    parts: dict[str, object] = {"use_mx": False, "includes": [], "addresses": [], "policy": "~all"}
    for term in terms[1:]:
        lowered = term.lower()
        if lowered == "mx":
            parts["use_mx"] = True
        elif lowered.startswith("include:") and len(term) > len("include:"):
            parts["includes"].append(term[len("include:") :])
        elif lowered.startswith(("ip4:", "ip6:")) and len(term) > len("ip4:"):
            parts["addresses"].append(term[len("ip4:") :])
        elif lowered in SPF_POLICIES:
            parts["policy"] = lowered
        else:
            return None
    return parts


def spf_lookup_count(record: str) -> int:
    """DNS-querying mechanisms of one record; includes are not followed, so the real count can be higher."""
    return sum(1 for term in record.split()[1:] if _SPF_LOOKUP_TERM.match(term))


def _dkim_key(record: str) -> str:
    for part in record.split(";"):
        key, _, value = part.partition("=")
        if key.strip().lower() == "p":
            return "".join(value.split())
    return ""


def dns_warnings(
    status: DnsDomainStatus | None, *, mail_host: str = "", staged_dkim: str | None = None
) -> list[DnsWarning]:
    """Plain-language findings of one cached result; a failed lookup says unknown and never reads as fine."""
    if status is None:
        return []
    found: list[DnsWarning] = []
    for record, item in (("MX", status.mx), ("SPF", status.spf), ("DKIM", status.dkim), ("DMARC", status.dmarc)):
        if item is not None and (text := _status_text(record, item)):
            found.append(DnsWarning(record, text))
    found += spf_warnings(status.spf)
    if (text := _mx_text(status.mx, mail_host)) is not None:
        found.append(DnsWarning("MX", text))
    if (text := _dkim_text(status.dkim, staged_dkim)) is not None:
        found.append(DnsWarning("DKIM", text))
    return found


def _status_text(record: str, item: DnsCheckItem) -> str:
    match item.status:
        case CheckStatus.MISSING:
            return f"No {record} record found at {item.name}. Publish it at your DNS provider and look it up again."
        case CheckStatus.DIVERGENT:
            reason = f" ({item.detail})" if item.detail else ""
            if item.expected and item.actual:
                return (
                    f"The published {record} record{reason} differs from the expected one. "
                    f"Expected: {bounded(item.expected)}. Published: {bounded(item.actual)}."
                )
            published = bounded(item.actual) or "nothing usable"
            return f"The published {record} record does not match{reason}. Published: {published}."
        case CheckStatus.TIMEOUT | CheckStatus.UNAVAILABLE:
            return f"The {record} record could not be looked up, so its state is unknown. Look it up again later."
        case _:
            return ""


def spf_warnings(spf: DnsCheckItem | None) -> list[DnsWarning]:
    if spf is None or not spf.actual or spf.status not in {CheckStatus.CORRECT, CheckStatus.DIVERGENT}:
        return []
    found = []
    if "+all" in spf.actual.lower().split():
        found.append(
            DnsWarning("SPF", "The SPF policy +all lets any server send mail for this domain. Use ~all or -all.")
        )
    if spf_lookup_count(spf.actual) > _SPF_LOOKUP_LIMIT:
        found.append(
            DnsWarning(
                "SPF",
                f"The SPF record uses more than {_SPF_LOOKUP_LIMIT} DNS lookups, which receivers reject. "
                "Remove includes or mechanisms.",
            )
        )
    return found


def _mx_text(mx: DnsCheckItem | None, mail_host: str) -> str | None:
    if not mail_host or mx is None or mx.status is not CheckStatus.CORRECT:
        return None
    listed = {part.split()[-1].lower().rstrip(".") for part in (mx.actual or "").split(",") if part.strip()}
    if mail_host.lower().rstrip(".") in listed:
        return None
    return f"The MX records ({mx.actual}) do not name the mail host {mail_host}. Point an MX record at it."


def _dkim_text(dkim: DnsCheckItem | None, staged: str | None) -> str | None:
    if not staged or dkim is None or not dkim.actual or dkim.status is CheckStatus.MISSING:
        return None
    if _dkim_key(dkim.actual) == _dkim_key(staged):
        return None
    return (
        "The published DKIM key differs from the staged key. "
        "Publish the staged record, or generate a key for the published one."
    )


def build_spf_record(*, use_mx: bool, includes: list[str], addresses: list[str], policy: str) -> str:
    """Compose an SPF TXT value from validated parts; raises ValueError on invalid input."""
    if policy not in SPF_POLICIES:
        raise ValueError(_BAD_POLICY)
    terms = ["v=spf1"]
    if use_mx:
        terms.append("mx")
    for host in includes:
        if len(host) > _INCLUDE_MAX_LENGTH or _INCLUDE.fullmatch(host) is None:
            raise ValueError(_BAD_INCLUDE.format(host))
        terms.append(f"include:{host.lower()}")
    for value in addresses:
        try:
            network = ipaddress.ip_network(value, strict=False)
        except ValueError:
            raise ValueError(_BAD_ADDRESS.format(value)) from None
        terms.append(f"ip{network.version}:{value}")
    terms.append(policy)
    record = " ".join(terms)
    if len(record) > _SPF_MAX_LENGTH:
        raise ValueError(_TOO_LONG)
    if spf_lookup_count(record) > _SPF_LOOKUP_LIMIT:
        raise ValueError(_TOO_MANY_LOOKUPS)
    return record


_DOMAIN_NAME = TypeAdapter(DomainName)
_BAD_DMARC_DOMAIN = "Enter a valid domain name, such as example.org."


def build_dmarc_record(domain: str) -> str:
    """The monitoring-start DMARC TXT value for a managed domain; raises ValueError for an invalid domain."""
    try:
        name = _DOMAIN_NAME.validate_python(domain)
    except ValidationError:
        raise ValueError(_BAD_DMARC_DOMAIN) from None
    return f"v=DMARC1; p=none; rua=mailto:postmaster@{name}"
