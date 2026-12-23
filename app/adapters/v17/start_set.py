#!/usr/bin/env python3
#
# app/adapters/v17/start_set.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The DMS 17 start set: every variable DMS must know before the first GUI session.

The variables are defined in app/adapters/v17/definitions.py; this module selects and checks them. The
manager validates them against the allowlist below and renders one value file per variable (see
`render_value_files`); the Privileged_Executor installs them (executor_start.py).
Text is parsed as data and never sourced. Verified against
ghcr.io/docker-mailserver/docker-mailserver:17.0.0 (tools/provisioning-integration/run.sh): DMS starts without any other
variable. ENABLE_QUOTAS needs no entry, DMS 17 enables it by default.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal

from app.adapters.v17.definitions import SERVICE_ENV, STARTING_PROPOSAL_ENV
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.schemas.domain import SettingScalar, ValueSource
from app.settings.registry import (
    KEY_HFILTER,
    KEY_HFILTER_SCORE,
    KEY_LOGROTATE_COUNT,
    KEY_LOGROTATE_INTERVAL,
    KEY_LOGWATCH_INTERVAL,
    KEY_LOGWATCH_RECIPIENT,
    KEY_LOGWATCH_SENDER,
    KEY_MAILBOX_SIZE_LIMIT,
    KEY_MARK_SPAM_AS_READ,
    KEY_MESSAGE_SIZE_LIMIT,
    KEY_PFLOGSUMM_RECIPIENT,
    KEY_PFLOGSUMM_SENDER,
    KEY_PFLOGSUMM_TRIGGER,
    KEY_REJECT_UNKNOWN_HOSTNAME,
    KEY_RELAY_DEFAULT_HOST,
    KEY_REPORT_RECIPIENT,
    KEY_REPORT_SENDER,
    KEY_SRS_EXCLUDE_DOMAINS,
    SettingsRegistry,
    SettingValueError,
    default_registry,
)

# One value file per start variable below the managed directory; DMS reads `<NAME>__FILE=<path>` at every start.
START_VALUE_DIR = "start"
DMS_MANAGED_MOUNT = f"{SHIPPED_RELEASE.config_root}/managed"
TLS_MOUNT = "/etc/dms-certs"
SSL_TYPE_MANUAL = "manual"
DMS_TIMEZONE = "Etc/UTC"
_HOSTNAME_VARIABLE = "OVERRIDE_HOSTNAME"
_TLS_VARIABLES = ("SSL_CERT_PATH", "SSL_KEY_PATH")
_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_VALUE = re.compile(r"^[A-Za-z0-9_.:@/\-]{0,256}$")
# Layer 3: DMS writes each value unmasked as NAME='VALUE' and sources that file: no quote, space or control byte.
_SHELL_SAFE = re.compile(r"[\x21-\x26\x28-\x7e]{1,256}")
# Layer 4: DMS evaluates size limits in bash arithmetic (a leading 0 is octal) and compares switches with -eq.
_SIZE_LIMIT_CHARSET = re.compile(r"0|[1-9][0-9]{0,18}")
_SWITCH_CHARSET = re.compile(r"[01]")
# Layer 4 for the enum variables: exactly the DMS values, so no other text reaches a value file.
_TLS_LEVEL_CHARSET = re.compile(r"modern|intermediate")
_POSTSCREEN_ACTION_CHARSET = re.compile(r"enforce|drop|ignore")
_SRS_SENDER_CLASSES_CHARSET = re.compile(r"envelope_sender|header_sender|envelope_sender,header_sender")
# A comma list of lowercase domain names; the registry validator is the stricter layer 1, this is layer 4.
_DOMAIN_LIST_CHARSET = re.compile(r"[a-z0-9.\-]+(,[a-z0-9.\-]+)*")
# DEFAULT_RELAY_HOST goes into postconf: host names and addresses, brackets and a port, never a login ('@') or a space.
_RELAY_HOST_CHARSET = re.compile(r"(\[[a-z0-9.:\-]+\]|[a-z0-9.\-]+)(:[1-9][0-9]{0,4})?")
# Report addresses: the registry validator is layer 1; this is layer 4. A recipient list is comma separated; DMS 17.0.0
# only calls it "address(es)", so the separator is UNPROVEN until gate check SS-15A has run (Requirement 10.2).
REPORT_RECIPIENT_SEPARATOR = ","
_REPORT_ADDRESS = r"[a-z0-9][a-z0-9._+\-]{0,63}@[a-z0-9.\-]+"
_REPORT_ADDRESS_CHARSET = re.compile(_REPORT_ADDRESS)
_REPORT_RECIPIENTS_CHARSET = re.compile(
    rf"{_REPORT_ADDRESS}({re.escape(REPORT_RECIPIENT_SEPARATOR)}{_REPORT_ADDRESS})*"
)
_PFLOGSUMM_TRIGGER_CHARSET = re.compile(r"daily_cron|logrotate")
_LOGWATCH_INTERVAL_CHARSET = re.compile(r"none|daily|weekly")
_LOGROTATE_INTERVAL_CHARSET = re.compile(r"daily|weekly|monthly")
_LOGROTATE_COUNT_CHARSET = re.compile(r"[1-9][0-9]{0,2}")
# The HFILTER score is a whole number from 0 to 20 without a sign: a negative score would whitelist senders.
_HFILTER_SCORE_CHARSET = re.compile(r"0|[1-9]|1[0-9]|20")
_OBSERVATION_EHLO_SIZE = "ehlo_size"


