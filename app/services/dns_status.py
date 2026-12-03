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

from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsReport

SPF_POLICIES = {"-all": "Reject others (-all)", "~all": "Soft fail others (~all)", "?all": "Neutral (?all)"}
_INCLUDE_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_INCLUDE = re.compile(rf"{_INCLUDE_LABEL}(?:\.{_INCLUDE_LABEL})*")
_INCLUDE_MAX_LENGTH = 253
_SPF_MAX_LENGTH = 255
_BAD_POLICY = "Choose one of the listed SPF policies."
_BAD_INCLUDE = "Invalid include host: {}"
_BAD_ADDRESS = "Invalid IP address or network: {}"
_TOO_LONG = "The SPF record is too long for one DNS string; use fewer mechanisms."


logger = logging.getLogger(__name__)
# MX, SPF, DKIM and DMARC are checked; PTR is not (the resolver has no reverse lookup).
READINESS_RECORDS = ("MX", "SPF", "DKIM", "DMARC")
RETRY_SECONDS = 60.0


@dataclass(frozen=True)
class DnsDomainStatus:
    spf: DnsCheckItem | None
    dkim: DnsCheckItem | None
    checked_at: float
    mx: DnsCheckItem | None = None
    dmarc: DnsCheckItem | None = None


def display_status(item: DnsCheckItem | None) -> tuple[str, str]:
    """Return the badge kind and label; a timeout or unavailable lookup is Unknown, never a pass."""
    if item is None:
        return "unknown", "not checked"
    match item.status:
        case CheckStatus.CORRECT:
            return "ok", "DNS record found"
        case CheckStatus.DIVERGENT:
            return "deviating", "mismatch"
        case CheckStatus.MISSING:
            return "missing", "missing"
        case _:
            return "unknown", "unknown"


class DnsStatusCache:
    """Bounded in-memory cache; entries are filled by explicit checks only, so rendering never queries DNS."""

    def __init__(self, *, ttl_seconds: float = 900.0, max_entries: int = 256) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._entries: OrderedDict[str, DnsDomainStatus] = OrderedDict()
        self._lock = threading.Lock()

    def store(self, report: DnsReport) -> None:
        by_record = {item.record: item for item in report.items}
        status = DnsDomainStatus(
            by_record.get("SPF"), by_record.get("DKIM"), time.monotonic(), by_record.get("MX"), by_record.get("DMARC")
        )
        with self._lock:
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
        if (item := by_record[record]) is None or item.status is not CheckStatus.CORRECT
    ]
    if unknown:
        return None, f"{', '.join(unknown)} could not be looked up"
    return True, ""


class DnsRefresher:
    """Runs at most one lookup per domain in a daemon thread; a failed start is retried only after RETRY_SECONDS."""

    def __init__(self, cache: DnsStatusCache, *, retry_seconds: float = RETRY_SECONDS, max_domains: int = 16) -> None:
        self._cache = cache
        self._retry = retry_seconds
        self._max = max_domains
        self._attempts: OrderedDict[str, float] = OrderedDict()
        self._running: set[str] = set()
        self._lock = threading.Lock()

    def request(self, domain: str, check: Callable[[], DnsReport]) -> bool:
        """Start the lookup when none runs and none was tried lately; returns whether a thread was started."""
        now = time.monotonic()
        with self._lock:
            tried = self._attempts.get(domain)
            if domain in self._running or (tried is not None and now - tried < self._retry):
                return False
            self._running.add(domain)
            self._attempts[domain] = now
            while len(self._attempts) > self._max:
                self._attempts.popitem(last=False)
        threading.Thread(target=self._run, args=(domain, check), name="dns-refresh", daemon=True).start()
        return True

    def _run(self, domain: str, check: Callable[[], DnsReport]) -> None:
        try:
            self._cache.store(check())
        except Exception:
            logger.warning("DNS refresh for %s failed", domain, exc_info=True)
        finally:
            with self._lock:
                self._running.discard(domain)


DNS_REFRESHER = DnsRefresher(DNS_CACHE)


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
    return record
