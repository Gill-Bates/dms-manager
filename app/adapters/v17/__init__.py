#!/usr/bin/env python3
#
# app/adapters/v17/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Docker Mailserver 17 adapter and its version-specific implementation."""

from app.adapters.v17.adapter import (
    IN_PLACE_FILES,
    LOG_COUNTERS,
    MANAGED_FILES,
    QUOTAS_FILE,
    SECRET_FILES,
    SHA512_CRYPT,
    SUPPORTED_VERSION,
    DmsAdapterV17,
)
from app.adapters.v17.service_probe import MailServiceProbe, StartProfile

__all__ = [
    "IN_PLACE_FILES",
    "LOG_COUNTERS",
    "MANAGED_FILES",
    "QUOTAS_FILE",
    "SECRET_FILES",
    "SHA512_CRYPT",
    "SUPPORTED_VERSION",
    "DmsAdapterV17",
    "MailServiceProbe",
    "StartProfile",
]
