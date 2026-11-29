#!/usr/bin/env python3
#
# app/services/quota_demo.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Fixed demo quota snapshot of the prototype; it never reads a DMS and is shown as simulated."""

from __future__ import annotations

from datetime import UTC, datetime

from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot

_MIB = 1024 * 1024
_GIB = 1024 * _MIB
_DEMO = (
    ("anna@example.org", 4_900 * _MIB, 5 * _GIB, "ok"),
    ("bernd@example.org", 3_300 * _MIB, 5 * _GIB, "ok"),
    ("carla@example.net", 1_150 * _MIB, 2 * _GIB, "ok"),
    ("dieter@example.com", 210 * _MIB, 2 * _GIB, "ok"),
    ("erika@example.net", 780 * _MIB, None, "unlimited"),
    ("frank@example.org", None, None, "unknown"),
)


class DemoQuotaUsage:
    def read(self) -> QuotaUsageSnapshot:
        mailboxes = tuple(MailboxQuotaUsage(address, used, limit, state) for address, used, limit, state in _DEMO)
        return QuotaUsageSnapshot(datetime.now(UTC), mailboxes, available=True, reason=None)
