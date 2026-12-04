#!/usr/bin/env python3
#
# app/services/spf_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The SPF state of one domain as a typed result: what DNS publishes, how it is judged and what the page offers.

The result is built from a cached lookup only; it never queries DNS. The verdict is the one of the DNS check
(a single, well-formed record); no independent expected record exists, so nothing is compared.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.services.diagnostics import CheckStatus
from app.services.dns_record_state import RecordState, bounded, lookup_failure, pending
from app.services.dns_status import DnsDomainStatus, parse_spf, spf_warnings


def default_settings() -> dict[str, object]:
    return {"use_mx": True, "includes": [], "addresses": [], "policy": "~all"}


_CORRECT = "A single, well-formed SPF record is published."


@dataclass(frozen=True)
class SpfOverview:
    domain: str
    record_name: str
    state: RecordState
    reason: str
    published: str | None = None
    # Builder settings: those of the published record where the builder can express it, else the defaults.
    settings: dict[str, object] = field(default_factory=default_settings)
    settings_from_published: bool = False
    notes: tuple[str, ...] = ()

    @property
    def builder_open(self) -> bool:
        """The builder is the main content only when DNS holds no SPF record."""
        return self.state is RecordState.MISSING

    @property
    def builder_offered(self) -> bool:
        """Behind a disclosure: the DNS state is unknown, or a record exists that the user may want to replace."""
        return self.state in {RecordState.UNKNOWN, RecordState.MISMATCH, RecordState.CORRECT}


def build_spf_overview(domain: str, status: DnsDomainStatus | None, *, waiting: bool = False) -> SpfOverview:
    """Judge the cached SPF lookup of the domain; ``waiting`` says a lookup is still expected to arrive."""
    item = None if status is None else status.spf
    if item is None:
        state, reason = pending("SPF record", waiting=waiting)
        return SpfOverview(domain=domain, record_name=domain, state=state, reason=reason)
    if item.status in {CheckStatus.CORRECT, CheckStatus.DIVERGENT}:
        published = item.actual or ""
        parsed = parse_spf(published) if item.status is CheckStatus.CORRECT else None
        if item.status is CheckStatus.CORRECT:
            state, reason = RecordState.CORRECT, _CORRECT
        else:
            state = RecordState.MISMATCH
            reason = "The published SPF record is not valid" + (f": {item.detail}." if item.detail else ".")
        return SpfOverview(
            domain=domain,
            record_name=domain,
            state=state,
            reason=reason,
            published=bounded(published),
            settings=parsed or default_settings(),
            settings_from_published=parsed is not None,
            notes=tuple(warning.text for warning in spf_warnings(item)),
        )
    state, reason = lookup_failure(item.status, "SPF record", domain)
    return SpfOverview(domain=domain, record_name=domain, state=state, reason=reason)
