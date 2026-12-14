#!/usr/bin/env python3
#
# app/services/metrics.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Delta calculation, 24 h aggregation and time-series output (design C.12, Requirement 51).

Pure functions: counters are cumulative since service start, so a reset, a failed or a missed probe is a
measurement gap and never a negative or zero value. An incomplete bucket is ``None``, not a partial sum.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.adapters.contract import SPAM_ACTIONS, action_counter
from app.metrics.tsdb import Point
from app.schemas.capabilities import Capability

GAP_COUNTER_RESET = "counter_reset"
GAP_QUERY_FAILED = "query_failed"
GAP_MISSED = "missed"

RANGE_24H = "24h"
HOURS_24 = 24
_SECONDS_PER_HOUR = 3600


def metric_name(action: str) -> str:
    """Metric name of one Rspamd action, such as ``spam.action.soft_reject``."""
    return "spam.action." + action.replace(" ", "_")


@dataclass(frozen=True)
class MetricDefinition:
    name: str
    counter: str
    capabilities: tuple[Capability, ...]
    # The simulated adapter has no such counter; sampling it would store invented query failures.
    live_only: bool = False


METRIC_DEFINITIONS: tuple[MetricDefinition, ...] = (
    MetricDefinition("mail.inbound", "inbound", (Capability.LOG_ACCESS,)),
    MetricDefinition("mail.outbound", "outbound", (Capability.LOG_ACCESS,)),
    MetricDefinition("spam.scanned", "scanned", (Capability.SPAM_STATISTICS,)),
    MetricDefinition("spam.rejected_or_junk", "spam", (Capability.SPAM_STATISTICS,)),
    *(
        MetricDefinition(metric_name(action), action_counter(action), (Capability.SPAM_STATISTICS,), live_only=True)
        for action in SPAM_ACTIONS
    ),
)
CUMULATIVE_METRICS = frozenset(definition.name for definition in METRIC_DEFINITIONS)


class UnknownMetricError(ValueError):
    """The metric is not a sampled cumulative metric."""


class UnsupportedRangeError(ValueError):
    """The requested range is not available from the data source."""


@dataclass(frozen=True)
class Probe:
    """One probe; ``counter`` None is a failed query, ``restarted`` a detected DMS restart (Requirement 13.8)."""

    bucket_ts: datetime
    counter: int | None
    restarted: bool = False


@dataclass(frozen=True)
class Delta:
    bucket_ts: datetime
    value: int | None
    gap_reason: str | None
    raw_counter: int | None = None

    @property
    def gap(self) -> bool:
        return self.value is None


def compute_deltas(probes: Sequence[Probe], interval: timedelta | None = None) -> list[Delta]:
    """One Delta per probe; a probe without a valid base, after a reset, restart or missed interval is a gap.

    A counter that went down is the new base. With ``interval`` set, a distance larger than one interval to
    the previous probe means probes were missed.
    """
    deltas: list[Delta] = []
    base: int | None = None
    previous_ts: datetime | None = None
    for probe in probes:
        counter = probe.counter
        if counter is None:
            deltas.append(Delta(probe.bucket_ts, None, GAP_QUERY_FAILED))
            base = None
        else:
            reason = None
            value = None
            if probe.restarted or (base is not None and counter < base):
                reason = GAP_COUNTER_RESET
            elif base is None or (interval and previous_ts and probe.bucket_ts - previous_ts > interval):
                reason = GAP_MISSED
            else:
                value = counter - base
            deltas.append(Delta(probe.bucket_ts, value, reason, counter))
            base = counter
        previous_ts = probe.bucket_ts
    return deltas


@dataclass(frozen=True)
class Bucket:
    ts: datetime
    value: int | None
    partial: int | None
    valid_intervals: int
    expected_intervals: int

    @property
    def gap(self) -> bool:
        return self.value is None


