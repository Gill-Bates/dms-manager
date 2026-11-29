#!/usr/bin/env python3
#
# tests/metrics/test_store_wiring.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Sampler and time-series service on the embedded store: ranges, gaps, takeover of the SQLite rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.container import ServiceParts, build_services
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import MetricSample, MetricSampleRepository
from app.metrics.takeover import import_metric_samples, takeover_state
from app.metrics.tsdb import TIER_HOUR, TIER_RAW, MetricStore, Point
from app.schemas.capabilities import Capability
from app.services.metrics import UnsupportedRangeError
from app.services.metrics_sampler import MetricsSampler, SamplerOptions
from app.services.ports import Actor
from app.services.tiles import TileState
from app.services.timeseries import RANGES, TimeseriesService
from tests.services.doubles import fresh_database
from tests.services.test_timeseries_real import ACTOR, NOW, _AllowAll, _RealAdapter

MAX_POINTS = 800
TWO, OVERWRITE_GUARD, SPAM_STEPS = 2, 99, 6
POINTS = {"24h": 288, "7d": 672, "30d": 720, "90d": 360, "1y": 365}


def sampler_on(store: MetricStore, adapter: _RealAdapter) -> MetricsSampler:
    options = SamplerOptions(live=adapter.read_live_counters)
    sampler = MetricsSampler(fresh_database(), None, lambda: set(Capability), options)
    sampler.attach_store(store)
    return sampler


def run(sampler: MetricsSampler, adapter: _RealAdapter, start: datetime, steps: int, *, skip: range = range(0)) -> None:
    for step in range(steps):
        adapter.counters = {"scanned": ("rspamd", 10 * step)} if step not in skip else {"scanned": ("rspamd", None)}
        sampler.sample_once(start + timedelta(minutes=5 * step))


