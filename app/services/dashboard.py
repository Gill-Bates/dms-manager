#!/usr/bin/env python3
#
# app/services/dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Tile states and values of the dashboard (design C.10, Requirements 50.1, 50.11, 50.12, 51.8).

The Service_Layer decides per tile whether a value may be shown. A tile whose backend interface is not
proven carries the state "unavailable" (or "unknown") with the reason and no value. With the
simulated adapter a tile whose capability the simulation provides is "simulated"; every other tile keeps
the state the evidence of the Capability_Matrix gives.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.adapters.base import DmsAdapter
from app.adapters.capability_matrix import CapabilityMatrix
from app.adapters.contract import QueueReadingState
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, DriftRepository, MetricSampleRepository
from app.metrics.tsdb import TIER_RAW, MetricStore
from app.schemas.capabilities import Capability
from app.services.dms_views import DmsViewService, NotSupportedError
from app.services.metrics import (
    HOURS_24,
    Delta,
    deltas_from_rows,
    expected_per_hour,
    spam_rate,
)
from app.services.metrics_sampler import SamplerOptions, available_capabilities
from app.services.ports import Actor, PermissionChecker
from app.services.quota_tile import TILE_ID as QUOTA_TILE_ID
from app.services.quota_tile import quota_tile
from app.services.quota_usage import QuotaUsageSource
from app.services.staging import PERMISSION_VIEW, STATUS_IN_REVIEW, STATUS_STAGED
from app.services.tiles import (
    TILES,
    TileDefinition,
    TileKind,
    TileState,
    TileStatus,
    evidence_from_matrix,
    tile_status,
)

STATE_HEALTHY = "Healthy"
STATE_DEGRADED = "degraded"
STATE_UNKNOWN = "unknown"
_TRAFFIC_TILE = next(tile for tile in TILES if tile.id == "traffic-24h")
_ACTIVE = "active"
_INACTIVE = "inactive"


@dataclass(frozen=True)
class TileView:
    """One tile as the API shows it; ``value`` is None unless the state allows a value."""

    id: str
    title: str
    kind: TileKind
    source: str
    state: TileState
    reason: str
    simulated: bool
    value: dict[str, Any] | None


@dataclass(frozen=True)
class DashboardDependencies:
    database: Database
    adapter: DmsAdapter
    matrix: CapabilityMatrix
    views: DmsViewService
    permissions: PermissionChecker
    quota_usage: QuotaUsageSource | None = None


