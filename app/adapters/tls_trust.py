#!/usr/bin/env python3
#
# app/adapters/tls_trust.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Trust rule shared by the IMAP clients that verify the DMS certificate."""

from __future__ import annotations

import re
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature

# CA bundles such as curl's cacert.pem carry UTF-8 comments; `cadata` accepts only ASCII text.
_PEM_CERTIFICATE = re.compile(rb"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----")


HOSTNAME_VALUE_FILE = "start/OVERRIDE_HOSTNAME"


def optional_path(raw: str) -> Path | None:
    text = raw.strip()
    return Path(text) if text else None


def wizard_hostname(managed_dir: Path | None) -> str:
    """The certificate host name the wizard stored, or "" when it is missing or not a plain ASCII name."""
    if managed_dir is None:
        return ""
    try:
        value = (managed_dir / HOSTNAME_VALUE_FILE).read_text(encoding="ascii").strip()
    except OSError, ValueError:
        return ""
    return value if value.isascii() and not any(char.isspace() for char in value) else ""


def self_signed_anchor(installed: Path | None) -> Path | None:
    """The installed certificate when its first certificate is genuinely self-signed, else None.

    A chain issued by a CA keeps the system trust store; a file is never trusted merely because it exists.
    """
    if installed is None:
        return None
    try:
        leaf = x509.load_pem_x509_certificate(installed.read_bytes())
        leaf.verify_directly_issued_by(leaf)
    except OSError, ValueError, TypeError, InvalidSignature:
        return None
    return installed


def trusted_anchor(explicit: Path | None, installed: Path | None) -> Path | None:
    """Explicit CA file first, then a self-signed installed certificate, else None (system CAs)."""
    return explicit if explicit is not None else self_signed_anchor(installed)


def verifying_context(anchor: Path | None) -> ssl.SSLContext:
    """Verifying context with certificate and host name checks on; the anchor is read once and replaces the system CAs.

    Raises OSError or ssl.SSLError for an unreadable or malformed anchor, so callers fail closed.
    """
    if anchor is None:
        return ssl.create_default_context()
    certificates = _PEM_CERTIFICATE.findall(anchor.read_bytes())
    if not certificates:
        message = f"{anchor} holds no PEM certificate"
        raise ssl.SSLError(message)
    return ssl.create_default_context(cadata=b"\n".join(certificates).decode("ascii"))
