#!/usr/bin/env python3
#
# app/services/timeseries.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read side of the dashboard time series (design C.12, Requirements 51.8, 51.9, 51.11).

A metric is shown only while its capability is available. In this stage the only counter source is the
simulated adapter or a real adapter with live counters. An answer is "simulated" for demo data, available
for real counters, or "unavailable" with the reason and no point at all.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.adapters.base import DmsAdapter
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import MetricSampleRepository
from app.metrics.tsdb import TIER_DAY, TIER_HOUR, TIER_RAW, MetricStore
from app.services.metrics import (
    CUMULATIVE_METRICS,
    HOURS_24,
    METRIC_DEFINITIONS,
    RANGE_24H,
    UnknownMetricError,
    Delta,
    UnsupportedRangeError,
    deltas_from_rows,
    first_interval_pending,
    timeseries_payload,
)
from app.services.metrics_sampler import SamplerOptions, available_capabilities
from app.services.ports import Actor, PermissionChecker
from app.services.staging import PERMISSION_VIEW
from app.services.tiles import REASON_NOT_VERIFIED, REASON_NOT_WIRED, REASON_SIMULATED, TileState

REASON_NO_CAPABILITY = REASON_NOT_VERIFIED
REASON_NO_SIMULATED_COUNTER = "Unavailable: the simulated adapter has no counter for this metric"
# range -> (tier, bucket label, bucket length, span); at most 720 points, below MAX_POINTS.
RANGES: dict[str, tuple[str, str, timedelta, timedelta]] = {
    "24h": (TIER_RAW, "5m", timedelta(minutes=5), timedelta(hours=24)),
    "7d": (TIER_RAW, "15m", timedelta(minutes=15), timedelta(days=7)),
    "30d": (TIER_RAW, "1h", timedelta(hours=1), timedelta(days=30)),
    "90d": (TIER_HOUR, "6h", timedelta(hours=6), timedelta(days=90)),
    "1y": (TIER_DAY, "1d", timedelta(days=1), timedelta(days=365)),
}
MAX_POINTS = 800
_BY_NAME = {definition.name: definition for definition in METRIC_DEFINITIONS}


class TimeseriesService:
    def __init__(
        self,
        database: Database,
        adapter: DmsAdapter,
        permissions: PermissionChecker,
        options: SamplerOptions,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = database
        self._adapter = adapter
        self._permissions = permissions
        self._options = options
        self._clock = clock
        self._store: MetricStore | None = None

    def attach_store(self, store: MetricStore) -> None:
        """Serve every range from the metric store instead of the 24 h SQLite rows."""
        self._store = store

    def query(self, actor: Actor, metric: str, range_: str = RANGE_24H) -> dict[str, Any]:
        """JSON body of the time series; raises UnknownMetricError or UnsupportedRangeError for bad parameters."""
        self._permissions.require(actor, PERMISSION_VIEW)
        if metric not in CUMULATIVE_METRICS:
            message = f"unknown metric: {metric}"
            raise UnknownMetricError(message)
        if range_ not in (RANGES if self._store is not None else (RANGE_24H,)):
            message = f"unsupported range: {range_}"
            raise UnsupportedRangeError(message)
        now = self._clock()
        capabilities = set(_BY_NAME[metric].capabilities)
        simulated = bool(self._adapter.simulated)
        if simulated and _BY_NAME[metric].live_only:
            return self._unavailable(metric, range_, REASON_NO_SIMULATED_COUNTER)
        if not simulated and not hasattr(self._adapter, "read_live_counters"):
            return self._unavailable(metric, range_, REASON_NOT_WIRED)
        if not capabilities & available_capabilities(self._adapter.detect_capabilities()):
            return self._unavailable(metric, range_, REASON_NO_CAPABILITY)
        pending = not simulated and first_interval_pending(self._recent(metric, now))
        if self._store is not None:
            return {**self._from_store(self._store, metric, range_, now, simulated=simulated), "pending": pending}
        rows = MetricSampleRepository(self._db).range(metric, now - timedelta(hours=HOURS_24 + 1), now)
        payload = timeseries_payload(metric, rows, now=now, interval=self._options.interval, range_=range_)
        if not simulated:
            return {**payload, "state": TileState.AVAILABLE.value, "reason": "", "simulated": False, "pending": pending}
        return {
            **payload,
            "state": TileState.SIMULATED.value,
            "reason": REASON_SIMULATED,
            "simulated": True,
            "pending": False,
        }

    def _recent(self, metric: str, now: datetime) -> list[Delta]:
        since = now - timedelta(hours=HOURS_24)
        if self._store is None:
            return deltas_from_rows(MetricSampleRepository(self._db).range(metric, since, now))
        return [
            Delta(point.ts, point.value, point.gap_reason, point.raw_counter)
            for point in self._store.query(metric, TIER_RAW, since, now)
        ]

    def _from_store(
        self, store: MetricStore, metric: str, range_: str, now: datetime, *, simulated: bool
    ) -> dict[str, Any]:
        tier, label, bucket, span = RANGES[range_]
        seconds = int(bucket.total_seconds())
        end = datetime.fromtimestamp((int(now.timestamp()) // seconds + 1) * seconds, UTC)
        unit = self._options.interval if tier == TIER_RAW else None
        expected = max(
            1,
            seconds
            // int((unit or {TIER_HOUR: timedelta(hours=1), TIER_DAY: timedelta(days=1)}[tier]).total_seconds()),
        )
        buckets = store.query_bucketed(metric, tier, (end - span, end), bucket, unit)
        sources = sorted({name for item in buckets for name in item["sources"]})
        return {
            "metric": metric,
            "range": range_,
            "bucket": label,
            "interval_seconds": int(self._options.interval.total_seconds()),
            "sources": sources,
            "simulated": simulated,
            "state": (TileState.SIMULATED if simulated else TileState.AVAILABLE).value,
            "reason": REASON_SIMULATED if simulated else "",
            "points": [
                {
                    "ts": item["ts"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "value": item["value"],
                    "gap": item["gap"],
                    "partial": item["partial"],
                    "complete": item["value"] is not None,
                    "mixed": item["mixed"],
                    "coverage": {"valid": round(item["coverage"] * expected), "expected": expected},
                }
                for item in buckets
            ],
        }

    def _unavailable(self, metric: str, range_: str, reason: str) -> dict[str, Any]:
        return {
            "metric": metric,
            "range": range_,
            "bucket": "1h",
            "interval_seconds": int(self._options.interval.total_seconds()),
            "sources": [],
            "simulated": False,
            "state": TileState.UNAVAILABLE.value,
            "reason": reason,
            "pending": False,
            "points": [],
        }
