#!/usr/bin/env python3
#
# tests/services/test_metrics_sampler.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Sampler against the simulated counters: capability gate, gaps, retention, data minimization, JSON."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.adapters.base import Availability, CapabilityObservation
from app.adapters.simulated import CounterSnapshot, SimulatedDmsAdapter
from app.db.sqlite.repositories import MetricSampleRepository, SettingsRepository
from app.metrics.tsdb import MetricStore
from app.schemas.capabilities import Capability
from app.services.metrics import GAP_COUNTER_RESET, GAP_MISSED, GAP_QUERY_FAILED, timeseries_payload
from app.services.metrics_sampler import (
    METRIC_DEFINITIONS,
    SOURCE_SIMULATED,
    MetricsSampler,
    SamplerOptions,
    available_capabilities,
)
from app.settings.registry import (
    KEY_METRICS_AGGREGATE_DAYS,
    KEY_METRICS_RAW_DAYS,
    SettingValueError,
    default_registry,
)
from tests.services.doubles import fresh_database

OPTIONS = SamplerOptions()

PARTIAL_INTERVALS = 11
# The simulated adapter has no per-action Rspamd counters; only a live reader samples those.
METRIC_COUNT = sum(not definition.live_only for definition in METRIC_DEFINITIONS)
REJECT_COUNTER = 3
T0 = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
ALL = frozenset({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS})


@pytest.fixture
def adapter():
    return SimulatedDmsAdapter()


def build(adapter, proven=ALL, options=OPTIONS):
    database = fresh_database()
    return MetricsSampler(database, adapter, lambda: proven, options), database


def rows(database, metric="spam.scanned"):
    return MetricSampleRepository(database).range(metric, T0 - timedelta(days=30), T0 + timedelta(days=30))


def test_nothing_is_written_without_a_proven_capability(adapter):
    sampler, database = build(adapter, proven=frozenset())
    assert sampler.sample_once(T0) == 0
    assert database.query_all("SELECT * FROM metric_samples") == []


def test_only_metrics_with_a_proven_capability_are_sampled(adapter):
    sampler, _ = build(adapter, proven=frozenset({Capability.SPAM_STATISTICS}))
    assert sampler.sample_once(T0) == METRIC_COUNT // 2
    sampler, _ = build(adapter, proven=frozenset({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}))
    assert sampler.sample_once(T0) == METRIC_COUNT
    sampler, _ = build(adapter, proven=frozenset({Capability.MAIL_QUEUE_READ, Capability.RSPAMD}))
    assert sampler.sample_once(T0) == 0


def test_capabilities_come_from_the_adapter_observations_that_report_them_available(adapter):
    adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
    available = available_capabilities(adapter.detect_capabilities())
    assert Capability.SPAM_STATISTICS in available
    assert Capability.MAIL_QUEUE_READ not in available
    assert (
        available_capabilities([CapabilityObservation(capability=Capability.LOG_ACCESS, state="unknown")])
        == frozenset()
    )


def test_samples_carry_the_source_simulated_and_the_first_one_has_no_base(adapter):
    sampler, database = build(adapter)
    adapter.advance_counters(scanned=10)
    sampler.sample_once(T0)
    adapter.advance_counters(scanned=7)
    sampler.sample_once(T0 + OPTIONS.interval)
    first, second = rows(database)
    assert (first["value"], first["gap"], first["gap_reason"], first["raw_counter"]) == (None, 1, GAP_MISSED, 10)
    assert (second["value"], second["gap"], second["raw_counter"]) == (7, 0, 17)
    assert {row["source"] for row in rows(database)} == {SOURCE_SIMULATED}


