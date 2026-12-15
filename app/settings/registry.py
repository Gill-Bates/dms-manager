#!/usr/bin/env python3
#
# app/settings/registry.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Settings_Registry: the typed directory of all managed settings (Requirement 39.12, 45.1).

Entries are addressed by Logical_Keys of the Canonical_Domain_Model. A key that is not listed here is
rejected (Requirement 39.13). No entry names a DMS parameter, file or command; that translation belongs
to the version-specific DMS_Adapter.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any, Literal, TypeGuard

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from app.metrics.retention import MIN_AGGREGATE_DAYS, MIN_RAW_DAYS
from app.schemas.capabilities import Capability
from app.schemas.domain import Address, RegexAliasTarget, SettingScalar

SCHEMA_VERSION = 1
STAGE_PERMISSION = "config.stage"
_MIN_DMS_VERSION = "17"

_PLACEHOLDERS = {
    "address": r"[a-z0-9._%+\-]{1,64}@[a-z0-9.\-]+",
    "alias": r"@?[a-z0-9._%+\-]*@[a-z0-9.\-]+",
    "domain": r"[a-z0-9.\-]+",
    "pattern": r"\S{1,512}",
}

KEY_DOMAIN_EXISTS = "domain.<domain>.exists"
KEY_MAILBOX_EXISTS = "mailbox.<address>.exists"
KEY_MAILBOX_CREDENTIAL = "mailbox.<address>.password_hash"
KEY_MAILBOX_QUOTA = "mailbox.<address>.quota"
KEY_ALIAS_TARGETS = "alias.<alias>.targets"
KEY_REGEX_ALIAS_TARGETS = "regex-alias.<pattern>.targets"
KEY_METRICS_RAW_DAYS = "metrics.retention.raw_days"
KEY_METRICS_AGGREGATE_DAYS = "metrics.retention.aggregate_days"
KEY_MESSAGE_SIZE_LIMIT = "mail.message_size_limit"
KEY_MAILBOX_SIZE_LIMIT = "mail.mailbox_size_limit"
KEY_SRS_EXCLUDE_DOMAINS = "forwarding.srs.exclude_domains"
KEY_RELAY_DEFAULT_HOST = "relay.default_host"
KEY_PFLOGSUMM_TRIGGER = "reports.pflogsumm.trigger"
KEY_PFLOGSUMM_RECIPIENT = "reports.pflogsumm.recipient"
KEY_PFLOGSUMM_SENDER = "reports.pflogsumm.sender"
KEY_LOGWATCH_INTERVAL = "reports.logwatch.interval"
KEY_LOGWATCH_RECIPIENT = "reports.logwatch.recipient"
KEY_LOGWATCH_SENDER = "reports.logwatch.sender"
KEY_REPORT_RECIPIENT = "reports.recipient"
KEY_REPORT_SENDER = "reports.sender"
KEY_LOGROTATE_INTERVAL = "logs.rotation.interval"
KEY_LOGROTATE_COUNT = "logs.rotation.count"
KEY_HFILTER = "spam.hfilter.enabled"
KEY_HFILTER_SCORE = "spam.hfilter.hostname_unknown_score"
KEY_MARK_SPAM_AS_READ = "spam.mark_as_read.enabled"
KEY_REJECT_UNKNOWN_HOSTNAME = "smtp.reject_unknown_client_hostname.enabled"
# DMS 17.0.0 names two report recipients "address(es)" (lists here) and REPORT_RECIPIENT singular.
REPORT_RECIPIENT_LIST_KEYS = frozenset({KEY_PFLOGSUMM_RECIPIENT, KEY_LOGWATCH_RECIPIENT})
REPORT_ADDRESS_KEYS = frozenset({KEY_PFLOGSUMM_SENDER, KEY_LOGWATCH_SENDER, KEY_REPORT_RECIPIENT, KEY_REPORT_SENDER})
# LONG_MAX on a 64-bit platform, the upper bound postconf(5) documents for both size limits.
_LONG_MAX = 9223372036854775807
# Read by the Manager itself; an apply stores them without a DMS step.
MANAGER_INTERNAL_KEYS = frozenset({KEY_METRICS_RAW_DAYS, KEY_METRICS_AGGREGATE_DAYS})
_TEMPLATE_PLACEHOLDER = re.compile(r"<([a-z]+)>")


def logical_key(template: str, value: str) -> str:
    """Fill the placeholder of a single-placeholder Logical_Key template such as ``mailbox.<address>.exists``."""
    return _TEMPLATE_PLACEHOLDER.sub(lambda _: value, template, count=1)