def _hour(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def expected_per_hour(interval: timedelta) -> int:
    return max(1, int(_SECONDS_PER_HOUR // interval.total_seconds()))


def aggregate_hourly(
    deltas: Sequence[Delta], *, end: datetime, interval: timedelta, hours: int = HOURS_24
) -> list[Bucket]:
    """Hourly buckets for the ``hours`` full hours before the hour of ``end`` (the running hour is incomplete).

    A bucket has a value only when every expected interval has a valid delta.
    """
    expected = expected_per_hour(interval)
    last = _hour(end)
    per_hour: dict[datetime, list[int]] = {}
    for delta in deltas:
        if delta.value is not None:
            per_hour.setdefault(_hour(delta.bucket_ts), []).append(delta.value)
    buckets = []
    for offset in range(hours, 0, -1):
        start = last - timedelta(hours=offset)
        values = per_hour.get(start, [])
        complete = len(values) >= expected
        total = sum(values)
        buckets.append(
            Bucket(
                start,
                total if complete else None,
                total if values and not complete else None,
                min(len(values), expected),
                expected,
            )
        )
    return buckets


@dataclass(frozen=True)
class SpamRate:
    rate: float | None
    valid_intervals: int
    expected_intervals: int
    reason: str | None = None

    @property
    def coverage(self) -> float:
        return self.valid_intervals / self.expected_intervals if self.expected_intervals else 0.0


def spam_rate(spam: Sequence[Delta], scanned: Sequence[Delta], *, expected_intervals: int) -> SpamRate:
    """Spam share from the intervals in which numerator and denominator are both valid (Requirement 51.11)."""
    scanned_by_ts = {delta.bucket_ts: delta.value for delta in scanned if delta.value is not None}
    pairs = [
        (delta.value, scanned_by_ts[delta.bucket_ts])
        for delta in spam
        if delta.value is not None and delta.bucket_ts in scanned_by_ts
    ]
    if not pairs:
        return SpamRate(None, 0, expected_intervals, "no valid measurement intervals")
    total = sum(scanned_value for _, scanned_value in pairs)
    if total == 0:
        return SpamRate(None, len(pairs), expected_intervals, "no scanned messages")
    return SpamRate(sum(spam_value for spam_value, _ in pairs) / total, len(pairs), expected_intervals)


FIRST_INTERVAL_ROUNDS = 2


def first_interval_pending(deltas: Sequence[Delta]) -> bool:
    """No valid interval yet and fewer than two sampler rounds recorded (a base and a first delta)."""
    return len(deltas) < FIRST_INTERVAL_ROUNDS and not any(delta.value is not None for delta in deltas)


def deltas_from_rows(rows: Sequence[Mapping[str, Any]]) -> list[Delta]:
    return [
        Delta(datetime.fromisoformat(row["bucket_ts"]), row["value"], row["gap_reason"], row["raw_counter"])
        for row in rows
    ]


def deltas_from_points(points: Iterable[Point]) -> list[Delta]:
    return [Delta(point.ts, point.value, point.gap_reason, point.raw_counter) for point in points]


def timeseries_payload(
    metric: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
    interval: timedelta,
    range_: str = RANGE_24H,
) -> dict[str, Any]:
    """24-hour series from SQLite samples; gaps are ``null`` values flagged ``gap``.

    Not a complete response body: ``TimeseriesService`` adds ``state`` and ``reason``.
    """
    if metric not in CUMULATIVE_METRICS:
        message = f"unknown metric: {metric}"
        raise UnknownMetricError(message)
    if range_ != RANGE_24H:
        message = f"unsupported range: {range_}"
        raise UnsupportedRangeError(message)
    buckets = aggregate_hourly(deltas_from_rows(rows), end=now, interval=interval)
    sources = sorted({row["source"] for row in rows})
    return {
        "metric": metric,
        "range": range_,
        "bucket": "1h",
        "interval_seconds": int(interval.total_seconds()),
        "sources": sources,
        "simulated": "simulated" in sources,
        "points": [
            {
                "ts": bucket.ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "value": bucket.value,
                "gap": bucket.gap,
                "partial": bucket.partial,
                "coverage": {"valid": bucket.valid_intervals, "expected": bucket.expected_intervals},
            }
            for bucket in buckets
        ],
    }