class StartValueError(ValueError):
    """A start variable name or value that must not reach a value file."""


@dataclass(frozen=True)
class Reset:
    """Marker for 'remove the value file', so DMS applies its own default."""


RESET = Reset()


def _shell_safe(text: str) -> bool:
    return _SHELL_SAFE.fullmatch(text) is not None


def _encode_integer(value: SettingScalar) -> str:
    return str(value)


def _decode_integer(text: str) -> SettingScalar:
    if not _SIZE_LIMIT_CHARSET.fullmatch(text):
        message = "an integer start value is plain decimal digits without a leading zero"
        raise StartValueError(message)
    return int(text)


def _encode_switch(value: SettingScalar) -> str:
    return "1" if value is True else "0"


def _decode_switch(text: str) -> SettingScalar:
    if not _SWITCH_CHARSET.fullmatch(text):
        message = "a switch start value is 0 or 1"
        raise StartValueError(message)
    return text == "1"


def _encode_text(value: SettingScalar) -> str:
    return str(value)


def _decode_text(text: str) -> SettingScalar:
    return text


def _decode_optional_text(text: str) -> SettingScalar | None:
    """DMS treats an empty DEFAULT_RELAY_HOST as no relay; the registry shows that as no value."""
    return text or None


def _encode_list(value: SettingScalar) -> str:
    return ",".join(value) if isinstance(value, list) else str(value)


def _decode_list(text: str) -> SettingScalar:
    return text.split(",") if text else []


def _encode_recipients(value: SettingScalar) -> str:
    return REPORT_RECIPIENT_SEPARATOR.join(value) if isinstance(value, list) else str(value)


def _decode_recipients(text: str) -> SettingScalar:
    return text.split(REPORT_RECIPIENT_SEPARATOR) if text else []


@cache
def _registry() -> SettingsRegistry:
    return default_registry()


