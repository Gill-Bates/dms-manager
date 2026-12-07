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

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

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
GENERATE_ACTION = "dkim.key.generate"
GENERATED_RESULT = "success"
# The origin of a prepared key is proven only by an audit entry of the generator for the same record name.
ORIGIN_PROVEN = "proven"
ORIGIN_UNPROVEN = "unproven"
ORIGIN_RESTRICTED = "restricted"
ORIGIN_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class DkimTarget:
    """The domain and selector to judge; ``staged_record`` is the only source of an expected record."""

    domain: str
    selector: str
    source: str
    staged_record: str | None = None


DkimState = RecordState


@dataclass(frozen=True)
class DkimProvenance:
    """Where a prepared key comes from; ``actor`` and ``when`` are set only for a proven origin the viewer may see."""

    origin: str
    actor: str | None = None
    when: str | None = None


def dkim_provenance(rows: Iterable[Mapping[str, Any]], name: str) -> DkimProvenance:
    """The newest successful generator entry for the record name, else an honest unproven origin.

    ``rows`` are audit entries, newest first; the key file itself is never consulted, so no key material is read.
    """
    wanted = (GENERATE_ACTION, GENERATED_RESULT, name)
    for row in rows:
        if (row.get("action"), row.get("result"), row.get("target")) == wanted:
            actor, when = str(row.get("actor") or ""), str(row.get("ts_utc") or "")
            return DkimProvenance(ORIGIN_PROVEN, actor or None, when or None)
    return DkimProvenance(ORIGIN_UNPROVEN)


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
    local_key_type: str | None = None
    local_key_bits: int | None = None
    provenance: DkimProvenance | None = None

    @property
    def generator_open(self) -> bool:
        """The generator is the main content only when DNS has no key and none is prepared."""
        return self.state is DkimState.MISSING and not self.staged

    @property
    def generator_beside(self) -> bool:
        """Shown in the open next to the prepared key: DNS has no key, so another selector may be generated."""
        return self.state is DkimState.MISSING and self.staged

    @property
    def generator_offered(self) -> bool:
        """Behind a disclosure: the DNS state is unknown and nothing is prepared, so generating is a deliberate choice."""
        return self.state is DkimState.UNKNOWN and not self.staged

    @property
    def generator_unavailable(self) -> str | None:
        """Why no generator is shown for an authorised user; None where one is shown or nothing needs saying."""
        match self.state:
            case DkimState.CORRECT | DkimState.MISMATCH:
                return (
                    f"No key is generated here: a key is already published for the selector {self.selector}, "
                    "and replacing a published key is not supported."
                )
            case DkimState.UNKNOWN if self.staged:
                return (
                    f"A key is already prepared for the selector {self.selector} and is never replaced. "
                    "Check DNS again to see whether it is published."
                )
            case DkimState.CHECKING:
                return "Key generation is offered when the DNS check has finished."
        return None


def record_name(domain: str, selector: str) -> str:
    return f"{selector}._domainkey.{domain}"


def build_dkim_overview(
    target: DkimTarget,
    status: DnsDomainStatus | None,
    *,
    waiting: bool = False,
    provenance: DkimProvenance | None = None,
) -> DkimOverview:
    """Judge the cached DKIM lookup of the target selector; ``waiting`` says a lookup is still expected to arrive."""
    name = record_name(target.domain, target.selector)
    local_type, local_bits = describe_key(target.staged_record) if target.staged_record else (None, None)
    base = {
        "domain": target.domain,
        "selector": target.selector,
        "selector_source": target.source,
        "record_name": name,
        "expected": target.staged_record,
        "staged": target.staged_record is not None,
        "local_key_type": local_type,
        "local_key_bits": local_bits,
        "provenance": provenance if target.staged_record is not None else None,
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
