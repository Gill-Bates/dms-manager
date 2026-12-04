#!/usr/bin/env python3
#
# app/adapters/tls_trust.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Trust rule shared by the IMAP clients that verify the DMS certificate."""

from __future__ import annotations

from pathlib import Path

from cryptography import x509


def self_signed_anchor(installed: Path | None) -> Path | None:
    """The wizard's installed certificate when it is self-signed, else None (verify against the system CAs).

    A chain issued by a CA keeps the system trust store; the file is never trusted merely because it exists.
    """
    if installed is None:
        return None
    try:
        leaf = x509.load_pem_x509_certificate(installed.read_bytes())
    except OSError, ValueError:
        return None
    return installed if leaf.issuer == leaf.subject else None