def template_value(template: str, key: str) -> str | None:
    """The placeholder value when ``key`` is an instance of the single-placeholder ``template``, else None."""
    head, tail = _TEMPLATE_PLACEHOLDER.split(template, maxsplit=1)[::2]
    if len(key) > len(head) + len(tail) and key.startswith(head) and key.endswith(tail):
        return key[len(head) : len(key) - len(tail)]
    return None


class SettingType(StrEnum):
    BOOLEAN = "boolean"
    INTEGER = "integer"
    ENUM = "enum"
    STRING = "string"
    STRING_LIST = "string_list"


class ApplyClass(StrEnum):
    """How a setting or operation takes effect (Requirement 45.1)."""

    RUNTIME_CHANGE = "runtime_change"
    SERVICE_RELOAD = "service_reload"
    # Start settings: the executor applies them through the group wrapper and restarts the affected programs.
    MAIL_SERVER_RESTART = "mail_server_restart"
    OPERATIONAL_ACTION = "operational_action"
    UNSUPPORTED = "unsupported"


class Restriction(StrEnum):
    """Why a visible setting cannot be staged: the setup fixes it, or no verified path exists."""

    PROFILE_FIXED = "profile_fixed"
    UNSUPPORTED = "unsupported"


class UnknownSettingError(KeyError):
    """The key is not managed by the registry."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class SettingValueError(ValueError):
    """A value violates the definition of its setting."""

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(f"{key}: {reason}")
        self.key = key
        self.reason = reason


class Condition(BaseModel):
    """A value test on one key; ``negate`` means "is set to anything else", and a missing key never holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    equals: SettingScalar
    negate: bool = False

    def holds(self, value: object) -> bool:
        return value is not _MISSING and value is not None and (value == self.equals) is not self.negate


class Dependency(BaseModel):
    """If ``when`` holds, ``requires`` must hold as well."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    when: Condition
    requires: Condition
    reason: str


class DependencyViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    requires_key: str
    reason: str


class Constraint(BaseModel):
    """A relation between the values of several settings; ``keys`` is (mailbox limit, message limit)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["mailbox_zero_or_at_least_message"]
    keys: tuple[str, str]
    reason: str


class ConstraintViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    keys: tuple[str, ...]
    reason: str


