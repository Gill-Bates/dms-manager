#!/usr/bin/env python3
#
# app/adapters/v17/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Docker Mailserver 17 adapter and its version-specific implementation."""

from app.adapters.v17.adapter import (
    IMAP_PORT,
    LOG_COUNTERS,
    MANAGED_FILES,
    SECRET_FILES,
    SHA512_CRYPT,
    SUPPORTED_VERSION,
    DmsAdapterV17,
    TcpServiceProbe,
)

__all__ = [
    "IMAP_PORT",
    "LOG_COUNTERS",
    "MANAGED_FILES",
    "SECRET_FILES",
    "SHA512_CRYPT",
    "SUPPORTED_VERSION",
    "DmsAdapterV17",
    "TcpServiceProbe",
]