@dataclass(frozen=True)
class StartVariable:
    """One Managed_Start_Variable: its Logical_Key, the file text codec, the validation and the DMS default."""

    logical_key: str
    name: str
    encode: Callable[[SettingScalar], str]
    decode: Callable[[str], SettingScalar | None]
    charset: re.Pattern[str]
    dms_default: str
    observation: Literal["none", "ehlo_size"] = "none"
    covers: str = ""
    # An empty value file is the DMS default (no relay, exclusion or report address) and so the way back to it.
    empty_resets: bool = False

    def check_text(self, text: str) -> None:
        """Layers 3 and 4: shell safety and the character set; an empty file needs `empty_resets`."""
        if text == "" and self.empty_resets:
            return
        if not _shell_safe(text) or not self.charset.fullmatch(text):
            message = f"start set value of {self.name} holds characters that are not allowed"
            raise StartValueError(message)

    def parse(self, text: str) -> SettingScalar | None:
        """The registry value of a file text; raises StartValueError for text that is not a valid value."""
        self.check_text(text)
        if text == "" and self.empty_resets:
            return self.decode(text)
        return self._validated(self.decode(text))

    def render(self, value: object) -> str:
        """The file text of a registry value after layers 1 to 5; nothing is returned for an invalid value."""
        validated = self._validated(value)
        text = self.encode(validated)
        self.check_text(text)
        if self.decode(text) != validated:
            message = f"the codec of {self.name} does not round-trip"
            raise RuntimeError(message)
        return text

    def file_text(self, value: object) -> str | None:
        """The file text of a value, or None for an empty list: it is DMS's own default and has no file."""
        return None if self._validated(value) == [] else self.render(value)

    def _validated(self, value: object) -> SettingScalar:
        try:
            return _registry().validate(self.logical_key, value)
        except SettingValueError as error:
            raise StartValueError(str(error)) from error