def test_a_counter_reset_a_failed_query_and_a_missed_interval_are_stored_as_gaps(adapter):
    sampler, database = build(adapter)
    adapter.advance_counters(scanned=50)
    sampler.sample_once(T0)
    adapter.reset_counters()
    sampler.sample_once(T0 + OPTIONS.interval)
    adapter.advance_counters(scanned=3)
    sampler.sample_once(T0 + 2 * OPTIONS.interval)
    adapter.fail_counter_queries()
    sampler.sample_once(T0 + 3 * OPTIONS.interval)
    adapter.fail_counter_queries(failing=False)
    sampler.sample_once(T0 + 4 * OPTIONS.interval)
    sampler.sample_once(T0 + 7 * OPTIONS.interval)
    result = [(row["value"], row["gap_reason"]) for row in rows(database)]
    assert result == [
        (None, GAP_MISSED),
        (None, GAP_COUNTER_RESET),
        (3, None),
        (None, GAP_QUERY_FAILED),
        (None, GAP_MISSED),
        (None, GAP_MISSED),
    ]
    assert all(row["value"] is None or row["value"] >= 0 for row in rows(database))
    assert rows(database)[3]["raw_counter"] is None


def test_a_detected_restart_marks_the_interval_as_gap(adapter):
    sampler, database = build(adapter)
    sampler.sample_once(T0)
    adapter.advance_counters(scanned=5)
    sampler.sample_once(T0 + OPTIONS.interval, restarted=True)
    assert rows(database)[1]["gap_reason"] == GAP_COUNTER_RESET


def test_a_counter_source_that_is_not_simulated_is_never_written():
    class LiveLooking:
        def read_counters(self):
            return CounterSnapshot(scanned=1, spam=0, inbound=1, outbound=1, source="rspamd")

    database = fresh_database()
    sampler = MetricsSampler(database, LiveLooking(), lambda: ALL)
    assert sampler.sample_once(T0) == 0
    assert database.query_all("SELECT * FROM metric_samples") == []


@pytest.mark.parametrize("interval", [timedelta(0), timedelta(seconds=-5), timedelta(milliseconds=500)])
def test_a_sampling_interval_below_one_second_is_rejected(interval):
    with pytest.raises(ValueError, match="at least one second"):
        SamplerOptions(interval=interval)
    assert SamplerOptions().interval == timedelta(minutes=5)


def test_a_changed_counter_source_starts_a_new_baseline_without_a_traffic_delta():
    source = {"name": "simulated", "value": 100}

    def live():
        return {"scanned": (source["name"], source["value"])}

    database = fresh_database()
    sampler = MetricsSampler(database, SimulatedDmsAdapter(), lambda: ALL, SamplerOptions(live=live))
    sampler.sample_once(T0)
    source.update(name="rspamd", value=100_000)
    sampler.sample_once(T0 + OPTIONS.interval)
    second = rows(database)[1]
    assert second["source"] == "rspamd"
    assert second["value"] is None


def test_per_action_counters_are_sampled_only_from_a_live_reader_and_an_unreported_action_is_a_gap():
    def live():
        return {
            "scanned": ("rspamd", 10),
            "action_reject": ("rspamd", REJECT_COUNTER),
            "action_greylist": ("rspamd", None),
        }

    database = fresh_database()
    sampler = MetricsSampler(database, SimulatedDmsAdapter(), lambda: ALL, SamplerOptions(live=live))
    assert sampler.sample_once(T0) == len(METRIC_DEFINITIONS)
    sampler.sample_once(T0 + OPTIONS.interval)
    assert rows(database, "spam.action.reject")[0]["raw_counter"] == REJECT_COUNTER
    greylist = rows(database, "spam.action.greylist")[1]
    assert (greylist["value"], greylist["gap_reason"]) == (None, GAP_QUERY_FAILED)


def test_purge_keeps_a_sample_exactly_at_the_age_limit_and_removes_older_ones(adapter):
    options = SamplerOptions(retention=timedelta(days=7))
    sampler, database = build(adapter, options=options)
    now = T0 + timedelta(days=10)
    for moment in (now - timedelta(days=7, minutes=5), now - timedelta(days=7), now - timedelta(days=1)):
        sampler.sample_once(moment)
    assert sampler.purge(now) == METRIC_COUNT
    assert [row["bucket_ts"] for row in rows(database)] == [
        (now - timedelta(days=7)).isoformat(),
        (now - timedelta(days=1)).isoformat(),
    ]