class DashboardService:
    def __init__(
        self,
        dependencies: DashboardDependencies,
        sampler_options: SamplerOptions,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = dependencies.database
        self._adapter = dependencies.adapter
        self._evidence = evidence_from_matrix(dependencies.matrix)
        self._views = dependencies.views
        self._permissions = dependencies.permissions
        self._sampler_options = sampler_options
        self._clock = clock
        self._quota_usage = dependencies.quota_usage
        self._store: MetricStore | None = None

    def use_metric_store(self, store: MetricStore) -> None:
        """Read the spam rate from the embedded metric store, where the sampler writes once it is attached."""
        self._store = store

    def use_quota_usage(self, source: QuotaUsageSource | None) -> None:
        """Late wiring of the quota source, used by the prototype for its demo snapshot."""
        self._quota_usage = source

    def tile_states(self) -> dict[str, TileStatus]:
        """The state of every tile from the evidence and, for a simulated adapter, the simulated capabilities."""
        available = available_capabilities(self._adapter.detect_capabilities())
        return {tile.id: self._status(tile, available) for tile in TILES}

    def tiles(self, actor: Actor) -> list[TileView]:
        self._permissions.require(actor, PERMISSION_VIEW)
        states = self.tile_states()
        simulated = bool(self._adapter.simulated)
        quota_status, quota_value = quota_tile(self._quota_usage, simulated=simulated)
        states[QUOTA_TILE_ID] = quota_status
        return [
            TileView(
                id=tile.id,
                title=tile.title,
                kind=tile.kind,
                source=tile.source,
                state=states[tile.id].state,
                reason=states[tile.id].reason,
                simulated=simulated and states[tile.id].state is TileState.SIMULATED,
                value=quota_value
                if tile.id == QUOTA_TILE_ID
                else (self._value(actor, tile) if states[tile.id].value_allowed else None),
            )
            for tile in TILES
        ]

    def _status(self, tile: TileDefinition, available: frozenset[Capability]) -> TileStatus:
        if not tile.capabilities:
            return tile_status(tile, self._evidence)
        if not self._adapter.simulated:
            live = hasattr(self._adapter, "read_live_counters") and bool(available & set(tile.capabilities))
            return tile_status(tile, self._evidence, live_sampling=live)
        if available & set(tile.capabilities):
            return tile_status(tile, self._evidence, simulated=True)
        base = tile_status(tile, self._evidence)
        if base.state is TileState.AVAILABLE:
            return TileStatus(tile.id, TileState.UNAVAILABLE, "the simulated adapter does not provide this function")
        return base

    def _value(self, actor: Actor, tile: TileDefinition) -> dict[str, Any] | None:
        readers: dict[str, Callable[[], dict[str, Any] | None]] = {
            "mailboxes": lambda: self._mailbox_value(actor),
            "queue": lambda: self._queue_value(actor),
            "dms-status": lambda: self._service_value(actor),
            "spam-rate": self.spam_value,
            "pending-changes": self._pending_value,
            "drift": self._drift_value,
        }
        reader = readers.get(tile.id)
        return None if reader is None else reader()

    def _pending_value(self) -> dict[str, Any]:
        repository = ChangeSetRepository(self._db)
        return {"count": sum(len(repository.list_all(status)) for status in (STATUS_STAGED, STATUS_IN_REVIEW))}

    def last_successful_check(self) -> str | None:
        """Time of the latest completely read DMS check, or None when none ever succeeded."""
        latest = DriftRepository(self._db).latest_check(complete_only=True)
        return None if latest is None else str(latest["checked_at"])

    def _drift_value(self) -> dict[str, Any]:
        latest = DriftRepository(self._db).latest_check()
        if latest is None:
            return {"checked": False}
        return {
            "checked": True,
            "checked_at": latest["checked_at"],
            "complete": bool(latest["complete"]),
            "drift_count": latest["drift_count"],
        }

    def _mailbox_value(self, actor: Actor) -> dict[str, Any] | None:
        try:
            mailboxes = self._views.mailboxes(actor).data
            domains = self._views.domains(actor).data
        except NotSupportedError:
            return None
        return {"mailboxes": len(mailboxes), "domains": len(domains)}

    def _queue_value(self, actor: Actor) -> dict[str, Any]:
        """Counts only for a complete reading; unknown and unsupported carry none, so they are never 0."""
        status = self._views.queue_status(actor)
        counted = status.state in (QueueReadingState.KNOWN, QueueReadingState.ZERO)
        shown = "stale" if counted and status.stale else status.state.value
        return {
            "state": shown,
            "reason": status.reason.value if status.reason else None,
            "total": status.total if counted else None,
            "deferred": status.deferred if counted else None,
            "measured_at": status.measured_at.isoformat() if status.measured_at else None,
        }

    def _service_value(self, actor: Actor) -> dict[str, Any] | None:
        try:
            services = self._views.service_status(actor).data
        except NotSupportedError:
            return None
        states = {service.state for service in services}
        if _INACTIVE in states:
            overall = STATE_DEGRADED
        elif states == {_ACTIVE}:
            overall = STATE_HEALTHY
        else:
            overall = STATE_UNKNOWN
        return {"overall": overall, "services": [{"service": item.service, "state": item.state} for item in services]}

    def _deltas(self, metric: str, since: datetime, now: datetime) -> list[Delta]:
        if self._store is None:
            return deltas_from_rows(MetricSampleRepository(self._db).range(metric, since, now))
        return [
            Delta(point.ts, point.value, point.gap_reason, point.raw_counter)
            for point in self._store.query(metric, TIER_RAW, since, now)
        ]

    def traffic_totals(self) -> tuple[int | None, int | None]:
        """Inbound and outbound mail of the last 24 hours; None per direction without a single valid interval."""
        if self._status(_TRAFFIC_TILE, available_capabilities(self._adapter.detect_capabilities())).state not in {
            TileState.AVAILABLE,
            TileState.SIMULATED,
        }:
            return None, None
        now = self._clock()
        since = now - timedelta(hours=HOURS_24)
        totals: list[int | None] = []
        for metric in ("mail.inbound", "mail.outbound"):
            values = [delta.value for delta in self._deltas(metric, since, now) if delta.value is not None]
            totals.append(sum(values) if values else None)
        return totals[0], totals[1]

    def spam_value(self) -> dict[str, Any]:
        now = self._clock()
        since = now - timedelta(hours=HOURS_24)
        spam = self._deltas("spam.rejected_or_junk", since, now)
        scanned = self._deltas("spam.scanned", since, now)
        expected = HOURS_24 * expected_per_hour(self._sampler_options.interval)
        result = spam_rate(spam, scanned, expected_intervals=expected)
        return {
            "rate": result.rate,
            "reason": result.reason,
            "coverage": {"valid": result.valid_intervals, "expected": result.expected_intervals},
        }
