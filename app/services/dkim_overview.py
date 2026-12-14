#!/usr/bin/env python3
#
# app/services/dkim_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The DKIM state of one domain as a typed result: what DNS publishes, how it is judged and what the page offers.

The result is built from a cached lookup and a staged key only; it never queries DNS. A published record never
validates itself: it is *Correct* only when it equals a readable local public key, else *Unknown* or *Mismatch*.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.services.diagnostics import CheckStatus, DnsCheckItem
from app.services.dkim_record import describe_key, public_key
from app.services.dns_record_state import RecordState, bounded, lookup_failure, pending
from app.services.dns_status import DnsDomainStatus

DEFAULT_SELECTOR = "mail"
_UNKNOWN_WITHOUT_LOCAL_KEY = (
    "A well-formed DKIM key is published, but there is no local key to compare; "
    "the published key may belong to another server."
)
_CORRECT_WITH_EXPECTED = "The published key matches the key on this server."
_MISMATCH_WITH_EXPECTED = "The published key does not belong to the key on this server."
_MISMATCH_PLAIN = "The published DKIM key does not match."
GENERATE_ACTION = "dkim.key.generate"
REGENERATE_ACTION = "dkim.regenerate"
REUSE_ACTION = "dkim.reuse"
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
    # True when `staged_record` is the readable public record of a key that is already installed.
    installed: bool = False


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
    for row in rows:
        if (
            row.get("action") in {GENERATE_ACTION, REGENERATE_ACTION}
            and row.get("result") == GENERATED_RESULT
            and row.get("target") == name
        ):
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
    installed: bool = False
    local_key_type: str | None = None
    local_key_bits: int | None = None
    provenance: DkimProvenance | None = None
    rotation_selector: str = ""

    @property
    def regenerate_offered(self) -> bool:
        """A published key that is not proven to be this server's: a new key under a new selector is offered."""
        return self.state is DkimState.MISMATCH or (self.state is DkimState.UNKNOWN and self.published is not None)

    @property
    def prepared(self) -> bool:
        """A key for the selector is staged or already installed, so it is never generated again."""
        return self.staged or self.installed

    @property
    def generator_open(self) -> bool:
        """The generator is the main content only when DNS has no key and none is prepared."""
        return self.state is DkimState.MISSING and not self.prepared

    @property
    def generator_beside(self) -> bool:
        """Shown in the open next to the prepared key: DNS has no key, so another selector may be generated."""
        return self.state is DkimState.MISSING and self.prepared

    @property
    def generator_offered(self) -> bool:
        """Behind a disclosure: DNS state unknown and nothing prepared, so generating is a deliberate choice."""
        return self.state is DkimState.UNKNOWN and not self.prepared

    @property
    def generator_unavailable(self) -> str | None:
        """Why no generator is shown for an authorised user; None where one is shown or nothing needs saying."""
        match self.state:
            case DkimState.CORRECT:
                return (
                    f"No key is generated here: a key is already published for the selector {self.selector}, "
                    "and replacing a published key is not supported."
                )
            case DkimState.UNKNOWN if self.prepared:
                return (
                    f"A key is already prepared for the selector {self.selector} and is never replaced. "
                    "Check DNS again to see whether it is published."
                )
            case DkimState.CHECKING:
                return "Key generation is offered when the DNS check has finished."
        return None


def rotation_selector(now: datetime) -> str:
    """The default selector of a new key: ``mail<yyyymm>``, so the old record stays valid while DNS propagates."""
    return f"{DEFAULT_SELECTOR}{now:%Y%m}"


def record_name(domain: str, selector: str) -> str:
    return f"{selector}._domainkey.{domain}"


def build_dkim_overview(
    target: DkimTarget,
    status: DnsDomainStatus | None,
    *,
    waiting: bool = False,
    provenance: DkimProvenance | None = None,
    now: datetime | None = None,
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
        "staged": target.staged_record is not None and not target.installed,
        "installed": target.installed,
        "local_key_type": local_type,
        "local_key_bits": local_bits,
        "provenance": provenance if target.staged_record is not None else None,
        "rotation_selector": rotation_selector(now or datetime.now(UTC)),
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
            # Only a readable local public key can prove a match; the cached lookup may predate it, so compare here.
            if not expected:
                state, reason = DkimState.UNKNOWN, _UNKNOWN_WITHOUT_LOCAL_KEY
            elif public_key(item.actual or "") != public_key(str(base["expected"])):
                state, reason = DkimState.MISMATCH, _MISMATCH_WITH_EXPECTED
            else:
                state, reason = DkimState.CORRECT, _CORRECT_WITH_EXPECTED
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