WIZARD_FIXED_VARIABLES = frozenset({_HOSTNAME_VARIABLE, "POSTMASTER_ADDRESS", "SSL_TYPE", "TZ", *_TLS_VARIABLES})
# The variables the manager changes after setup, one value file each, by DMS name.
MANAGED_START_VARIABLES: dict[str, StartVariable] = {
    variable.name: variable
    for variable in (
        StartVariable(
            KEY_MESSAGE_SIZE_LIMIT,
            "POSTFIX_MESSAGE_SIZE_LIMIT",
            _encode_integer,
            _decode_integer,
            _SIZE_LIMIT_CHARSET,
            "10240000",
            observation=_OBSERVATION_EHLO_SIZE,
            covers="The largest single message the SMTP service accepts, as announced in its greeting; not a quota",
        ),
        StartVariable(
            KEY_MAILBOX_SIZE_LIMIT,
            "POSTFIX_MAILBOX_SIZE_LIMIT",
            _encode_integer,
            _decode_integer,
            _SIZE_LIMIT_CHARSET,
            "0",
        ),
        StartVariable(
            "spam.greylisting.enabled", "RSPAMD_GREYLISTING", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"
        ),
        StartVariable("services.clamav.enabled", "ENABLE_CLAMAV", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"),
        StartVariable(
            "services.postgrey.enabled", "ENABLE_POSTGREY", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"
        ),
        StartVariable(
            "services.fail2ban.enabled", "ENABLE_FAIL2BAN", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"
        ),
        StartVariable("services.pop3.enabled", "ENABLE_POP3", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"),
        StartVariable(
            "services.managesieve.enabled",
            "ENABLE_MANAGESIEVE",
            _encode_switch,
            _decode_switch,
            _SWITCH_CHARSET,
            "0",
        ),
        StartVariable(
            "spam.learning.auto.enabled", "RSPAMD_LEARN", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"
        ),
        StartVariable(
            "spam.move_to_junk.enabled", "MOVE_SPAM_TO_JUNK", _encode_switch, _decode_switch, _SWITCH_CHARSET, "1"
        ),
        StartVariable(
            "spam.check_authenticated.enabled",
            "RSPAMD_CHECK_AUTHENTICATED",
            _encode_switch,
            _decode_switch,
            _SWITCH_CHARSET,
            "0",
        ),
        StartVariable(
            "security.sender_spoof_protection.enabled",
            "SPOOF_PROTECTION",
            _encode_switch,
            _decode_switch,
            _SWITCH_CHARSET,
            "0",
        ),
        StartVariable("forwarding.srs.enabled", "ENABLE_SRS", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"),
        StartVariable(
            KEY_SRS_EXCLUDE_DOMAINS,
            "SRS_EXCLUDE_DOMAINS",
            _encode_list,
            _decode_list,
            _DOMAIN_LIST_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            "forwarding.srs.sender_classes",
            "SRS_SENDER_CLASSES",
            _encode_text,
            _decode_text,
            _SRS_SENDER_CLASSES_CHARSET,
            "envelope_sender",
        ),
        StartVariable(
            KEY_RELAY_DEFAULT_HOST,
            "DEFAULT_RELAY_HOST",
            _encode_text,
            _decode_optional_text,
            _RELAY_HOST_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_PFLOGSUMM_TRIGGER,
            "PFLOGSUMM_TRIGGER",
            _encode_text,
            _decode_optional_text,
            _PFLOGSUMM_TRIGGER_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_PFLOGSUMM_RECIPIENT,
            "PFLOGSUMM_RECIPIENT",
            _encode_recipients,
            _decode_recipients,
            _REPORT_RECIPIENTS_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_PFLOGSUMM_SENDER,
            "PFLOGSUMM_SENDER",
            _encode_text,
            _decode_optional_text,
            _REPORT_ADDRESS_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_LOGWATCH_INTERVAL,
            "LOGWATCH_INTERVAL",
            _encode_text,
            _decode_text,
            _LOGWATCH_INTERVAL_CHARSET,
            "none",
        ),
        StartVariable(
            KEY_LOGWATCH_RECIPIENT,
            "LOGWATCH_RECIPIENT",
            _encode_recipients,
            _decode_recipients,
            _REPORT_RECIPIENTS_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_LOGWATCH_SENDER,
            "LOGWATCH_SENDER",
            _encode_text,
            _decode_optional_text,
            _REPORT_ADDRESS_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_REPORT_RECIPIENT,
            "REPORT_RECIPIENT",
            _encode_text,
            _decode_optional_text,
            _REPORT_ADDRESS_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_REPORT_SENDER,
            "REPORT_SENDER",
            _encode_text,
            _decode_optional_text,
            _REPORT_ADDRESS_CHARSET,
            "",
            empty_resets=True,
        ),
        StartVariable(
            KEY_LOGROTATE_INTERVAL,
            "LOGROTATE_INTERVAL",
            _encode_text,
            _decode_text,
            _LOGROTATE_INTERVAL_CHARSET,
            "weekly",
        ),
        StartVariable(
            KEY_LOGROTATE_COUNT,
            "LOGROTATE_COUNT",
            _encode_integer,
            _decode_integer,
            _LOGROTATE_COUNT_CHARSET,
            "4",
        ),
        StartVariable(KEY_HFILTER, "RSPAMD_HFILTER", _encode_switch, _decode_switch, _SWITCH_CHARSET, "1"),
        StartVariable(
            KEY_HFILTER_SCORE,
            "RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE",
            _encode_integer,
            _decode_integer,
            _HFILTER_SCORE_CHARSET,
            "6",
        ),
        StartVariable(KEY_MARK_SPAM_AS_READ, "MARK_SPAM_AS_READ", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"),
        StartVariable("tls.level", "TLS_LEVEL", _encode_text, _decode_text, _TLS_LEVEL_CHARSET, "modern"),
        StartVariable("smtp.dnsbl.enabled", "ENABLE_DNSBL", _encode_switch, _decode_switch, _SWITCH_CHARSET, "0"),
        StartVariable(
            KEY_REJECT_UNKNOWN_HOSTNAME,
            "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME",
            _encode_switch,
            _decode_switch,
            _SWITCH_CHARSET,
            "0",
        ),
        StartVariable(
            "smtp.postscreen.action",
            "POSTSCREEN_ACTION",
            _encode_text,
            _decode_text,
            _POSTSCREEN_ACTION_CHARSET,
            "enforce",
        ),
    )
}
START_VARIABLE_BY_KEY: dict[str, StartVariable] = {v.logical_key: v for v in MANAGED_START_VARIABLES.values()}
PROFILE_FIXED_VARIABLES = frozenset(STARTING_PROPOSAL_ENV) - MANAGED_START_VARIABLES.keys()
# Service switches the wizard fixes: read for display and dependencies, never written (Property 4). The DMS
# default is what DMS applies to a missing variable (1 for these four), not the starting profile's 0.
_DMS_DEFAULT_ON = frozenset({"ENABLE_AMAVIS", "ENABLE_OPENDKIM", "ENABLE_OPENDMARC", "ENABLE_POLICYD_SPF"})
FIXED_SERVICE_VARIABLES: dict[str, StartVariable] = {
    f"services.{service}.enabled": StartVariable(
        f"services.{service}.enabled",
        name,
        _encode_switch,
        _decode_switch,
        _SWITCH_CHARSET,
        "1" if name in _DMS_DEFAULT_ON else "0",
    )
    for service, name in SERVICE_ENV.items()
    if name in PROFILE_FIXED_VARIABLES
}
ALLOWED_VARIABLES = WIZARD_FIXED_VARIABLES | PROFILE_FIXED_VARIABLES | frozenset(MANAGED_START_VARIABLES)


def v17_start_settings(
    *, ssl_type: str, tls_dir: str = TLS_MOUNT, postmaster: str, hostname: str | None = None
) -> dict[str, str]:
    """TLS, postmaster, the hostname DMS announces and the function profile of the starting proposal."""
    settings = {**STARTING_PROPOSAL_ENV, "SSL_TYPE": ssl_type, "POSTMASTER_ADDRESS": postmaster, "TZ": DMS_TIMEZONE}
    if hostname is not None:
        settings[_HOSTNAME_VARIABLE] = hostname
    if ssl_type == SSL_TYPE_MANUAL:
        settings["SSL_CERT_PATH"] = f"{tls_dir}/fullchain.pem"
        settings["SSL_KEY_PATH"] = f"{tls_dir}/privkey.pem"
    return settings


def _check_value(name: str, value: str) -> None:
    """A managed variable follows its own validator; every other one the shared character set plus layer 3."""
    variable = MANAGED_START_VARIABLES.get(name)
    if variable is not None:
        variable.parse(value)
    elif not _VALUE.fullmatch(value) or not _shell_safe(value):
        message = f"start set value of {name} holds characters that are not allowed"
        raise StartValueError(message)


def render_start_set(settings: Mapping[str, str]) -> str:
    """One NAME=value line per variable, sorted; names are allowlisted, values validated, nothing is quoted."""
    for name, value in settings.items():
        if not _NAME.fullmatch(name) or name not in ALLOWED_VARIABLES:
            message = f"start set name '{name}' is not allowed"
            raise StartValueError(message)
        _check_value(name, value)
        if name == "TZ" and value != DMS_TIMEZONE:
            message = f"start set TZ must be {DMS_TIMEZONE}"
            raise StartValueError(message)
    return "".join(f"{name}={settings[name]}\n" for name in sorted(settings))


def parse_start_set(text: str) -> dict[str, str]:
    """Strict data parser: NAME=value lines and # comments only; unknown, repeated or malformed lines raise."""
    settings: dict[str, str] = {}
    for number, line in enumerate(text.split("\n")[:-1] if text.endswith("\n") else text.split("\n"), 1):
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator:
            message = f"start set line {number} is not NAME=value"
            raise ValueError(message)
        if name in settings:
            message = f"start set names {name} twice"
            raise ValueError(message)
        settings[name] = value
    render_start_set(settings)
    return settings


def check_consistency(settings: Mapping[str, str], *, hostname: str, domain: str) -> list[str]:
    """What keeps the container hostname, the FQDN, the postmaster and the certificate paths from agreeing."""
    problems = []
    if settings.get(_HOSTNAME_VARIABLE) != hostname:
        problems.append(f"{_HOSTNAME_VARIABLE} is '{settings.get(_HOSTNAME_VARIABLE, '')}', expected '{hostname}'")
    if settings.get("POSTMASTER_ADDRESS") != f"postmaster@{domain}":
        problems.append(f"POSTMASTER_ADDRESS is not postmaster@{domain}")
    if settings.get("SSL_TYPE") == SSL_TYPE_MANUAL:
        problems.extend(f"{name} is missing for SSL_TYPE=manual" for name in _TLS_VARIABLES if name not in settings)
    return problems


def value_file_pointers() -> dict[str, str]:
    """The fixed `NAME__FILE` pointers Compose carries, as DMS sees the managed directory."""
    return {f"{name}__FILE": f"{DMS_MANAGED_MOUNT}/{START_VALUE_DIR}/{name}" for name in sorted(ALLOWED_VARIABLES)}


def render_value_files(settings: Mapping[str, str]) -> dict[str, str]:
    """Value file name below the managed directory to its content, one file per validated variable.

    The order is the commit order and a contract: every variable in name order, the hostname last. DMS stops
    without OVERRIDE_HOSTNAME but only warns about other missing files, so the hostname file must be the
    last one to appear; a half-written set then never starts DMS.
    """
    render_start_set(settings)
    if settings.get("TZ") != DMS_TIMEZONE:
        message = f"start set TZ must be {DMS_TIMEZONE}"
        raise ValueError(message)
    names = sorted(name for name in settings if name != _HOSTNAME_VARIABLE)
    if _HOSTNAME_VARIABLE in settings:
        names.append(_HOSTNAME_VARIABLE)
    return {f"{START_VALUE_DIR}/{name}": settings[name] for name in names}


def render_managed_values(changes: Mapping[str, SettingScalar | Reset]) -> list[tuple[str, str | None]]:
    """Logical_Key to (value file below the managed directory, text); None as text removes the file.

    Raises before returning any entry when one key is no managed start setting, including every variable
    the wizard or the starting profile fixes, or when one value is invalid.
    """
    entries: list[tuple[str, str | None]] = []
    for key, value in changes.items():
        variable = START_VARIABLE_BY_KEY.get(key)
        if variable is None:
            fixed = key in FIXED_SERVICE_VARIABLES
            message = f"{key} is fixed by the setup" if fixed else f"{key} is not a managed start setting"
            raise StartValueError(message)
        text = None if isinstance(value, Reset) else variable.file_text(value)
        entries.append((f"{START_VALUE_DIR}/{variable.name}", text))
    return entries


def write_order(before: Mapping[str, SettingScalar], target: Mapping[str, SettingScalar | Reset]) -> list[str] | None:
    """Greedy order of the keys in target so every intermediate state satisfies the registry constraints.

    Both mappings hold canonical values; a key missing in before counts as its default and a Reset in
    target as the default. Returns None when the greedy search finds no safe order, so no plan exists.
    """
    registry = _registry()

    def default(key: str) -> SettingScalar | None:
        return registry.lookup(key)[0].default

    resolved = {key: default(key) if isinstance(value, Reset) else value for key, value in target.items()}
    current = dict(before)
    remaining = list(resolved)
    order: list[str] = []
    while remaining:
        key = next(
            (
                candidate
                for candidate in remaining
                if current.get(candidate, default(candidate)) == resolved[candidate]
                or not registry.check_constraints({**current, candidate: resolved[candidate]})
            ),
            None,
        )
        if key is None:
            return None
        current[key] = resolved[key]
        order.append(key)
        remaining.remove(key)
    return order


def running_observation_contract() -> dict[str, Any]:
    """Per Logical_Key what a running mail server can show for it and what that proves, for the adapter contract."""
    return {
        "settings": {
            variable.logical_key: {"observation": variable.observation, "covers": variable.covers or None}
            for variable in MANAGED_START_VARIABLES.values()
        },
    }


def classify_value_source(name: str, text: str | None) -> ValueSource:
    """The Value_Source of a start variable from its value file text; None means the file is missing.

    Raises StartValueError for text that is not a valid value, an empty file included, because DMS would
    read it as its default while the manager never writes it.
    """
    if name in WIZARD_FIXED_VARIABLES or name in PROFILE_FIXED_VARIABLES:
        return ValueSource.PROFILE_FIXED
    variable = MANAGED_START_VARIABLES.get(name)
    if variable is None:
        message = f"start set name '{name}' is not allowed"
        raise StartValueError(message)
    if text is None:
        return ValueSource.NEVER_SET
    if variable.parse(text) == variable.decode(variable.dms_default):
        return ValueSource.EXPLICIT_DEFAULT
    return ValueSource.USER_OVERRIDE
