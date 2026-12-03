#!/usr/bin/env python3
#
# app/services/dns_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Cached SPF and DKIM DNS results per domain, and the SPF record builder of the Domains page."""

from __future__ import annotations

import ipaddress
import re
import threading
import time
from collections import OrderedDict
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


@dataclass(frozen=True)
class DnsDomainStatus:
    spf: DnsCheckItem | None
    dkim: DnsCheckItem | None
    checked_at: float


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
        status = DnsDomainStatus(by_record.get("SPF"), by_record.get("DKIM"), time.monotonic())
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
