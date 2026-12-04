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

import base64
import binascii
from dataclasses import dataclass
from enum import StrEnum

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.services.diagnostics import CheckStatus, DnsCheckItem
from app.services.dns_status import DnsDomainStatus

DEFAULT_SELECTOR = "mail"
_ED25519_KEY_BYTES = 32
_STATE_REASON = {
    CheckStatus.MISSING: "No DKIM key is published at {name}.",
    CheckStatus.TIMEOUT: "The resolver gave no answer for {name}, so the state is unknown.",
    CheckStatus.UNAVAILABLE: "The lookup of {name} failed, so the state is unknown.",
}
_CORRECT_WITHOUT_EXPECTED = (
    "A well-formed DKIM key is published. No independent expected record is known, so the key was not compared."
)
_CORRECT_WITH_EXPECTED = "The published key matches the staged key."
_MISMATCH_WITH_EXPECTED = "The published key differs from the staged key."
_MISMATCH_PLAIN = "The published DKIM key does not match."
_NOT_LOOKED_UP = "DNS has not been checked for this key yet. Use Check again."
_CHECKING = "Looking up the published key."


@dataclass(frozen=True)
class DkimTarget:
    """The domain and selector to judge; ``staged_record`` is the only source of an expected record."""

    domain: str
    selector: str
    source: str
    staged_record: str | None = None


class DkimState(StrEnum):
    """The values are keys of the shared status vocabulary."""

    CORRECT = "correct"
    MISMATCH = "mismatch"
    MISSING = "missing"
    UNKNOWN = "unknown"
    CHECKING = "checking"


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


def _tags(record: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for part in record.split(";"):
        key, separator, value = part.partition("=")
        if separator:
            tags.setdefault(key.strip().lower(), value.strip())
    return tags


def _public_key(record: str) -> str:
    return "".join(_tags(record).get("p", "").split())


def describe_key(record: str) -> tuple[str | None, int | None]:
    """Key type and size of a published record; None where the key cannot be read."""
    tags = _tags(record)
    key_type = tags.get("k", "rsa").lower()
    try:
        raw = base64.b64decode("".join(tags.get("p", "").split()), validate=True)
    except (binascii.Error, ValueError):
        return key_type, None
    if key_type == "ed25519":
        return key_type, _ED25519_KEY_BYTES * 8 if len(raw) == _ED25519_KEY_BYTES else None
    try:
        key = serialization.load_der_public_key(raw)
    except ValueError:
        return key_type, None
    return key_type, key.key_size if isinstance(key, rsa.RSAPublicKey) else None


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
        if waiting:
            return DkimOverview(state=DkimState.CHECKING, reason=_CHECKING, **base)
        return DkimOverview(state=DkimState.UNKNOWN, reason=_NOT_LOOKED_UP, **base)
    return _judge(item, name, base)


def _judge(item: DnsCheckItem, name: str, base: dict[str, object]) -> DkimOverview:
    expected = base["expected"] is not None
    match item.status:
        case CheckStatus.CORRECT:
            key_type, bits = describe_key(item.actual or "")
            state = DkimState.CORRECT
            reason = _CORRECT_WITH_EXPECTED if expected else _CORRECT_WITHOUT_EXPECTED
            # The cached lookup may predate the staged key, so a staged key is compared here as well.
            if expected and _public_key(item.actual or "") != _public_key(str(base["expected"])):
                state, reason = DkimState.MISMATCH, _MISMATCH_WITH_EXPECTED
        case CheckStatus.DIVERGENT:
            key_type, bits = describe_key(item.actual or "")
            if item.detail:
                reason = f"The published DKIM record is not valid: {item.detail}."
            else:
                reason = _MISMATCH_WITH_EXPECTED if expected else _MISMATCH_PLAIN
            state = DkimState.MISMATCH
        case _:
            state = DkimState.MISSING if item.status is CheckStatus.MISSING else DkimState.UNKNOWN
            return DkimOverview(state=state, reason=_STATE_REASON[item.status].format(name=name), **base)
    return DkimOverview(
        state=state, reason=reason, published=item.actual, key_type=key_type, key_bits=bits, **base
    )
