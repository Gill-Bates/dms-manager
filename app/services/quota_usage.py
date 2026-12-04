#!/usr/bin/env python3
#
# app/services/quota_usage.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Quota usage value objects and the read port for the dashboard widget."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol


@dataclass(frozen=True, slots=True)
class MailboxQuotaUsage:
    address: str
    used_bytes: int | None
    limit_bytes: int | None
    state: Literal["ok", "unlimited", "unknown", "pending"]
    # Why an unknown row could not be read; a pending row carries none.
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class QuotaUsageSnapshot:
    observed_at: datetime
    mailboxes: tuple[MailboxQuotaUsage, ...]
    available: bool
    reason: str | None
    stale_since: datetime | None = None
    # The first read is still running; rows not read yet are "pending".
    pending: bool = False


class QuotaUsageSource(Protocol):
    def read(self) -> QuotaUsageSnapshot: ...
