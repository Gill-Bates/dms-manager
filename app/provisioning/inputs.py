#!/usr/bin/env python3
#
# app/provisioning/inputs.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Directory locations and name checks of the preparation job (Requirement 52)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.v17.start_set import DMS_MANAGED_MOUNT, TLS_MOUNT
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.schemas.domain import DOMAIN_NAME

if TYPE_CHECKING:
    from collections.abc import Mapping

DEFAULT_CONFIG_DIR = SHIPPED_RELEASE.config_root
DEFAULT_TLS_DIR = TLS_MOUNT
DEFAULT_MANAGER_SECRETS_DIR = "/srv/manager-secrets"
DEFAULT_MANAGED_DIR = DMS_MANAGED_MOUNT
DEFAULT_LOG_ACCESS_DIR = "/var/log/mail"

_MAX_NAME = 253
_PLACEHOLDER_SUFFIXES = ("example.com", "example.net", "example.org")
_RESERVED_NAMES = ("localhost", "localhost.localdomain")


class InputError(ValueError):
    """A name or value is missing or invalid; the message names the problem."""


def check_dns_name(name: str, what: str) -> str | None:
    """The reason a value is no usable FQDN, or None."""
    if not name:
        return f"{what} is not set"
    if name != name.lower() or not name.isascii():
        return f"{what} must be lowercase ASCII (use the punycode form for IDN)"
    if len(name) > _MAX_NAME or not DOMAIN_NAME.fullmatch(name):
        return f"{what} '{name}' is not a fully qualified domain name"
    if name in _RESERVED_NAMES or name.endswith(".localhost"):
        return f"{what} '{name}' is a reserved name, not a real target"
    if any(name == suffix or name.endswith(f".{suffix}") for suffix in _PLACEHOLDER_SUFFIXES):
        return f"{what} '{name}' is a documentation placeholder, set the real value"
    return None


def directories(environment: Mapping[str, str]) -> tuple[Path, Path, Path]:
    """The DMS config root, the TLS directory and the manager secrets directory."""
    return (
        Path(environment.get("DMS_MANAGER_DMS_CONFIG_DIR") or DEFAULT_CONFIG_DIR),
        Path(environment.get("DMS_MANAGER_DMS_TLS_DIR") or DEFAULT_TLS_DIR),
        Path(environment.get("DMS_MANAGER_SECRETS_DIR") or DEFAULT_MANAGER_SECRETS_DIR),
    )


def log_access_directory(environment: Mapping[str, str]) -> Path:
    """The DMS log directory the bootstrap grants the manager read access to."""
    return Path(environment.get("DMS_MANAGER_LOG_ACCESS_DIR") or DEFAULT_LOG_ACCESS_DIR)


def managed_directory(environment: Mapping[str, str]) -> Path:
    """The M2b managed directory."""
    return Path(environment.get("DMS_MANAGER_DMS_MANAGED_DIR") or DEFAULT_MANAGED_DIR)
