#!/usr/bin/env python3
#
# app/schemas/domain.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Canonical_Domain_Model: version-independent business objects addressed by Logical_Keys.

The model names no DMS parameter, file format, path or command; the version-specific translation
lives only in the DMS_Adapter implementations (Requirement 39.3, 39.5).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

from app.schemas.regex import check_alias_pattern

SCHEMA_VERSION = 1
_MAX_REGEX_LENGTH = 512

_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
# A top-level label is alphabetic or an IDN A-label, so an all-digit or hyphenated last label never passes.
_TLD = r"([a-z]{2,63}|xn--[a-z0-9]([a-z0-9-]{0,57}[a-z0-9])?)"
_DOMAIN_PATTERN = rf"({_LABEL}\.)+{_TLD}"
DOMAIN_NAME = re.compile(_DOMAIN_PATTERN)
_ADDRESS_PATTERN = rf"[a-z0-9._%+\-]{{1,64}}@{_DOMAIN_PATTERN}"
_CATCH_ALL_PATTERN = rf"@{_DOMAIN_PATTERN}"

DomainName = Annotated[str, StringConstraints(max_length=253, pattern=rf"^{_DOMAIN_PATTERN}$")]
Address = Annotated[str, StringConstraints(max_length=254, pattern=rf"^{_ADDRESS_PATTERN}$")]

# Postfix regexp tables substitute $1..$9 and ${1}..${9} (no $0) into a target, so a target may carry them.
_BACK_REFERENCE = r"\$[1-9]|\$\{[1-9]\}"
_REGEX_TARGET_PATTERN = rf"(?:[a-z0-9._%+\-]|{_BACK_REFERENCE})+@(?:[a-z0-9.\-]|{_BACK_REFERENCE})+"
RegexAliasTarget = Annotated[str, StringConstraints(max_length=254, pattern=rf"^{_REGEX_TARGET_PATTERN}$")]

_KNOWN_NEEDS_VALUE = "a known setting needs a value"
_UNKNOWN_HAS_VALUE = "an unknown or not observable setting carries no value"
_USAGE_MISMATCH = "used_bytes is set exactly when used_state is known"
_ADDRESS_SOURCE = "an address alias needs an address as source"
_CATCH_ALL_SOURCE = "a catch-all alias needs @domain as source"
_REGEX_SOURCE = "the source is not a valid regular expression"
_ADDRESS_TARGET = "only a regex alias may use back-references in a target"

SettingScalar = bool | int | str | list[str]


