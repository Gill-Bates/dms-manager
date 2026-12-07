#!/usr/bin/env python3
#
# app/services/quota_tile.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""State and value of the dashboard tile "Quota usage per mailbox" from a QuotaUsageSnapshot.

The tile holds raw numbers only; the browser formats bytes, percentages and the observation time.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot, QuotaUsageSource
from app.services.read_state import FieldRead, ReadState
from app.services.tiles import REASON_SIMULATED, TileState, TileStatus

logger = logging.getLogger(__name__)

TILE_ID = "quota-usage"
TOP_N = 10
WARNING_RATIO = 0.80
CRITICAL_RATIO = 0.95
REASON_NO_SOURCE = "Unavailable: quota access is not configured"
REASON_UNREADABLE = "Unreadable: quota data could not be read"
REASON_NO_DETAIL = "Unavailable: quota data has not been read yet"
REASON_NO_REASON = "No reason was reported for this mailbox"
REASON_UNLIMITED = "No quota limit set; the mail server reports no usage"
REASON_UNLIMITED_USED = "No quota limit set"
_RATIO_DIGITS = 6

LEVEL_OK = "ok"
LEVEL_WARNING = "warning"
LEVEL_CRITICAL = "critical"
LEVEL_UNLIMITED = "unlimited"
LEVEL_UNKNOWN = "unknown"


def _row(usage: MailboxQuotaUsage) -> dict[str, Any]:
    used, limit = usage.used_bytes, usage.limit_bytes
    measurable = usage.state == "ok" and used is not None and limit is not None and limit > 0
    if measurable:
        ratio = used / limit
        level = LEVEL_CRITICAL if ratio >= CRITICAL_RATIO else LEVEL_WARNING if ratio >= WARNING_RATIO else LEVEL_OK
        return {
            "address": usage.address,
            "used_bytes": used,
            "limit_bytes": limit,
            "ratio": round(ratio, _RATIO_DIGITS),
            "level": level,
        }
    unlimited = usage.state == "unlimited"
    return {
        "address": usage.address,
        "used_bytes": used if unlimited else None,
        "limit_bytes": None,
        "ratio": None,
        "level": LEVEL_UNLIMITED if unlimited else LEVEL_UNKNOWN,
    }


def _read(usage: MailboxQuotaUsage) -> FieldRead | None:
    if usage.state == "pending":
        return FieldRead(usage.address, ReadState.PENDING, usage.reason or "")
    level = _row(usage)["level"]
    if level == LEVEL_UNKNOWN:
        return FieldRead(usage.address, ReadState.UNKNOWN, usage.reason or REASON_NO_REASON)
    if level == LEVEL_UNLIMITED:
        reason = REASON_UNLIMITED if usage.used_bytes is None else REASON_UNLIMITED_USED
        return FieldRead(usage.address, ReadState.UNAVAILABLE, reason)
    return None


def field_reads(snapshot: QuotaUsageSnapshot) -> tuple[FieldRead, ...]:
    """Every row that is not a measurement carries its state and reason: pending, unknown or without a limit."""
    return tuple(read for usage in snapshot.mailboxes if (read := _read(usage)) is not None)


def _order(row: dict[str, Any]) -> tuple[int, float, str]:
    rank = {LEVEL_UNLIMITED: 1, LEVEL_UNKNOWN: 2}.get(row["level"], 0)
    measure = row["ratio"] if rank == 0 else row["used_bytes"] or 0
    return rank, -measure, row["address"]


def tile_value(snapshot: QuotaUsageSnapshot) -> dict[str, Any]:
    """Rows sorted by percent descending; ``chart_count`` leading rows with a limit feed the chart."""
    rows = sorted((_row(usage) for usage in snapshot.mailboxes), key=_order)
    measured = sum(1 for row in rows if row["ratio"] is not None)
    return {
        "observed_at": snapshot.observed_at,
        "stale_since": snapshot.stale_since.isoformat() if snapshot.stale_since else None,
        "rows": rows,
        "chart_count": min(TOP_N, measured),
        "top_n": TOP_N,
    }


def quota_tile(source: QuotaUsageSource | None, *, simulated: bool) -> tuple[TileStatus, dict[str, Any] | None]:
    """Status and value of the tile; an unreadable or unavailable source never yields a value."""
    if source is None:
        return TileStatus(TILE_ID, TileState.UNAVAILABLE, REASON_NO_SOURCE), None
    try:
        snapshot = source.read()
    except Exception:
        logger.warning("quota usage source failed", exc_info=True)
        return TileStatus(TILE_ID, TileState.UNAVAILABLE, REASON_UNREADABLE), None
    if not snapshot.available:
        reason = snapshot.reason or REASON_NO_DETAIL
        return TileStatus(TILE_ID, TileState.UNAVAILABLE, reason, pending=snapshot.pending), None
    reads = field_reads(snapshot)
    if simulated:
        return TileStatus(TILE_ID, TileState.SIMULATED, REASON_SIMULATED, snapshot.pending, reads), tile_value(snapshot)
    return TileStatus(TILE_ID, TileState.AVAILABLE, "", snapshot.pending, reads), tile_value(snapshot)