class SettingDefinition(BaseModel):
    """One managed setting; ``key`` is a Logical_Key or a template with ``<placeholder>`` segments."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    type: SettingType
    description: str
    default: SettingScalar | None = None
    allowed_values: list[str] | None = None
    minimum: int | None = None
    maximum: int | None = None
    max_length: int | None = None
    dependencies: list[Dependency] = Field(default_factory=list)
    constraints: list[Constraint] = Field(default_factory=list)
    group: str | None = None
    required_permission: str = STAGE_PERMISSION
    sensitive: bool = False
    capabilities: list[Capability] = Field(default_factory=list)
    apply_class: ApplyClass
    readable_actual: bool
    min_dms_version: str = _MIN_DMS_VERSION
    restriction: Restriction | None = None
    restriction_reason: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> SettingDefinition:
        if (self.restriction is None) != (self.restriction_reason is None):
            raise ValueError(_RESTRICTION_REASON)
        if (self.restriction is None) == (self.apply_class is ApplyClass.UNSUPPORTED):
            raise ValueError(_RESTRICTION_CLASS)
        if self.type is SettingType.ENUM and not self.allowed_values:
            raise ValueError(_ENUM_WITHOUT_VALUES)
        if self.default is not None:
            self.validate_value(self.default)
        return self

    def validate_value(self, value: object) -> SettingScalar:
        """Return the value when it matches the definition, else raise SettingValueError."""
        if self.type is SettingType.BOOLEAN:
            return _expect(self.key, value, bool, "a boolean")
        if self.type is SettingType.INTEGER:
            number = _expect(self.key, value, int, "an integer")
            if self.minimum is not None and number < self.minimum:
                raise SettingValueError(self.key, f"must be at least {self.minimum}")
            if self.maximum is not None and number > self.maximum:
                raise SettingValueError(self.key, f"must be at most {self.maximum}")
            return number
        if self.type is SettingType.ENUM:
            text = _expect(self.key, value, str, "a string")
            if text not in (self.allowed_values or []):
                raise SettingValueError(self.key, f"must be one of {', '.join(self.allowed_values or [])}")
            return text
        if self.type is SettingType.STRING:
            text = _expect(self.key, value, str, "a string")
            if not text or (self.max_length is not None and len(text) > self.max_length):
                limit = "" if self.max_length is None else f" of at most {self.max_length} characters"
                raise SettingValueError(self.key, f"must be a non-empty string{limit}")
            _check_string_format(self.key, text)
            return text
        items = _expect(self.key, value, list, "a list of strings")
        if not all(isinstance(item, str) and item for item in items):
            raise SettingValueError(self.key, "must be a list of non-empty strings")
        validator = _TARGET_VALIDATORS.get(self.key)
        if validator is not None and not all(_accepts(validator, item) for item in items):
            raise SettingValueError(self.key, "must be a list of valid target addresses")
        _check_list_format(self.key, items)
        return items


_RELAY_HOST_MESSAGE = (
    "must be a lowercase host name or an address in [brackets], with an optional :port from 1 to 65535"
)
_ENUM_WITHOUT_VALUES = "an enum setting needs allowed_values"
_RESTRICTION_REASON = "a restriction and its reason belong together"
_RESTRICTION_CLASS = "a restricted setting has the apply class unsupported, and only a restricted setting does"
_ADDRESS_TARGET = TypeAdapter(Address)
_REGEX_TARGET = TypeAdapter(RegexAliasTarget)
# A regex alias target may also carry back-references; a plain alias target may not.
_TARGET_VALIDATORS: dict[str, tuple[TypeAdapter[str], ...]] = {
    KEY_ALIAS_TARGETS: (_ADDRESS_TARGET,),
    KEY_REGEX_ALIAS_TARGETS: (_ADDRESS_TARGET, _REGEX_TARGET),
}


# DMS puts the comma list into a sed replacement: plain lowercase domain names only, and the text fits one file.
_DOMAIN_NAME = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*")
_DOMAIN_LIST_TEXT_MAX = 256


def _check_domain_list(key: str, items: list[str]) -> None:
    if not all(_DOMAIN_NAME.fullmatch(item) for item in items):
        raise SettingValueError(key, "must be a list of lowercase domain names")
    if len(set(items)) != len(items):
        raise SettingValueError(key, "must not name a domain twice")
    if len(",".join(items)) > _DOMAIN_LIST_TEXT_MAX:
        raise SettingValueError(key, f"must fit into {_DOMAIN_LIST_TEXT_MAX} characters as a comma list")


# A report address reaches a mail command and a start-set value file: no leading '-' (an option), no quote, no space,
# no '%' (source route), lowercase only. The domain follows the same rule as every other domain of the registry.
_REPORT_LOCAL_PART = re.compile(r"[a-z0-9][a-z0-9._+\-]{0,63}")
_REPORT_ADDRESS_MAX = 254
_REPORT_RECIPIENTS_MAX = 10
_REPORT_RECIPIENTS_TEXT_MAX = 256


def _is_report_address(text: str) -> bool:
    local, separator, domain = text.partition("@")
    return (
        bool(separator)
        and len(text) <= _REPORT_ADDRESS_MAX
        and _REPORT_LOCAL_PART.fullmatch(local) is not None
        and _DOMAIN_NAME.fullmatch(domain) is not None
    )


def _check_string_format(key: str, text: str) -> None:
    if key == KEY_RELAY_DEFAULT_HOST:
        _check_relay_host(key, text)
    elif key in REPORT_ADDRESS_KEYS:
        _check_report_address(key, text)


def _check_list_format(key: str, items: list[str]) -> None:
    if key == KEY_SRS_EXCLUDE_DOMAINS:
        _check_domain_list(key, items)
    elif key in REPORT_RECIPIENT_LIST_KEYS:
        _check_report_recipients(key, items)


def _check_report_address(key: str, text: str) -> None:
    if not _is_report_address(text):
        raise SettingValueError(key, "must be one lowercase e-mail address")


def _check_report_recipients(key: str, items: list[str]) -> None:
    if not all(_is_report_address(item) for item in items):
        raise SettingValueError(key, "must be a list of lowercase e-mail addresses")
    if len(set(items)) != len(items):
        raise SettingValueError(key, "must not name an address twice")
    if len(items) > _REPORT_RECIPIENTS_MAX or len(",".join(items)) > _REPORT_RECIPIENTS_TEXT_MAX:
        raise SettingValueError(
            key, f"must hold at most {_REPORT_RECIPIENTS_MAX} addresses within {_REPORT_RECIPIENTS_TEXT_MAX} characters"
        )


# Postfix relayhost syntax: host, host:port, [host], [host]:port, [address]:port; the port is a number.
_RELAY_HOST = re.compile(r"(?:\[(?P<bracketed>[^\[\]]+)\]|(?P<plain>[^\[\]:]+))(?::(?P<port>[1-9][0-9]{0,4}))?")
_ADDRESS_TEXT = re.compile(r"[0-9a-f.:]+")
_PORT_MAX = 65535


def _check_relay_host(key: str, text: str) -> None:
    match = _RELAY_HOST.fullmatch(text)
    if match is None or (match["port"] is not None and int(match["port"]) > _PORT_MAX):
        raise SettingValueError(key, _RELAY_HOST_MESSAGE)
    host = match["plain"] or match["bracketed"]
    # Text made of digits and dots, or with a colon, has to be an address, never a host name.
    looks_numeric = ":" in host or host.replace(".", "").isdigit()
    if not (_is_address(host) if looks_numeric else _DOMAIN_NAME.fullmatch(host)):
        raise SettingValueError(key, _RELAY_HOST_MESSAGE)


def _is_address(text: str | None) -> bool:
    """A lowercase IPv4 or IPv6 address; a scope id is refused."""
    if text is None or not _ADDRESS_TEXT.fullmatch(text):
        return False
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _accepts(validators: tuple[TypeAdapter[str], ...], item: object) -> bool:
    for validator in validators:
        try:
            validator.validate_python(item, strict=True)
        except ValidationError:
            continue
        return True
    return False


def _is_number(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _expect[T](key: str, value: object, expected: type[T], description: str) -> T:
    # bool is a subclass of int: an integer setting must not accept True.
    if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
        raise SettingValueError(key, f"must be {description}")
    return value


def _template_pattern(template: str) -> re.Pattern[str]:
    pieces: list[str] = []
    position = 0
    for match in _TEMPLATE_PLACEHOLDER.finditer(template):
        pieces.append(re.escape(template[position : match.start()]))
        pieces.append(f"(?P<{match.group(1)}>{_PLACEHOLDERS[match.group(1)]})")
        position = match.end()
    pieces.append(re.escape(template[position:]))
    return re.compile("".join(pieces))


class SettingsRegistry:
    """Lookup, validation and dependency checks over a fixed set of definitions."""

    def __init__(self, definitions: tuple[SettingDefinition, ...]) -> None:
        keys = [definition.key for definition in definitions]
        if len(set(keys)) != len(keys):
            raise ValueError(_DUPLICATE_KEYS)
        self._definitions = {definition.key: definition for definition in definitions}
        self._templates = [
            (_template_pattern(definition.key), definition)
            for definition in definitions
            if _TEMPLATE_PLACEHOLDER.search(definition.key)
        ]
        self._constraints = tuple(c for definition in definitions for c in definition.constraints)
        for constraint in self._constraints:
            if any(key not in self._definitions or self._definitions[key].default is None for key in constraint.keys):
                raise ValueError(_CONSTRAINT_KEYS)

    @property
    def definitions(self) -> tuple[SettingDefinition, ...]:
        return tuple(self._definitions.values())

    def lookup(self, key: str) -> tuple[SettingDefinition, dict[str, str]]:
        """Return the definition of a Logical_Key and the values of its placeholders."""
        if key in self._definitions:
            return self._definitions[key], {}
        for pattern, definition in self._templates:
            match = pattern.fullmatch(key)
            if match:
                return definition, match.groupdict()
        raise UnknownSettingError(key)

    def validate(self, key: str, value: object) -> SettingScalar:
        """Validate a value for a Logical_Key; unmanaged keys are rejected (Requirement 39.13)."""
        definition, _ = self.lookup(key)
        return definition.validate_value(value)

    def check_dependencies(self, values: Mapping[str, SettingScalar]) -> list[DependencyViolation]:
        """Report violated dependencies of the given effective values (Requirement 40.5)."""
        violations: list[DependencyViolation] = []
        for key in values:
            definition, _ = self.lookup(key)
            for dependency in definition.dependencies:
                if not dependency.when.holds(values.get(dependency.when.key, _MISSING)):
                    continue
                if not dependency.requires.holds(values.get(dependency.requires.key, _MISSING)):
                    violations.append(
                        DependencyViolation(key=key, requires_key=dependency.requires.key, reason=dependency.reason)
                    )
        return violations

    def check_constraints(self, values: Mapping[str, SettingScalar]) -> list[ConstraintViolation]:
        """Report violated relations between the given values; a key without a value counts as its default."""
        violations: list[ConstraintViolation] = []
        for constraint in self._constraints:
            if not any(key in values for key in constraint.keys):
                continue
            mailbox, message = (values.get(key, self._definitions[key].default) for key in constraint.keys)
            # A value of another type is a validation error, reported by validate(), not a constraint.
            if not (_is_number(mailbox) and _is_number(message)):
                continue
            if mailbox != 0 and not (message > 0 and mailbox >= message):
                violations.append(
                    ConstraintViolation(kind=constraint.kind, keys=constraint.keys, reason=constraint.reason)
                )
        return violations

    def coupled_keys(self, keys: Iterable[str]) -> list[tuple[str, ...]]:
        """The key groups of constraints that the given keys cover completely."""
        present = set(keys)
        return [constraint.keys for constraint in self._constraints if present.issuperset(constraint.keys)]

    def export_schema(self) -> dict[str, Any]:
        """Machine-readable form for ``settings/settings-schema.json`` (Requirement 10.5)."""
        return {
            "schema_version": SCHEMA_VERSION,
            "title": "Settings_Schema",
            "settings": [definition.model_dump(mode="json", exclude_none=True) for definition in self.definitions],
        }


_DUPLICATE_KEYS = "duplicate setting keys"
_CONSTRAINT_KEYS = "a constraint names only defined settings that have a default"
_MISSING = object()


FIXED_BY_PROFILE_REASON = "The setup fixes this service."
_NOT_MANAGED_DKIM = "Needs OpenDKIM keys, which the manager does not manage."
_NOT_MANAGED_FETCH = "The manager does not manage its configuration files."
_NO_PORTS = "Compose does not publish its ports (decision E3)."
_NO_CAPABILITY = "Compose does not grant the container the right it needs (decision E3)."


_SERVICE_KEY = re.compile(r"services\.([a-z0-9_]+)\.enabled")


def service_key(name: str) -> str:
    """Logical key of the switch of the service ``name``."""
    return f"services.{name}.enabled"


def service_name(key: str) -> str | None:
    """The service name when ``key`` is a service switch, else None."""
    match = _SERVICE_KEY.fullmatch(key)
    return match.group(1) if match else None


def _service(
    name: str,
    description: str,
    *,
    default: bool,
    changeable: bool = False,
    restricted: tuple[Restriction, str] = (Restriction.PROFILE_FIXED, FIXED_BY_PROFILE_REASON),
) -> SettingDefinition:
    if changeable:
        return SettingDefinition(
            key=service_key(name),
            type=SettingType.BOOLEAN,
            description=description,
            default=default,
            capabilities=[Capability.START_SETTINGS],
            apply_class=ApplyClass.MAIL_SERVER_RESTART,
            readable_actual=False,
            group="services",
        )
    return SettingDefinition(
        key=service_key(name),
        type=SettingType.BOOLEAN,
        description=description,
        default=default,
        capabilities=[Capability.SERVICE_PROFILE],
        apply_class=ApplyClass.UNSUPPORTED,
        readable_actual=False,
        group="services",
        restriction=restricted[0],
        restriction_reason=restricted[1],
    )


def _requires_rspamd(key: str, reason: str) -> Dependency:
    return Dependency(
        when=Condition(key=key, equals=True),
        requires=Condition(key="services.rspamd.enabled", equals=True),
        reason=reason,
    )


_UNSUPPORTED = Restriction.UNSUPPORTED
SERVICE_DEFINITIONS: tuple[SettingDefinition, ...] = (
    _service("rspamd", "Spam filter", default=True),
    _service("opendkim", "DKIM signing", default=False, restricted=(_UNSUPPORTED, _NOT_MANAGED_DKIM)),
    _service("opendmarc", "DMARC verification", default=False),
    _service("policyd_spf", "SPF policy checks", default=False),
    _service("amavis", "Amavis content filter", default=False),
    _service("spamassassin", "SpamAssassin", default=False),
    _service("postgrey", "Postgrey greylisting", default=False, changeable=True),
    _service("clamav", "ClamAV virus scanner", default=False, changeable=True),
    _service("fail2ban", "Fail2ban", default=False, restricted=(_UNSUPPORTED, _NO_CAPABILITY)),
    _service(
        "imap",
        "IMAP access",
        default=True,
        restricted=(Restriction.PROFILE_FIXED, "IMAP stays active: the quota query and the health check use it."),
    ),
    _service("pop3", "POP3 access", default=False, restricted=(_UNSUPPORTED, _NO_PORTS)),
    _service("managesieve", "Sieve filter management", default=False, restricted=(_UNSUPPORTED, _NO_PORTS)),
    _service("fetchmail", "Remote mail fetching", default=False, restricted=(_UNSUPPORTED, _NOT_MANAGED_FETCH)),
    _service("getmail", "Remote mail fetching", default=False, restricted=(_UNSUPPORTED, _NOT_MANAGED_FETCH)),
)

DEFINITIONS: tuple[SettingDefinition, ...] = (
    *SERVICE_DEFINITIONS,
    SettingDefinition(
        key="dkim.signing.engine",
        type=SettingType.ENUM,
        description="Component that signs outgoing mail with DKIM.",
        default="rspamd",
        allowed_values=["opendkim", "rspamd"],
        dependencies=[
            Dependency(
                when=Condition(key="dkim.signing.engine", equals="opendkim"),
                requires=Condition(key="services.opendkim.enabled", equals=True),
                reason="DKIM signing by OpenDKIM needs the OpenDKIM service",
            ),
            Dependency(
                when=Condition(key="dkim.signing.engine", equals="rspamd"),
                requires=Condition(key="services.rspamd.enabled", equals=True),
                reason="DKIM signing by Rspamd needs the Rspamd service",
            ),
        ],
        capabilities=[Capability.SERVICE_PROFILE],
        apply_class=ApplyClass.UNSUPPORTED,
        readable_actual=False,
        restriction=_UNSUPPORTED,
        restriction_reason=_NOT_MANAGED_DKIM,
    ),
    SettingDefinition(
        key="spam.greylisting.enabled",
        type=SettingType.BOOLEAN,
        description="Greylisting of unknown senders by the spam filter.",
        default=False,
        dependencies=[_requires_rspamd("spam.greylisting.enabled", "greylisting is a function of Rspamd")],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key="spam.learning.auto.enabled",
        type=SettingType.BOOLEAN,
        description=(
            "Automatic spam learning. Off initially: the mail server learns into one database shared by all mailboxes."
        ),
        default=False,
        dependencies=[_requires_rspamd("spam.learning.auto.enabled", "automatic learning is a function of Rspamd")],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key="spam.move_to_junk.enabled",
        type=SettingType.BOOLEAN,
        description="Deliver mail the spam filter marks as spam into the Junk folder instead of the inbox.",
        default=True,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key="spam.check_authenticated.enabled",
        type=SettingType.BOOLEAN,
        description=(
            "Also run the spam filter on mail from authenticated senders. Off by default: it can mark mail from your "
            "own users as spam."
        ),
        default=False,
        dependencies=[
            _requires_rspamd(
                "spam.check_authenticated.enabled", "checking authenticated senders is a function of Rspamd"
            )
        ],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key=KEY_HFILTER,
        type=SettingType.BOOLEAN,
        description=(
            "Score mail whose sending server has no resolvable host name or a suspicious one. On by default in the "
            "mail server."
        ),
        default=True,
        dependencies=[_requires_rspamd(KEY_HFILTER, "the host name filter is a function of Rspamd")],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key=KEY_HFILTER_SCORE,
        type=SettingType.INTEGER,
        description=(
            "Spam score added to mail from a server whose host name cannot be resolved. A whole number from 0 to 20; "
            "a higher score makes such mail more likely to be treated as spam. Only with the host name filter on."
        ),
        default=6,
        minimum=0,
        maximum=20,
        dependencies=[
            Dependency(
                when=Condition(key=KEY_HFILTER_SCORE, equals=6, negate=True),
                requires=Condition(key=KEY_HFILTER, equals=True),
                reason="the score only acts while the host name filter is on",
            ),
            Dependency(
                when=Condition(key=KEY_HFILTER_SCORE, equals=6, negate=True),
                requires=Condition(key="services.rspamd.enabled", equals=True),
                reason="the host name filter is a function of Rspamd",
            ),
        ],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key=KEY_MARK_SPAM_AS_READ,
        type=SettingType.BOOLEAN,
        description=(
            "Mark mail the spam filter flags as spam as already read, so it does not raise the unread count. "
            "Off by default."
        ),
        default=False,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="spam",
    ),
    SettingDefinition(
        key="security.sender_spoof_protection.enabled",
        type=SettingType.BOOLEAN,
        description=(
            "Reject mail from an authenticated user whose sender address is not one of the user's own addresses or "
            "aliases. DMS documents a limitation for plus addresses (address extensions) while it is on. Not yet "
            "verified against the mail server: gate check SS-11 has not run."
        ),
        default=False,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="security",
    ),
    SettingDefinition(
        key="tls.level",
        type=SettingType.ENUM,
        description=(
            "Cipher profile of the mail server's TLS: modern is the stricter one, intermediate accepts a wider set of "
            "ciphers for older clients. Not yet verified against the mail server: gate check SS-11 has not run."
        ),
        default="modern",
        allowed_values=["modern", "intermediate"],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="security",
    ),
    SettingDefinition(
        key="smtp.dnsbl.enabled",
        type=SettingType.BOOLEAN,
        description="Check connecting servers against DNS block lists and reject listed ones.",
        default=False,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="delivery",
    ),
    SettingDefinition(
        key=KEY_REJECT_UNKNOWN_HOSTNAME,
        type=SettingType.BOOLEAN,
        description=(
            "Refuse mail from servers whose IP address has no valid reverse DNS name; the sending server is told to "
            "try again later. Off by default."
        ),
        default=False,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="delivery",
    ),
    SettingDefinition(
        key="smtp.postscreen.action",
        type=SettingType.ENUM,
        description=(
            "What the SMTP pre-screen does with a client that fails its tests: enforce rejects the mail, drop ends the "
            "connection at once, ignore only logs the failure and lets the mail through."
        ),
        default="enforce",
        allowed_values=["enforce", "drop", "ignore"],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="delivery",
    ),
    SettingDefinition(
        key="forwarding.srs.enabled",
        type=SettingType.BOOLEAN,
        description=(
            "Rewrite the envelope sender of mail the server forwards to an external address (SRS), so the receiving "
            "server's SPF check still passes. Needs the persistent mail state directory: the mail server keeps its "
            "SRS secret there, and a restore without it creates a new secret, so earlier rewritten senders can no "
            "longer be verified. Not yet verified against the mail server: gate check SS-12 has not run."
        ),
        default=False,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="forwarding",
    ),
    SettingDefinition(
        key=KEY_SRS_EXCLUDE_DOMAINS,
        type=SettingType.STRING_LIST,
        description=(
            "Domains whose mail is forwarded without envelope rewriting, such as other domains of this server. "
            "Lowercase domain names; an empty list rewrites for every domain. Only with SRS enabled."
        ),
        default=[],
        dependencies=[
            Dependency(
                when=Condition(key=KEY_SRS_EXCLUDE_DOMAINS, equals=[], negate=True),
                requires=Condition(key="forwarding.srs.enabled", equals=True),
                reason="the SRS exclusion list only acts while SRS is enabled",
            )
        ],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="forwarding",
    ),
    SettingDefinition(
        key="forwarding.srs.sender_classes",
        type=SettingType.ENUM,
        description=(
            "Which sender addresses SRS rewrites: the envelope sender only (the default), the header sender only, or "
            "both. Not yet verified against the mail server: gate check SS-12 has not run."
        ),
        default="envelope_sender",
        allowed_values=["envelope_sender", "header_sender", "envelope_sender,header_sender"],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="forwarding",
    ),
    SettingDefinition(
        key=KEY_RELAY_DEFAULT_HOST,
        type=SettingType.STRING,
        description=(
            "Smarthost that relays all outgoing mail, as host, host:port, [host] or [host]:port; brackets skip the "
            "MX lookup. Without a value the server delivers directly. Relay credentials are not managed here: this "
            "relay is reached without a login. Not yet verified against the mail server: gate check SS-13 has not run."
        ),
        max_length=255,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="delivery",
    ),
    SettingDefinition(
        key=KEY_PFLOGSUMM_TRIGGER,
        type=SettingType.ENUM,
        description=(
            "When the mail server mails its mail log summary: daily_cron sends the previous day's "
            "report every day, logrotate sends a report when the mail log is rotated (see the rotation interval). "
            "Without a value no report is "
            "sent. Not yet verified against the mail server: gate check SS-15B has not run."
        ),
        allowed_values=["daily_cron", "logrotate"],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_PFLOGSUMM_RECIPIENT,
        type=SettingType.STRING_LIST,
        description=(
            "Who receives the mail log summary; an empty list sends it to the postmaster address. Lowercase "
            "e-mail addresses. The separator between several addresses is not yet verified against the mail server: "
            "gate check SS-15A has not run."
        ),
        default=[],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_PFLOGSUMM_SENDER,
        type=SettingType.STRING,
        description=(
            "Sender address of the mail log summary; without a value the general report sender is used. "
            "One lowercase e-mail address."
        ),
        max_length=_REPORT_ADDRESS_MAX,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_LOGWATCH_INTERVAL,
        type=SettingType.ENUM,
        description=(
            "How often the mail server mails its logwatch report: none sends none, daily or weekly sends one at that "
            "interval. Not yet verified against the mail server: gate check SS-15B has not run."
        ),
        default="none",
        allowed_values=["none", "daily", "weekly"],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_LOGWATCH_RECIPIENT,
        type=SettingType.STRING_LIST,
        description=(
            "Who receives the logwatch report; an empty list uses the general report recipient or the postmaster "
            "address. Lowercase e-mail addresses. The separator between several addresses is not yet verified against "
            "the mail server: gate check SS-15A has not run."
        ),
        default=[],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_LOGWATCH_SENDER,
        type=SettingType.STRING,
        description=(
            "Sender address of the logwatch report; without a value the general report sender is used. "
            "One lowercase e-mail address."
        ),
        max_length=_REPORT_ADDRESS_MAX,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_REPORT_RECIPIENT,
        type=SettingType.STRING,
        description=(
            "General recipient of the reports; without a value the postmaster address receives them. "
            "One lowercase e-mail address."
        ),
        max_length=_REPORT_ADDRESS_MAX,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_REPORT_SENDER,
        type=SettingType.STRING,
        description=(
            "General sender of the reports; without a value the mail server uses its own default. "
            "One lowercase e-mail address."
        ),
        max_length=_REPORT_ADDRESS_MAX,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_LOGROTATE_INTERVAL,
        type=SettingType.ENUM,
        description=(
            "How often the mail server rotates its own service logs. The output that Docker collects with "
            "'docker logs' is not rotated by this. The same interval sets when the mail log summary is sent if "
            "it is tied to log rotation. Not yet verified against the mail server: gate check SS-15B has not run."
        ),
        default="weekly",
        allowed_values=["daily", "weekly", "monthly"],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_LOGROTATE_COUNT,
        type=SettingType.INTEGER,
        description=(
            "How many rotated log files the mail server keeps per service log. Not yet verified against the mail "
            "server: gate check SS-15B has not run."
        ),
        default=4,
        minimum=1,
        maximum=999,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="reports",
    ),
    SettingDefinition(
        key=KEY_MESSAGE_SIZE_LIMIT,
        type=SettingType.INTEGER,
        description=(
            "Maximum size of one message in bytes; 0 means no limit. The IMAP server applies the same value as its "
            "quota message size, rounded down to whole 1000000 bytes; values below 1000000 give 0 there. Too small "
            "a value loses bounce messages. The mail server accepts no mail while the free queue space is below 1.5 "
            "times this limit."
        ),
        default=10240000,
        minimum=0,
        maximum=_LONG_MAX,
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="delivery",
    ),
    SettingDefinition(
        key=KEY_MAILBOX_SIZE_LIMIT,
        type=SettingType.INTEGER,
        description=(
            "Default mailbox size in bytes; 0 means unlimited. With the IMAP server active it is the default quota "
            "of every mailbox without its own quota entry, rounded down to whole 1000000 bytes. A mailbox with its "
            "own quota entry keeps its own limit (DMS 17.0.0, gate SS-08). It must be 0 or at least the message size "
            "limit. The effect on running mail is not observable, so an applied value stays unverified."
        ),
        default=0,
        minimum=0,
        maximum=_LONG_MAX,
        constraints=[
            Constraint(
                kind="mailbox_zero_or_at_least_message",
                keys=(KEY_MAILBOX_SIZE_LIMIT, KEY_MESSAGE_SIZE_LIMIT),
                reason="the mailbox size limit must be 0 or at least the message size limit, which is then above 0",
            )
        ],
        capabilities=[Capability.START_SETTINGS],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        readable_actual=False,
        group="delivery",
    ),
    SettingDefinition(
        key=KEY_DOMAIN_EXISTS,
        type=SettingType.BOOLEAN,
        description="Whether a domain is managed; true creates it, false removes it.",
        capabilities=[Capability.DOMAIN_LISTING],
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=False,
    ),
    SettingDefinition(
        key=KEY_MAILBOX_EXISTS,
        type=SettingType.BOOLEAN,
        description="Whether a mailbox exists; true creates it, false removes it.",
        capabilities=[Capability.MAILBOX_MANAGEMENT],
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=True,
    ),
    SettingDefinition(
        key=KEY_MAILBOX_CREDENTIAL,
        type=SettingType.STRING,
        description="Target password hash of a mailbox; write-only, never shown in a diff or response.",
        max_length=512,
        sensitive=True,
        capabilities=[Capability.CREDENTIAL_CHANGE],
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=False,
    ),
    SettingDefinition(
        key=KEY_MAILBOX_QUOTA,
        type=SettingType.INTEGER,
        description="Target quota of a mailbox in bytes; 0 means no limit.",
        default=0,
        minimum=0,
        capabilities=[Capability.QUOTA_TARGET],
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=True,
    ),
    SettingDefinition(
        key=KEY_ALIAS_TARGETS,
        type=SettingType.STRING_LIST,
        description="Target addresses of an alias, forwarding or catch-all (@domain); an empty list removes it.",
        capabilities=[Capability.ALIAS_MANAGEMENT],
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=True,
    ),
    SettingDefinition(
        key=KEY_REGEX_ALIAS_TARGETS,
        type=SettingType.STRING_LIST,
        description="Target addresses of a regular-expression alias; an empty list removes it.",
        capabilities=[Capability.ALIAS_MANAGEMENT],
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=True,
    ),
    SettingDefinition(
        key=KEY_METRICS_RAW_DAYS,
        type=SettingType.INTEGER,
        description=(
            "Days the Manager keeps raw dashboard samples (30 d range reads them); "
            "applied at the next hourly maintenance."
        ),
        default=30,
        minimum=MIN_RAW_DAYS,
        maximum=366,
        required_permission="settings.manage",
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=False,
    ),
    SettingDefinition(
        key=KEY_METRICS_AGGREGATE_DAYS,
        type=SettingType.INTEGER,
        description=(
            "Days the Manager keeps hourly and daily aggregates (1 y range); applied at the next hourly maintenance."
        ),
        default=366,
        minimum=MIN_AGGREGATE_DAYS,
        maximum=1830,
        required_permission="settings.manage",
        apply_class=ApplyClass.RUNTIME_CHANGE,
        readable_actual=False,
    ),
)


def default_registry() -> SettingsRegistry:
    """The registry of all settings the application manages."""
    return SettingsRegistry(DEFINITIONS)
