#!/usr/bin/env python3
#
# app/services/dmarc_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The DMARC state of one domain as a typed result: what DNS publishes, how it is judged and what the page suggests.
The result is built from a cached lookup only; it never queries DNS. The verdict is the one of the DNS check
(a single, well-formed record); the suggestion is a fixed monitoring start, never compared with the published record.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.services.diagnostics import CheckStatus
from app.services.dns_record_state import RecordState, bounded, lookup_failure, pending
from app.services.dns_status import DnsDomainStatus, build_dmarc_record

_CORRECT = "A single, well-formed DMARC record is published."


@dataclass(frozen=True)
class DmarcOverview:
    domain: str
    record_name: str
    state: RecordState
    reason: str
    published: str | None = None
    # None when the domain fails the domain validation: nothing is suggested then.
    suggestion: str | None = None

    @property
    def suggestion_open(self) -> bool:
        """The suggestion is the main content only when DNS holds no DMARC record."""
        return self.state is RecordState.MISSING


def _suggestion(domain: str) -> str | None:
    try:
        return build_dmarc_record(domain)
    except ValueError:
        return None


def build_dmarc_overview(domain: str, status: DnsDomainStatus | None, *, waiting: bool = False) -> DmarcOverview:
    """Judge the cached DMARC lookup of the domain; ``waiting`` says a lookup is still expected to arrive."""
    name = f"_dmarc.{domain}"
    suggestion = _suggestion(domain)
    item = None if status is None else status.dmarc
    if item is None:
        state, reason = pending("DMARC record", waiting=waiting)
        return DmarcOverview(domain, name, state, reason, suggestion=suggestion)
    if item.status in {CheckStatus.CORRECT, CheckStatus.DIVERGENT}:
        if item.status is CheckStatus.CORRECT:
            state, reason = RecordState.CORRECT, _CORRECT
        else:
            state = RecordState.MISMATCH
            reason = f"The TXT data published at {name} is not a valid DMARC record" + (
                f": {item.detail}." if item.detail else "."
            )
        return DmarcOverview(domain, name, state, reason, bounded(item.actual), suggestion)
    state, reason = lookup_failure(item.status, "DMARC record", name)
    return DmarcOverview(domain, name, state, reason, suggestion=suggestion)
