#!/usr/bin/env python3
#
# app/services/metrics_sampler.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Background sampler for the dashboard time series (design C.12, Requirements 51.1, 51.2, 51.7).

A metric is sampled only while one of its capabilities is proven. Rows come from the simulated counter set
(source ``simulated``) or from real counters a ``SamplerOptions.live`` reader reports with their own source.
The sampler stores integer counters and timestamps only: no address, subject or content reaches this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.adapters.base import Availability, CapabilityObservation
from app.adapters.simulated import CounterQueryError, CounterSnapshot
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import MetricSample, MetricSampleRepository, SettingsRepository
from app.metrics.tsdb import AGGREGATE_RETENTION, RAW_RETENTION, TIER_RAW, MetricStore, Point
from app.schemas.capabilities import Capability
from app.services.metrics import METRIC_DEFINITIONS, Probe, compute_deltas
from app.settings.registry import KEY_METRICS_AGGREGATE_DAYS, KEY_METRICS_RAW_DAYS

logger = logging.getLogger(__name__)

SOURCE_SIMULATED = "simulated"
_MICROSECOND = timedelta(microseconds=1)


class CounterSource(Protocol):
    def read_counters(self) -> CounterSnapshot:
        """Cumulative counters; raises CounterQueryError when the query fails."""
        ...


@dataclass(frozen=True)
class SamplerOptions:
    interval: timedelta = timedelta(minutes=5)
    retention: timedelta = timedelta(days=7)
    purge_every: timedelta = timedelta(hours=1)
    changed: Callable[[], None] = lambda: None
    live: Callable[[], Mapping[str, tuple[str, int | None]]] | None = None

    def __post_init__(self) -> None:
        # Buckets are whole seconds; a shorter interval would make the bucket step zero.
        if self.interval < timedelta(seconds=1):
            message = "the sampling interval must be at least one second"
            raise ValueError(message)


def available_capabilities(observations: Iterable[CapabilityObservation]) -> frozenset[Capability]:
    """Capabilities an adapter reports as available; for the simulated adapter that is the demo state."""
    return frozenset(item.capability for item in observations if item.state is Availability.AVAILABLE)


def _point(sample: MetricSample) -> Point:
    return Point(
        sample.bucket_ts, sample.value, sample.source, sample.gap_reason if sample.gap else None, sample.raw_counter
    )


class MetricsSampler:
    def __init__(
        self,
        database: Database,
        source: CounterSource,
        proven: Callable[[], Collection[Capability]],
        options: SamplerOptions | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = database
        self._source = source
        self._proven = proven
        self._options = options or SamplerOptions()
        self._live = self._options.live
        self._clock = clock
        self._samples = MetricSampleRepository(database)
        self._store: MetricStore | None = None

    def attach_store(self, store: MetricStore) -> None:
        """From now on samples go to the metric store; the SQLite rows are only read once for the takeover."""
        self._store = store

    def _bucket(self, moment: datetime) -> datetime:
        step = int(self._options.interval.total_seconds())
        stamp = int(moment.timestamp())
        return datetime.fromtimestamp(stamp - stamp % step, UTC)

    def sample_once(self, now: datetime | None = None, *, restarted: bool = False) -> int:
        """Write one sample per active metric and return how many; nothing is written without a proven capability."""
        proven = set(self._proven())
        active = [
            metric
            for metric in METRIC_DEFINITIONS
            if proven & set(metric.capabilities) and (self._live is not None or not metric.live_only)
        ]
        if not active:
            return 0
        bucket = self._bucket(now or self._clock())
        readings = self._readings()
        if readings is None:
            return 0
        samples = [
            self._sample(metric.name, bucket, *self._reading(readings, metric.counter), restarted=restarted)
            for metric in active
        ]
        if self._store is None:
            with self._db.transaction():
                for sample in samples:
                    self._samples.upsert(sample)
        else:
            # The store is append-only and not part of any SQLite transaction. A failing append raises before the
            # change callback and the count; points already appended stay and the next round sees them as its base.
            for sample in samples:
                self._store.append_point(sample.metric, TIER_RAW, _point(sample))
        self._options.changed()
        return len(active)

    @staticmethod
    def _reading(readings: Mapping[str, tuple[str, int | None]], counter: str) -> tuple[int | None, str]:
        source, value = readings.get(counter, (SOURCE_SIMULATED, None))
        return value, source

    def _readings(self) -> Mapping[str, tuple[str, int | None]] | None:
        """Counter by name as (source, value); a real source reports itself, the simulated one is the fallback."""
        if self._live is not None:
            return self._live()
        try:
            snapshot: CounterSnapshot | None = self._source.read_counters()
        except CounterQueryError:
            return {}
        if snapshot is not None and snapshot.source != SOURCE_SIMULATED:
            logger.warning("counter source %r is not wired yet, nothing is written", snapshot.source)
            return None
        return {
            name: (SOURCE_SIMULATED, getattr(snapshot, name)) for name in ("scanned", "spam", "inbound", "outbound")
        }

    def _sample(
        self, metric: str, bucket: datetime, counter: int | None, source: str, *, restarted: bool
    ) -> MetricSample:
        probes = []
        if self._store is None:
            last = self._samples.latest_in(metric, bucket - self._options.retention, bucket - _MICROSECOND)
            # Counters of different sources are never offset against each other: a changed source is a new base.
            if last is not None and last["source"] == source:
                probes.append(Probe(datetime.fromisoformat(last["bucket_ts"]), last["raw_counter"]))
        else:
            earlier = self._store.latest(metric, TIER_RAW, bucket, bucket - self._options.retention)
            # Counters of different sources are never offset against each other: a changed source is a new base.
            if earlier is not None and earlier.source == source:
                probes.append(Probe(earlier.ts, earlier.raw_counter))
        probes.append(Probe(bucket, counter, restarted=restarted))
        delta = compute_deltas(probes, self._options.interval)[-1]
        return MetricSample(
            metric,
            bucket,
            source,
            raw_counter=delta.raw_counter,
            value=delta.value,
            gap=delta.gap,
            gap_reason=delta.gap_reason,
        )

    def _apply_retention(self, store: MetricStore) -> None:
        """Take the configured retention at each maintenance; an invalid or missing value keeps the defaults."""
        settings = SettingsRepository(self._db)
        raw, aggregate = settings.get(KEY_METRICS_RAW_DAYS), settings.get(KEY_METRICS_AGGREGATE_DAYS)
        if raw is None and aggregate is None:
            return
        try:
            store.set_retention(
                int(raw if raw is not None else RAW_RETENTION.days),
                int(aggregate if aggregate is not None else AGGREGATE_RETENTION.days),
            )
        except TypeError, ValueError:
            logger.warning("the configured metric retention is invalid, the previous retention stays")

    def purge(self, now: datetime | None = None) -> int:
        """Remove samples older than the retention period in one transaction."""
        if self._store is not None:
            self._apply_retention(self._store)
            return self._store.run_maintenance(now or self._clock(), self._options.interval)
        cutoff = (now or self._clock()) - self._options.retention
        with self._db.transaction():
            return self._samples.purge_before(cutoff)

    async def run(self, stop: asyncio.Event) -> None:
        """Sample and purge until ``stop`` is set; a database error is logged and the next round continues."""
        last_purge: datetime | None = None
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.sample_once)
                now = self._clock()
                if last_purge is None or now - last_purge >= self._options.purge_every:
                    await asyncio.to_thread(self.purge)
                    last_purge = now
            except Exception:
                logger.exception("metrics sampling round failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._options.interval.total_seconds())
