#!/usr/bin/env python3
#
# app/provisioning/inputs.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Validated input of the provisioning command (Requirement 52)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from app.schemas.domain import DOMAIN_NAME

if TYPE_CHECKING:
    from collections.abc import Mapping

TLS_SELF_SIGNED = "self-signed"
TLS_EXISTING = "existing"
TLS_EXTERNAL = "external"
TLS_MODES = (TLS_SELF_SIGNED, TLS_EXISTING, TLS_EXTERNAL)
SSL_TYPE_MANUAL = "manual"

DEFAULT_CONFIG_DIR = "/srv/dms-config"
DEFAULT_TLS_DIR = "/srv/dms-tls"
DEFAULT_SECRETS_DIR = "/srv/dms-bootstrap-secrets"
DEFAULT_MANAGER_SECRETS_DIR = "/srv/manager-secrets"
DEFAULT_MANAGED_DIR = "/srv/dms-managed"

_MAX_NAME = 253
_PLACEHOLDER_SUFFIXES = ("example.com", "example.net", "example.org")
_RESERVED_NAMES = ("localhost", "localhost.localdomain")


class InputError(ValueError):
    """The provisioning input is missing or invalid; the message names every problem."""


@dataclass(frozen=True)
class ProvisioningInputs:
    hostname: str
    domain: str
    tls_mode: str
    config_dir: Path
    tls_dir: Path
    secrets_dir: Path
    ssl_type: str = SSL_TYPE_MANUAL
    # None skips the master account (no volume mounted); the quota read then reports it as not provisioned.
    manager_secrets_dir: Path | None = None
    # Model M2b: the manager-written files live here; the config root only links to them.
    managed_dir: Path = field(kw_only=True)

    @property
    def address(self) -> str:
        return f"postmaster@{self.domain}"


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


def directories(environment: Mapping[str, str]) -> tuple[Path, Path, Path, Path]:
    """Config, TLS, bootstrap secrets and manager secrets directory; only paths, no validation of the mail input."""
    return (
        Path(environment.get("DMS_MANAGER_BOOTSTRAP_CONFIG_DIR") or DEFAULT_CONFIG_DIR),
        Path(environment.get("DMS_MANAGER_BOOTSTRAP_TLS_DIR") or DEFAULT_TLS_DIR),
        Path(environment.get("DMS_MANAGER_BOOTSTRAP_SECRETS_DIR") or DEFAULT_SECRETS_DIR),
        Path(environment.get("DMS_MANAGER_BOOTSTRAP_MANAGER_SECRETS_DIR") or DEFAULT_MANAGER_SECRETS_DIR),
    )


def managed_directory(environment: Mapping[str, str]) -> Path:
    """The M2b managed directory as the bootstrap job sees it."""
    return Path(environment.get("DMS_MANAGER_BOOTSTRAP_MANAGED_DIR") or DEFAULT_MANAGED_DIR)


def load_inputs(environment: Mapping[str, str]) -> ProvisioningInputs:
    """Read and check the input; DMS_MANAGER_BOOTSTRAP_DOMAIN is never derived from the hostname."""
    hostname = environment.get("DMS_HOSTNAME", "").strip()
    domain = environment.get("DMS_MANAGER_BOOTSTRAP_DOMAIN", "").strip()
    tls_mode = environment.get("DMS_MANAGER_BOOTSTRAP_TLS_MODE", "").strip() or TLS_SELF_SIGNED
    problems = [
        problem
        for problem in (
            check_dns_name(hostname, "DMS_HOSTNAME"),
            check_dns_name(domain, "DMS_MANAGER_BOOTSTRAP_DOMAIN"),
        )
        if problem
    ]
    if tls_mode not in TLS_MODES:
        problems.append(f"DMS_MANAGER_BOOTSTRAP_TLS_MODE '{tls_mode}' is unknown, use one of {', '.join(TLS_MODES)}")
    if problems:
        raise InputError("; ".join(problems))
    config_dir, tls_dir, secrets_dir, manager_secrets = directories(environment)
    ssl_type = environment.get("DMS_SSL_TYPE", "").strip() or SSL_TYPE_MANUAL
    return ProvisioningInputs(
        hostname,
        domain,
        tls_mode,
        config_dir,
        tls_dir,
        secrets_dir,
        ssl_type,
        manager_secrets,
        managed_dir=managed_directory(environment),
    )