def test_no_address_or_log_content_reaches_the_database(adapter):
    adapter.append_log("mail", "postfix/smtp: from=<secret.person@example.org> to=<other@example.net> subject=Hello")
    sampler, database = build(adapter)
    adapter.advance_counters(inbound=2, scanned=2)
    sampler.sample_once(T0)
    dump = " ".join(
        str(value) for record in database.query_all("SELECT * FROM metric_samples") for value in tuple(record)
    )
    assert "@" not in dump
    assert "secret" not in dump
    columns = {row["name"] for row in database.query_all("PRAGMA table_info(metric_samples)")}
    assert columns == {"metric", "bucket_ts", "raw_counter", "value", "gap", "gap_reason", "source"}


def test_timeseries_json_marks_gaps_and_the_simulation(adapter):
    sampler, database = build(adapter)
    base = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
    for index in range(12):
        adapter.advance_counters(scanned=1)
        sampler.sample_once(base + index * OPTIONS.interval)
    adapter.reset_counters()
    sampler.sample_once(base + 12 * OPTIONS.interval)
    payload = timeseries_payload(
        "spam.scanned", rows(database), now=datetime(2026, 11, 27, 10, 30, tzinfo=UTC), interval=OPTIONS.interval
    )
    by_ts = {point["ts"]: point for point in payload["points"]}
    hour_8, hour_9 = (by_ts[f"2026-11-27T{hour:02d}:00:00Z"] for hour in (8, 9))
    assert hour_8["gap"] is True
    assert hour_8["value"] is None
    assert hour_8["partial"] == PARTIAL_INTERVALS
    assert hour_9["gap"] is True
    assert payload["simulated"] is True
    assert set(hour_8) == {"ts", "value", "gap", "partial", "coverage"}


def test_the_background_task_samples_until_it_is_stopped(adapter):
    options = SamplerOptions(interval=timedelta(seconds=1), purge_every=timedelta(milliseconds=20))
    database = fresh_database()
    sampler = MetricsSampler(database, adapter, lambda: ALL, options)

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(sampler.run(stop))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if database.query_all("SELECT 1 FROM metric_samples"):
                break
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert database.query_all("SELECT 1 FROM metric_samples")


def test_the_configured_retention_reaches_the_store_at_the_next_purge_and_invalid_values_are_ignored(adapter, tmp_path):
    sampler, database = build(adapter)
    store = MetricStore(tmp_path / "tsdb")
    sampler.attach_store(store)
    settings = SettingsRepository(database)
    raw_days = 60
    settings.set(KEY_METRICS_RAW_DAYS, raw_days)
    settings.set(KEY_METRICS_AGGREGATE_DAYS, 500)
    sampler.purge(T0)
    assert store.retention_days == (raw_days, 500)
    settings.set(KEY_METRICS_RAW_DAYS, 5)
    sampler.purge(T0)
    assert store.retention_days[0] == raw_days
    registry = default_registry()
    for key, bad in ((KEY_METRICS_RAW_DAYS, 29), (KEY_METRICS_AGGREGATE_DAYS, 365)):
        with pytest.raises(SettingValueError):
            registry.validate(key, bad)


def test_a_failing_store_append_is_a_failed_round_that_reports_nothing_as_written(adapter, tmp_path):
    changed = []
    sampler, database = build(adapter, options=SamplerOptions(changed=lambda: changed.append(1)))
    store = MetricStore(tmp_path / "tsdb")
    sampler.attach_store(store)
    calls = []
    real_append = store.append_point

    def failing_second(metric, tier, point):
        calls.append(metric)
        if len(calls) > 1:
            raise OSError
        real_append(metric, tier, point)

    store.append_point = failing_second
    with pytest.raises(OSError):
        sampler.sample_once(T0)
    assert changed == []
    assert not database.query_all("SELECT 1 FROM metric_samples")