def test_the_sampler_writes_deltas_and_gaps_to_the_store_never_zeros(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    run(sampler_on(store, adapter), adapter, NOW - timedelta(hours=1), 12, skip=range(4, 6))
    points = store.query("spam.scanned", TIER_RAW, NOW - timedelta(hours=2), NOW)
    assert [(p.value, p.gap_reason) for p in points[:3]] == [(None, "missed"), (10, None), (10, None)]
    assert [(p.value, p.gap_reason) for p in points[4:7]] == [(None, "query_failed")] * 2 + [(None, "missed")]
    assert {p.source for p in points} == {"rspamd"}


@pytest.mark.parametrize("range_", list(RANGES))
def test_every_range_stays_below_the_point_limit_and_marks_gaps_as_null(tmp_path: Path, range_: str) -> None:
    store = MetricStore(tmp_path)
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    run(sampler_on(store, adapter), adapter, NOW - timedelta(hours=3), 36)
    store.run_maintenance(NOW, timedelta(minutes=5))
    service = TimeseriesService(fresh_database(), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    service.attach_store(store)
    body = service.query(ACTOR, "spam.scanned", range_)
    assert 0 < len(body["points"]) <= MAX_POINTS
    assert body["state"] == TileState.AVAILABLE.value
    assert body["simulated"] is False
    assert all(p["ts"].endswith("Z") for p in body["points"])
    assert all(p["value"] is None for p in body["points"] if p["gap"])
    if range_ != "1y":  # the daily tier needs a complete day; the fixture holds three hours
        assert any(not p["gap"] for p in body["points"])


def test_unknown_range_is_refused_with_the_store_and_the_old_path_keeps_24h_only(tmp_path: Path) -> None:
    adapter = _RealAdapter({Capability.SPAM_STATISTICS}, {})
    service = TimeseriesService(fresh_database(), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    with pytest.raises(UnsupportedRangeError):
        service.query(ACTOR, "spam.scanned", "7d")
    service.attach_store(MetricStore(tmp_path))
    service.query(ACTOR, "spam.scanned", "7d")
    with pytest.raises(UnsupportedRangeError):
        service.query(ACTOR, "spam.scanned", "10y")


def test_the_takeover_of_sqlite_rows_is_idempotent_and_keeps_gaps(tmp_path: Path) -> None:
    database = fresh_database()
    repository = MetricSampleRepository(database)
    start = NOW - timedelta(hours=1)
    repository.upsert(
        MetricSample("spam.scanned", start, "rspamd", raw_counter=5, value=None, gap=True, gap_reason="missed")
    )
    repository.upsert(MetricSample("spam.scanned", start + timedelta(minutes=5), "rspamd", raw_counter=9, value=4))
    store = MetricStore(tmp_path / "tsdb")
    assert import_metric_samples(database, store) == TWO
    assert import_metric_samples(database, store) == 0
    first, second = store.query("spam.scanned", TIER_RAW, start, NOW)
    assert (first.value, first.gap_reason, second.value, second.raw_counter) == (None, "missed", 4, 9)
    assert store.query("spam.scanned", TIER_HOUR, start, NOW) == []


def test_actor_type_is_the_shared_one() -> None:
    assert isinstance(ACTOR, Actor)


def test_a_counter_reset_and_a_source_change_make_gaps_not_spikes_or_zeros(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    sampler = sampler_on(store, adapter)
    start = NOW - timedelta(hours=1)
    for step, (source, counter) in enumerate(
        [("rspamd", 100), ("rspamd", 110), ("rspamd", 5), ("rspamd", 12), ("log", 900)]
    ):
        adapter.counters = {"scanned": (source, counter)}
        sampler.sample_once(start + timedelta(minutes=5 * step))
    values = [(p.value, p.gap_reason) for p in store.query("spam.scanned", TIER_RAW, start, NOW)]
    assert values == [(None, "missed"), (10, None), (None, "counter_reset"), (7, None), (None, "missed")]


def test_the_range_table_matches_the_agreed_resolutions_and_stays_below_the_point_limit() -> None:
    labels = {name: spec[1] for name, spec in RANGES.items()}
    assert labels == {"24h": "5m", "7d": "15m", "30d": "1h", "90d": "6h", "1y": "1d"}
    assert {name: spec[3] // spec[2] for name, spec in RANGES.items()} == POINTS
    assert max(POINTS.values()) <= MAX_POINTS


def _store_service(store: MetricStore, adapter: _RealAdapter) -> TimeseriesService:
    service = TimeseriesService(fresh_database(), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    service.attach_store(store)
    return service


def test_the_payload_marks_a_partly_covered_bucket_as_partial_and_never_as_complete(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    slot = (NOW - timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
    store.append_point("spam.scanned", TIER_RAW, Point(slot, 4, "rspamd"))
    for step in (3, 4, 5):
        store.append_point("spam.scanned", TIER_RAW, Point(slot + step * timedelta(minutes=5), 1, "rspamd"))
    points = {p["ts"]: p for p in _store_service(store, adapter).query(ACTOR, "spam.scanned", "7d")["points"]}
    partial = points[slot.strftime("%Y-%m-%dT%H:%M:%SZ")]
    assert (partial["value"], partial["partial"], partial["complete"]) == (None, 4, False)
    assert partial["coverage"] == {"valid": 1, "expected": 3}
    full = points[(slot + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")]
    assert (full["value"], full["partial"], full["complete"]) == (3, None, True)


def test_the_payload_flags_a_bucket_that_mixes_two_sources(tmp_path: Path) -> None:
    store = MetricStore(tmp_path)
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    slot = (NOW - timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
    for step, source in enumerate(["rspamd", "rspamd", "log"]):
        store.append_point("spam.scanned", TIER_RAW, Point(slot + step * timedelta(minutes=5), 1, source))
    body = _store_service(store, adapter).query(ACTOR, "spam.scanned", "7d")
    point = next(p for p in body["points"] if p["ts"] == slot.strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert (point["mixed"], point["complete"], point["value"], point["partial"]) == (True, False, None, None)


def _insert_row(database: Database, stamp: str, value: int) -> None:
    database.execute(
        "INSERT INTO metric_samples (metric, bucket_ts, raw_counter, value, gap, gap_reason, source) "
        "VALUES ('spam.scanned', ?, ?, ?, 0, NULL, 'rspamd')",
        (stamp, value, value),
    )


def test_a_takeover_that_skipped_a_malformed_row_is_not_marked_complete_and_can_be_repeated(tmp_path: Path) -> None:
    database = fresh_database()
    good = (NOW - timedelta(hours=1)).isoformat()
    _insert_row(database, good, 4)
    _insert_row(database, "not-a-timestamp", 9)
    store = MetricStore(tmp_path / "tsdb")
    assert import_metric_samples(database, store) == 1
    assert takeover_state(store) is not None
    state = takeover_state(store)
    assert (state["complete"], state["imported"], state["skipped"]) == (False, 1, 1)
    assert import_metric_samples(database, store) == 0  # repeated: nothing is written twice
    assert len(store.query("spam.scanned", TIER_RAW, NOW - timedelta(hours=2), NOW)) == 1
    database.execute("DELETE FROM metric_samples WHERE bucket_ts = 'not-a-timestamp'")
    _insert_row(database, (NOW - timedelta(minutes=30)).isoformat(), 5)
    assert import_metric_samples(database, store) == 1
    state = takeover_state(store)
    assert (state["complete"], state["imported"], state["skipped"]) == (True, 2, 0)
    assert import_metric_samples(database, store) == 0
    assert len(store.query("spam.scanned", TIER_RAW, NOW - timedelta(hours=2), NOW)) == TWO


def test_the_takeover_never_overwrites_a_point_the_store_already_holds(tmp_path: Path) -> None:
    database = fresh_database()
    moment = NOW - timedelta(hours=1)
    _insert_row(database, moment.isoformat(), 4)
    store = MetricStore(tmp_path / "tsdb")
    store.append_point("spam.scanned", TIER_RAW, Point(moment, 99, "rspamd"))
    assert import_metric_samples(database, store) == 0
    assert store.query("spam.scanned", TIER_RAW, moment, NOW)[0].value == OVERWRITE_GUARD


def test_the_spam_rate_tile_reads_the_store_the_sampler_writes_to(tmp_path: Path) -> None:
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    services = build_services(fresh_database(), ServiceParts(adapter=adapter))
    services.use_metric_store(MetricStore(tmp_path))
    start = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=5 * SPAM_STEPS)
    for step in range(SPAM_STEPS):
        adapter.counters = {"scanned": ("rspamd", 100 * step), "spam": ("rspamd", 10 * step)}
        services.sampler.sample_once(start + timedelta(minutes=5 * step))
    answer = services.dashboard.spam_value()
    assert answer["rate"] == pytest.approx(0.1)
    assert answer["coverage"]["valid"] == SPAM_STEPS - 1
