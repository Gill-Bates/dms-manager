#!/usr/bin/env python3
#
# tests/services/test_metrics.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Delta calculation, measurement gaps, 24 h aggregation, spam rate and the time-series JSON."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.services.metrics import (
    CUMULATIVE_METRICS,
    GAP_COUNTER_RESET,
    GAP_MISSED,
    GAP_QUERY_FAILED,
    HOURS_24,
    Delta,
    Probe,
    UnknownMetricError,
    UnsupportedRangeError,
    aggregate_hourly,
    compute_deltas,
    spam_rate,
    timeseries_payload,
)
from app.services.metrics_sampler import METRIC_DEFINITIONS

INTERVAL = timedelta(minutes=5)
START = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
EXAMPLES = 300


def ts(index: int) -> datetime:
    return START + index * INTERVAL


def probes(counters, **flags):
    return [Probe(ts(index), counter, **flags) for index, counter in enumerate(counters)]


def test_consecutive_counters_give_deltas_and_the_first_probe_has_no_base():
    deltas = compute_deltas(probes([10, 15, 15, 40]), INTERVAL)
    assert [(delta.value, delta.gap_reason) for delta in deltas] == [
        (None, GAP_MISSED),
        (5, None),
        (0, None),
        (25, None),
    ]


def test_a_reset_is_a_gap_and_the_lower_counter_is_the_new_base():
    deltas = compute_deltas(probes([100, 5, 9]), INTERVAL)
    assert [(delta.value, delta.gap_reason) for delta in deltas] == [
        (None, GAP_MISSED),
        (None, GAP_COUNTER_RESET),
        (4, None),
    ]


def test_a_failed_probe_is_a_gap_and_the_next_valid_probe_has_no_base():
    deltas = compute_deltas(probes([10, None, 20, 25]), INTERVAL)
    assert [(delta.value, delta.gap_reason) for delta in deltas] == [
        (None, GAP_MISSED),
        (None, GAP_QUERY_FAILED),
        (None, GAP_MISSED),
        (5, None),
    ]


def test_missing_probes_between_two_valid_ones_make_a_gap():
    spread = [Probe(ts(0), 10), Probe(ts(1), 12), Probe(ts(4), 30)]
    assert [delta.gap_reason for delta in compute_deltas(spread, INTERVAL)] == [GAP_MISSED, None, GAP_MISSED]


def test_a_detected_restart_marks_the_interval_as_gap_even_if_the_counter_grew():
    deltas = compute_deltas([Probe(ts(0), 10), Probe(ts(1), 50, restarted=True), Probe(ts(2), 55)], INTERVAL)
    assert [(delta.value, delta.gap_reason) for delta in deltas] == [
        (None, GAP_MISSED),
        (None, GAP_COUNTER_RESET),
        (5, None),
    ]


counter_steps = st.one_of(
    st.tuples(st.just("grow"), st.integers(min_value=0, max_value=1000)),
    st.tuples(st.just("reset"), st.integers(min_value=0, max_value=50)),
    st.tuples(st.just("fail"), st.just(0)),
)


@settings(max_examples=EXAMPLES, deadline=None)
@given(start=st.integers(min_value=0, max_value=10_000), steps=st.lists(counter_steps, max_size=40))
def test_property_deltas_are_never_negative_and_every_gap_has_a_reason(start, steps):
    counter, counters = start, [start]
    for kind, amount in steps:
        if kind == "grow":
            counter += amount
            counters.append(counter)
        elif kind == "reset":
            counter = amount
            counters.append(counter)
        else:
            counters.append(None)
    deltas = compute_deltas(probes(counters), INTERVAL)
    assert len(deltas) == len(counters)
    for index, delta in enumerate(deltas):
        assert (delta.value is None) == (delta.gap_reason is not None)
        assert delta.value is None or delta.value >= 0
        if counters[index] is None:
            assert delta.gap_reason == GAP_QUERY_FAILED
        elif index == 0 or counters[index - 1] is None:
            assert delta.gap_reason == GAP_MISSED
        elif counters[index] < counters[index - 1]:
            assert delta.gap_reason == GAP_COUNTER_RESET
        else:
            assert delta.value == counters[index] - counters[index - 1]


@settings(max_examples=EXAMPLES, deadline=None)
@given(increments=st.lists(st.integers(min_value=0, max_value=500), min_size=1, max_size=40))
def test_property_a_monotone_series_sums_to_the_counter_difference(increments):
    counters = [0]
    for increment in increments:
        counters.append(counters[-1] + increment)
    deltas = compute_deltas(probes(counters), INTERVAL)
    assert sum(delta.value for delta in deltas if delta.value is not None) == counters[-1] - counters[0]


def hour_deltas(hour_start: datetime, values: list[int | None]) -> list[Delta]:
    return [
        Delta(hour_start + index * INTERVAL, value, None if value is not None else GAP_MISSED, value)
        for index, value in enumerate(values)
    ]


