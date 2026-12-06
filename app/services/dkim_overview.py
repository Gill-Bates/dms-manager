#!/usr/bin/env python3
#
# app/services/dkim_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The DKIM state of one domain as a typed result: what DNS publishes, how it is judged and what the page offers.

The result is built from a cached lookup and a staged key only; it never queries DNS. A published record never
validates itself: an expected record exists only when a staged key supplies it.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.services.diagnostics import CheckStatus, DnsCheckItem
from app.services.dkim_record import describe_key, public_key
from app.services.dns_record_state import RecordState, bounded, lookup_failure, pending
from app.services.dns_status import DnsDomainStatus

DEFAULT_SELECTOR = "mail"
_CORRECT_WITHOUT_EXPECTED = (
    "A well-formed DKIM key is published. No independent expected record is known, so the key was not compared."
)
_CORRECT_WITH_EXPECTED = "The published key matches the staged key."
_MISMATCH_WITH_EXPECTED = "The published key differs from the staged key."
_MISMATCH_PLAIN = "The published DKIM key does not match."


@dataclass(frozen=True)
class DkimTarget:
    """The domain and selector to judge; ``staged_record`` is the only source of an expected record."""

    domain: str
    selector: str
    source: str
    staged_record: str | None = None


DkimState = RecordState


@dataclass(frozen=True)
class DkimOverview:
    domain: str
    selector: str
    selector_source: str
    record_name: str
    state: DkimState
    reason: str
    published: str | None = None
    key_type: str | None = None
    key_bits: int | None = None
    expected: str | None = None
    staged: bool = False

    @property
    def generator_open(self) -> bool:
        """The generator is the main content only when DNS has no key and none is staged."""
        return self.state is DkimState.MISSING and not self.staged

    @property
    def generator_offered(self) -> bool:
        """Behind a disclosure: DNS state unknown and nothing staged, or a staged key already waits for publication."""
        if self.state is DkimState.UNKNOWN:
            return not self.staged
        return self.state is DkimState.MISSING and self.staged


def record_name(domain: str, selector: str) -> str:
    return f"{selector}._domainkey.{domain}"


def build_dkim_overview(target: DkimTarget, status: DnsDomainStatus | None, *, waiting: bool = False) -> DkimOverview:
    """Judge the cached DKIM lookup of the target selector; ``waiting`` says a lookup is still expected to arrive."""
    name = record_name(target.domain, target.selector)
    base = {
        "domain": target.domain,
        "selector": target.selector,
        "selector_source": target.source,
        "record_name": name,
        "expected": target.staged_record,
        "staged": target.staged_record is not None,
    }
    item = None if status is None else status.dkim
    if item is None or item.name != name:
        state, reason = pending("DKIM key", waiting=waiting)
        return DkimOverview(state=state, reason=reason, **base)
    return _judge(item, name, base)


def _judge(item: DnsCheckItem, name: str, base: dict[str, object]) -> DkimOverview:
    expected = base["expected"] is not None
    match item.status:
        case CheckStatus.CORRECT:
            key_type, bits = describe_key(item.actual or "")
            state = DkimState.CORRECT
            reason = _CORRECT_WITH_EXPECTED if expected else _CORRECT_WITHOUT_EXPECTED
            # The cached lookup may predate the staged key, so a staged key is compared here as well.
            if expected and public_key(item.actual or "") != public_key(str(base["expected"])):
                state, reason = DkimState.MISMATCH, _MISMATCH_WITH_EXPECTED
        case CheckStatus.DIVERGENT:
            key_type, bits = describe_key(item.actual or "")
            if item.detail:
                reason = f"The published DKIM record is not valid: {item.detail}."
            else:
                reason = _MISMATCH_WITH_EXPECTED if expected else _MISMATCH_PLAIN
            state = DkimState.MISMATCH
        case _:
            state, reason = lookup_failure(item.status, "DKIM key", name)
            return DkimOverview(state=state, reason=reason, **base)
    return DkimOverview(
        state=state, reason=reason, published=bounded(item.actual), key_type=key_type, key_bits=bits, **base
    )
