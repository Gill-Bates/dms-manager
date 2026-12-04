#!/usr/bin/env python3
#
# app/adapters/v17/start_set.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The DMS 17 start set: every variable DMS must know before the first GUI session.

The variables are defined in app/adapters/v17/definitions.py; this module selects and checks them. The
manager validates them against the allowlist below and writes one value file per variable (see
`render_value_files`); text is parsed as data and never sourced. Verified against
ghcr.io/docker-mailserver/docker-mailserver:17.0.0 (tools/provisioning-integration/run.sh): DMS starts without any other
variable. ENABLE_QUOTAS needs no entry, DMS 17 enables it by default.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from app.adapters.v17.definitions import STARTING_PROPOSAL_ENV
from app.adapters.version_declaration import SHIPPED_RELEASE

START_SET_FILE = "dms-start.conf"
# One value file per start variable below the managed directory; DMS reads `<NAME>__FILE=<path>` at every start.
START_VALUE_DIR = "start"
DMS_MANAGED_MOUNT = f"{SHIPPED_RELEASE.config_root}/managed"
TLS_MOUNT = "/etc/dms-certs"
SSL_TYPE_MANUAL = "manual"
DMS_TIMEZONE = "Etc/UTC"
_HOSTNAME_VARIABLE = "OVERRIDE_HOSTNAME"
_TLS_VARIABLES = ("SSL_CERT_PATH", "SSL_KEY_PATH")
ALLOWED_VARIABLES = frozenset(STARTING_PROPOSAL_ENV) | {
    "SSL_TYPE",
    "POSTMASTER_ADDRESS",
    "TZ",
    _HOSTNAME_VARIABLE,
    *_TLS_VARIABLES,
}
# The variables the manager changes after setup, one value file each; the wizard-fixed ones are not listed.
MANAGED_START_VARIABLES = frozenset(
    {"POSTFIX_MESSAGE_SIZE_LIMIT", "POSTFIX_MAILBOX_SIZE_LIMIT", "RSPAMD_GREYLISTING", "RSPAMD_LEARN"}
)
_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_VALUE = re.compile(r"^[A-Za-z0-9_.:@/\-]{0,256}$")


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


def render_start_set(settings: Mapping[str, str]) -> str:
    """One NAME=value line per variable, sorted; names are allowlisted, values validated, nothing is quoted."""
    for name, value in settings.items():
        if not _NAME.fullmatch(name) or name not in ALLOWED_VARIABLES:
            message = f"start set name '{name}' is not allowed"
            raise ValueError(message)
        if not _VALUE.fullmatch(value):
            message = f"start set value of {name} holds characters that are not allowed"
            raise ValueError(message)
        if name == "TZ" and value != DMS_TIMEZONE:
            message = f"start set TZ must be {DMS_TIMEZONE}"
            raise ValueError(message)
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


def missing_variables(settings: Mapping[str, str]) -> list[str]:
    """Allowlisted variables a complete start set must carry; the certificate paths only for SSL_TYPE=manual."""
    optional = set() if settings.get("SSL_TYPE") == SSL_TYPE_MANUAL else set(_TLS_VARIABLES)
    return sorted(ALLOWED_VARIABLES - optional - settings.keys())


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