END = datetime(2026, 11, 27, 10, 30, tzinfo=UTC)
LAST_FULL_HOUR = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


def test_a_bucket_is_a_sum_only_when_every_expected_interval_is_valid():
    complete = hour_deltas(LAST_FULL_HOUR, [1] * 12)
    buckets = aggregate_hourly(complete, end=END, interval=INTERVAL)
    assert len(buckets) == HOURS_24
    assert buckets[-1].ts == LAST_FULL_HOUR
    assert (buckets[-1].value, buckets[-1].partial, buckets[-1].gap) == (12, None, False)
    assert buckets[0].gap


def test_an_incomplete_bucket_is_null_with_the_partial_sum_as_separate_information():
    deltas = hour_deltas(LAST_FULL_HOUR, [4, None, 6, *([1] * 9)])
    bucket = aggregate_hourly(deltas, end=END, interval=INTERVAL)[-1]
    assert (bucket.value, bucket.partial, bucket.gap) == (None, 19, True)
    assert (bucket.valid_intervals, bucket.expected_intervals) == (11, 12)


def test_a_bucket_without_any_valid_interval_has_no_partial_sum():
    bucket = aggregate_hourly(hour_deltas(LAST_FULL_HOUR, [None] * 12), end=END, interval=INTERVAL)[-1]
    assert (bucket.value, bucket.partial, bucket.valid_intervals) == (None, None, 0)


@settings(max_examples=EXAMPLES, deadline=None)
@given(values=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=100)), min_size=12, max_size=12))
def test_property_a_complete_bucket_equals_the_sum_and_any_missing_interval_gives_null(values):
    bucket = aggregate_hourly(hour_deltas(LAST_FULL_HOUR, values), end=END, interval=INTERVAL)[-1]
    if None in values:
        assert bucket.value is None
        assert bucket.gap
    else:
        assert bucket.value == sum(values)


def interval_deltas(values):
    return [Delta(ts(index), value, None if value is not None else GAP_MISSED) for index, value in enumerate(values)]


def test_spam_rate_uses_only_intervals_where_both_counters_are_valid_and_reports_coverage():
    spam = interval_deltas([1, None, 2, 3])
    scanned = interval_deltas([10, 10, None, 20])
    result = spam_rate(spam, scanned, expected_intervals=4)
    assert result.rate == pytest.approx(4 / 30)
    assert (result.valid_intervals, result.expected_intervals, result.coverage) == (2, 4, 0.5)


def test_spam_rate_is_not_available_without_valid_intervals_or_with_zero_denominator():
    none_valid = spam_rate(interval_deltas([None]), interval_deltas([5]), expected_intervals=1)
    zero = spam_rate(interval_deltas([0]), interval_deltas([0]), expected_intervals=1)
    assert none_valid.rate is None
    assert none_valid.reason
    assert zero.rate is None
    assert zero.valid_intervals == 1


def row(index, value, reason=None, source="simulated"):
    return {
        "metric": "spam.scanned",
        "bucket_ts": ts(index).isoformat(),
        "raw_counter": value,
        "value": value,
        "gap": int(value is None),
        "gap_reason": reason,
        "source": source,
    }


def test_timeseries_json_carries_timestamps_values_gap_flags_and_the_simulation_field():
    rows = [row(index, 1) for index in range(12)]
    payload = timeseries_payload("spam.scanned", rows, now=datetime(2026, 11, 26, 12, 0, tzinfo=UTC), interval=INTERVAL)
    assert json.loads(json.dumps(payload)) == payload
    assert payload["simulated"] is True
    assert payload["sources"] == ["simulated"]
    point = next(point for point in payload["points"] if point["ts"] == "2026-11-26T10:00:00Z")
    assert point == {
        "ts": "2026-11-26T10:00:00Z",
        "value": 12,
        "gap": False,
        "partial": None,
        "coverage": {"valid": 12, "expected": 12},
    }
    gap_point = payload["points"][0]
    assert (gap_point["value"], gap_point["gap"]) == (None, True)


def test_timeseries_rejects_unknown_metrics_and_ranges():
    now = datetime(2026, 11, 27, tzinfo=UTC)
    with pytest.raises(UnknownMetricError):
        timeseries_payload("queue.size", [], now=now, interval=INTERVAL)
    with pytest.raises(UnsupportedRangeError):
        timeseries_payload("mail.inbound", [], now=now, interval=INTERVAL, range_="7d")


def test_every_sampled_metric_is_a_known_cumulative_metric_and_vice_versa():
    names = [definition.name for definition in METRIC_DEFINITIONS]
    assert len(names) == len(set(names))
    assert set(names) == CUMULATIVE_METRICS
    for name in names:
        assert timeseries_payload(name, [], now=START, interval=INTERVAL)["metric"] == name
    with pytest.raises(UnknownMetricError):
        timeseries_payload("mail.unknown", [], now=START, interval=INTERVAL)