class CanonicalModelBase(BaseModel):
    """Immutable base without silent extra fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ObservationState(StrEnum):
    """Whether a value was observed; a value that cannot be observed stays Unknown (Requirement 39.8, 44.12)."""

    KNOWN = "known"
    UNKNOWN = "unknown"
    NOT_OBSERVABLE = "not_observable"


class SettingValue(CanonicalModelBase):
    """The value of one setting, addressed by its Logical_Key."""

    key: str = Field(min_length=1, max_length=320, description="Logical_Key, for example spam.greylisting.enabled")
    state: ObservationState = ObservationState.KNOWN
    value: SettingScalar | None = None

    @model_validator(mode="after")
    def _value_matches_state(self) -> SettingValue:
        if self.state is ObservationState.KNOWN and self.value is None:
            raise ValueError(_KNOWN_NEEDS_VALUE)
        if self.state is not ObservationState.KNOWN and self.value is not None:
            raise ValueError(_UNKNOWN_HAS_VALUE)
        return self


def known_setting(key: str, value: SettingScalar) -> SettingValue:
    return SettingValue(key=key, state=ObservationState.KNOWN, value=value)


def unknown_setting(key: str) -> SettingValue:
    return SettingValue(key=key, state=ObservationState.UNKNOWN)


class Domain(CanonicalModelBase):
    """A mail domain; it exists through its mailboxes and aliases."""

    name: DomainName


class Quota(CanonicalModelBase):
    """Target limit and observed usage of a mailbox; usage is Unknown unless it was observed."""

    limit_bytes: int | None = Field(default=None, ge=0, description="None means no limit")
    used_state: ObservationState = ObservationState.UNKNOWN
    used_bytes: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _usage_matches_state(self) -> Quota:
        if (self.used_state is ObservationState.KNOWN) != (self.used_bytes is not None):
            raise ValueError(_USAGE_MISMATCH)
        return self


class Mailbox(CanonicalModelBase):
    """A mailbox; its password is never part of the model, only a change request carries a target hash."""

    address: Address
    quota: Quota = Quota()


class AliasKind(StrEnum):
    ADDRESS = "address"
    CATCH_ALL = "catch_all"
    REGEX = "regex"


CATCH_ALL_PREFIX = "@"


def alias_kind_of(source: str) -> AliasKind:
    """The kind of a non-regex alias source: ``@domain`` is a catch-all, anything else an address."""
    return AliasKind.CATCH_ALL if source.startswith(CATCH_ALL_PREFIX) else AliasKind.ADDRESS


def check_alias_source(kind: AliasKind, source: str) -> None:
    """Raise ValueError when ``source`` does not fit the alias kind."""
    if kind is AliasKind.ADDRESS and not re.fullmatch(_ADDRESS_PATTERN, source):
        raise ValueError(_ADDRESS_SOURCE)
    if kind is AliasKind.CATCH_ALL and not re.fullmatch(_CATCH_ALL_PATTERN, source):
        raise ValueError(_CATCH_ALL_SOURCE)
    if kind is AliasKind.REGEX and check_alias_pattern(source) is not None:
        raise ValueError(_REGEX_SOURCE)


class Alias(CanonicalModelBase):
    """An alias, forwarding or catch-all with one or more targets."""

    source: str = Field(min_length=1, max_length=_MAX_REGEX_LENGTH)
    kind: AliasKind = AliasKind.ADDRESS
    targets: list[Address | RegexAliasTarget] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _source_matches_kind(self) -> Alias:
        check_alias_source(self.kind, self.source)
        if self.kind is not AliasKind.REGEX and not all(re.fullmatch(_ADDRESS_PATTERN, t) for t in self.targets):
            raise ValueError(_ADDRESS_TARGET)
        return self


class DkimState(StrEnum):
    ABSENT = "absent"
    PRESENT = "present"
    UNKNOWN = "unknown"


class ValueSource(StrEnum):
    """Where the value of a Start_Setting comes from, derived from its value file."""

    NEVER_SET = "never_set"
    EXPLICIT_DEFAULT = "explicit_default"
    USER_OVERRIDE = "user_override"
    PROFILE_FIXED = "profile_fixed"


class Adoption(StrEnum):
    """How far a written Start_Setting is adopted by the running mail server."""

    RECREATE_PENDING = "recreate_pending"
    APPLIED_UNVERIFIED = "applied_unverified"
    EFFECTIVE = "effective"


class DkimStatus(CanonicalModelBase):
    """DKIM state of a domain; only the public fingerprint is part of the model, never private key material."""

    domain: DomainName
    state: DkimState = DkimState.UNKNOWN
    selector: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,63}$")
    public_key_fingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


MODELS: tuple[type[CanonicalModelBase], ...] = (SettingValue, Domain, Quota, Mailbox, Alias, DkimStatus)
ENUMS: tuple[type[StrEnum], ...] = (ValueSource, Adoption)


def export_canonical_model() -> dict[str, Any]:
    """Machine-readable form of the Canonical_Domain_Model for ``domain-model/canonical-model.json``."""
    return {
        "schema_version": SCHEMA_VERSION,
        "title": "Canonical_Domain_Model",
        "description": (
            "Version-independent business objects. Setting values are addressed by Logical_Keys; "
            "values that cannot be observed are Unknown."
        ),
        "models": {
            **{model.__name__: model.model_json_schema() for model in MODELS},
            **{enum.__name__: TypeAdapter(enum).json_schema() for enum in ENUMS},
        },
    }
