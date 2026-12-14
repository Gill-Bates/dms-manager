#!/usr/bin/env python3
#
# app/services/dns_resolver.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""MX and TXT queries for the DNS diagnostics, behind a narrow interface so tests stub the resolver.

dnspython answers MX and TXT; the standard library resolves addresses only (docs/licenses.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import dns.exception
import dns.resolver

EDNS_PAYLOAD = 1232


class DnsTimeoutError(Exception):
    """The query did not answer within the time limit."""


class DnsQueryError(Exception):
    """The query failed for a reason other than a missing record or a timeout."""


@dataclass(frozen=True)
class MxRecord:
    preference: int
    host: str


class DnsResolver(Protocol):
    def mx(self, name: str, timeout: float) -> list[MxRecord]:
        """MX records; an empty list when the name has none. Raises DnsTimeoutError or DnsQueryError."""
        ...

    def txt(self, name: str, timeout: float) -> list[str]:
        """One string per TXT record (character strings joined); empty when there is none."""
        ...


class DnspythonResolver:
    """Uses the system resolver configuration; ``timeout`` bounds the whole query including retries."""

    def mx(self, name: str, timeout: float) -> list[MxRecord]:
        return [
            MxRecord(int(rdata.preference), rdata.exchange.to_text(omit_final_dot=True))
            for rdata in self._resolve(name, "MX", timeout)
        ]

    def txt(self, name: str, timeout: float) -> list[str]:
        return [b"".join(rdata.strings).decode("utf-8", "replace") for rdata in self._resolve(name, "TXT", timeout)]

    @staticmethod
    def _resolve(name: str, record_type: str, timeout: float) -> list:
        resolver = dns.resolver.Resolver()
        resolver.timeout = timeout
        resolver.lifetime = timeout
        # Some resolvers truncate over 512 bytes and fail the TCP retry; 1232 avoids fragmentation.
        resolver.use_edns(0, 0, EDNS_PAYLOAD)
        try:
            return list(resolver.resolve(name, record_type))
        except dns.resolver.NXDOMAIN, dns.resolver.NoAnswer:
            return []
        except dns.exception.Timeout as error:
            raise DnsTimeoutError(name) from error
        except dns.exception.DNSException as error:
            raise DnsQueryError(type(error).__name__) from error
