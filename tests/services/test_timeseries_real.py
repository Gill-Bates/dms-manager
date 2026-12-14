#!/usr/bin/env python3
#
# tests/services/test_timeseries_real.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read side of the time series for a real (non-simulated) adapter with live counters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.adapters.base import Availability, CapabilityObservation
from app.schemas.capabilities import Capability
from app.services.metrics_sampler import MetricsSampler, SamplerOptions
from app.services.ports import Actor
from app.services.tiles import TileState
from app.services.timeseries import REASON_NO_CAPABILITY, REASON_NOT_WIRED, TimeseriesService
from tests.services.doubles import NoOperationAdapter, fresh_database

NOW = datetime(2026, 11, 28, 12, 30, tzinfo=UTC)
ACTOR = Actor("admin", "10.0.0.1")


class _AllowAll:
    def require(self, *_args: object) -> None:
        return None


class _RealAdapter(NoOperationAdapter):
    def __init__(self, available: set[Capability], counters: dict) -> None:
        self._available = available
        self.counters = counters

    def detect_capabilities(self):
        return [
            CapabilityObservation(
                capability=c, state=Availability.AVAILABLE if c in self._available else Availability.UNAVAILABLE
            )
            for c in Capability
        ]

    def read_live_counters(self):
        return self.counters


class _NoLive(NoOperationAdapter):
    """An adapter without live counters."""


def _sampled(adapter, hours=26):
    database = fresh_database()
    options = SamplerOptions(live=adapter.read_live_counters)
    sampler = MetricsSampler(database, None, lambda: set(Capability), options)
    start = NOW - timedelta(hours=hours)
    for step in range(hours * 12 + 1):
        adapter.counters = {"scanned": ("rspamd", 10 * step), "inbound": ("log", None)}
        sampler.sample_once(start + timedelta(minutes=5 * step))
    return database


def test_real_adapter_with_live_counters_serves_real_points_without_simulation_flag():
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    service = TimeseriesService(_sampled(adapter), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    body = service.query(ACTOR, "spam.scanned")
    assert body["state"] == TileState.AVAILABLE.value
    assert body["simulated"] is False
    assert body["sources"] == ["rspamd"]
    assert [p["value"] for p in body["points"] if not p["gap"]][-1] == 120  # noqa: PLR2004


def test_a_metric_whose_source_failed_has_only_gaps_not_zeros():
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    service = TimeseriesService(_sampled(adapter), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    body = service.query(ACTOR, "mail.inbound")
    assert body["state"] == TileState.AVAILABLE.value
    assert all(p["gap"] and p["value"] is None for p in body["points"])


def test_missing_capability_and_missing_live_source_stay_unavailable_with_reason():
    adapter = _RealAdapter({Capability.SPAM_STATISTICS}, {})
    service = TimeseriesService(fresh_database(), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    body = service.query(ACTOR, "mail.inbound")
    assert (body["state"], body["reason"], body["points"]) == (TileState.UNAVAILABLE.value, REASON_NO_CAPABILITY, [])
    body = TimeseriesService(fresh_database(), _NoLive(), _AllowAll(), SamplerOptions(), lambda: NOW).query(
        ACTOR, "mail.inbound"
    )
    assert (body["state"], body["reason"]) == (TileState.UNAVAILABLE.value, REASON_NOT_WIRED)


@pytest.mark.parametrize(("rounds", "pending"), [(1, True), (2, False)])
def test_the_series_is_pending_until_the_sampler_has_finished_a_base_and_a_first_delta_round(rounds, pending):
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    database = fresh_database()
    sampler = MetricsSampler(database, None, lambda: set(Capability), SamplerOptions(live=adapter.read_live_counters))
    for step in range(rounds):
        adapter.counters = {"scanned": ("rspamd", None), "inbound": ("log", None)}
        sampler.sample_once(NOW - timedelta(minutes=5 * (rounds - step)))
    body = TimeseriesService(database, adapter, _AllowAll(), SamplerOptions(), lambda: NOW).query(ACTOR, "spam.scanned")
    assert body["pending"] is pending


def test_a_series_with_valid_intervals_and_an_unavailable_one_are_not_pending():
    adapter = _RealAdapter({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS}, {})
    service = TimeseriesService(_sampled(adapter), adapter, _AllowAll(), SamplerOptions(), lambda: NOW)
    assert service.query(ACTOR, "spam.scanned")["pending"] is False
    unavailable = TimeseriesService(fresh_database(), _NoLive(), _AllowAll(), SamplerOptions(), lambda: NOW)
    assert unavailable.query(ACTOR, "mail.inbound")["pending"] is False
