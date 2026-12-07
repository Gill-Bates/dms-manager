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
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from app.adapters import imap_quota
from app.adapters.base import DmsAdapter
from app.adapters.capability_matrix import CapabilityMatrix, Evidence
from app.adapters.contract import QueueReadingState, ServiceRole, ServiceState
from app.adapters.v17.definitions import CORE_SERVICES
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, DriftRepository, MetricSampleRepository
from app.metrics.tsdb import TIER_RAW, MetricStore
from app.schemas.capabilities import Capability
from app.services.dms_views import DmsUnavailableError, DmsViewService, NotSupportedError
from app.services.metrics import (
    HOURS_24,
    Delta,
    deltas_from_rows,
    expected_per_hour,
    first_interval_pending,
    spam_rate,
)
from app.services.metrics_sampler import SamplerOptions, available_capabilities
from app.services.ports import Actor, PermissionChecker
from app.services.quota_tile import (
    REASON_NO_DETAIL,
    REASON_NO_SOURCE,
    quota_tile,
)
from app.services.quota_tile import TILE_ID as QUOTA_TILE_ID
from app.services.quota_usage import QuotaUsageSource
from app.services.read_state import REASON_REFRESH_EXHAUSTED, FieldRead, exhausted, settle
from app.services.service_condition import ACTIVE_STATE, ServiceCondition, service_condition
from app.services.service_widget import SERVICE_DISPLAY, ServiceWidget, build_service_widget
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

STATE_HEALTHY = "healthy"
STATE_PARTIAL = "partially_verified"
STATE_DEGRADED = "degraded"
_TRAFFIC_TILE = next(tile for tile in TILES if tile.id == "traffic-24h")
_ACTIVE = ACTIVE_STATE

REASON_KIND_NOT_SUPPORTED = "not_supported"
REASON_KIND_UNAVAILABLE = "unavailable"
REASON_KIND_UNREADABLE = "unreadable"
REASON_KIND_LABELS = {
    REASON_KIND_NOT_SUPPORTED: "Not supported by the current DMS Manager adapter",
    REASON_KIND_UNAVAILABLE: "Unavailable",
    REASON_KIND_UNREADABLE: "Unknown (unreadable)",
}
# The quota source exists but is not set up or still loading; every other quota reason is a failed read.
_QUOTA_UNAVAILABLE_REASONS = frozenset(
    {REASON_NO_SOURCE, REASON_NO_DETAIL, imap_quota.REASON_LOADING, imap_quota.REASON_NOT_PROVISIONED}
)


CONDITION_LABELS = {
    ServiceCondition.ACTIVE: "Active",
    ServiceCondition.FAILED: "Failed",
    ServiceCondition.DISABLED: "Disabled in the profile",
    ServiceCondition.NOT_OBSERVABLE: "Unknown",
    ServiceCondition.UNKNOWN: "Unknown",
}
_RSPAMD = "rspamd"
_SERVICE_TILE = "dms-status"
_SPAM_TILE = "spam-rate"
_DRIFT_TILE = "drift"


def _service_entry(item: ServiceState, now: datetime, *, force_stale: bool) -> dict[str, Any]:
    condition, stale = service_condition(item, now, force_stale=force_stale)
    label = CONDITION_LABELS[condition]
    if stale:
        last = ServiceCondition.ACTIVE if item.state == _ACTIVE else ServiceCondition.FAILED
        label = f"{CONDITION_LABELS[last]} (outdated)"
    return {
        "service": item.service,
        "display": SERVICE_DISPLAY.get(item.service, item.service),
        "state": item.state,
        "condition": condition.value,
        "label": label,
        "role": item.role.value,
        "checked_at": item.checked_at.isoformat() if item.checked_at else None,
        "stale": stale,
        "detail": item.detail,
    }


def overall_service_state(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Overall state from the core checks only: a fresh failure degrades, all confirmed is healthy, else partial.

    Required are the core services that are not disabled. A stale, unknown or not observable result is neither
    a confirmation nor a failure, so it keeps the state at partially verified.
    """
    required = [e for e in entries if e["role"] == ServiceRole.CORE.value and e["condition"] != "disabled"]
    # A core service the adapter did not report at all is required but unconfirmed.
    missing = sum(1 for name in CORE_SERVICES if all(e["service"] != name for e in entries))
    confirmed = [e for e in required if e["condition"] == ServiceCondition.ACTIVE.value]
    failed = [e for e in required if e["condition"] == ServiceCondition.FAILED.value]
    if failed:
        overall = STATE_DEGRADED
    elif required and not missing and len(confirmed) == len(required):
        overall = STATE_HEALTHY
    else:
        overall = STATE_PARTIAL
    return {
        "overall": overall,
        "required": len(required) + missing,
        "confirmed": len(confirmed),
        "failed": len(failed),
        "outdated": sum(1 for e in required if e["stale"]),
    }


def service_status_value(
    services: list[ServiceState], now: datetime, *, stale_since: datetime | None = None
) -> dict[str, Any]:
    """The value of the service status tile; ``stale_since`` marks every result as outdated."""
    entries = [_service_entry(item, now, force_stale=stale_since is not None) for item in services]
    monitor = next((e for e in entries if e["service"] == _RSPAMD and e["role"] == ServiceRole.MONITORED), None)
    return {
        **overall_service_state(entries),
        "readable": True,
        "services": entries,
        "monitor": monitor,
        "stale_since": stale_since.isoformat() if stale_since else None,
    }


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
    reason_kind: str = ""
    # Web only: a first read is in flight (Analyzing), and the fields of the value that are not known.
    pending: bool = False
    fields: tuple[FieldRead, ...] = ()
    # Web only: the Services widget of the dms-status tile.
    services: ServiceWidget | None = None


def settle_tile(tile: TileView, attempt: int) -> TileView:
    """The tile after ``attempt`` bounded refreshes: still pending fields are unknown with a reason, never Analyzing."""
    if not exhausted(attempt):
        return tile
    fields = tuple(settle(read, attempt) for read in tile.fields)
    reason = REASON_REFRESH_EXHAUSTED if tile.pending and tile.value is None else tile.reason
    return replace(tile, pending=False, fields=fields, reason=reason)


@dataclass(frozen=True)
class DashboardDependencies:
    database: Database
    adapter: DmsAdapter
    matrix: CapabilityMatrix
    views: DmsViewService
    permissions: PermissionChecker
    quota_usage: QuotaUsageSource | None = None
    first_drift_round_pending: Callable[[], bool] = lambda: False


def traffic_total(deltas: list[Delta], expected_intervals: int) -> tuple[int | None, float]:
    """Sum of the valid deltas and their share of ``expected_intervals`` (0..1); None without a valid one."""
    values = [delta.value for delta in deltas if delta.value is not None]
    if not values:
        return None, 0.0
    return sum(values), min(1.0, len(values) / max(1, expected_intervals))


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
        self._first_drift_round_pending = dependencies.first_drift_round_pending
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
                reason_kind=self._reason_kind(tile, states[tile.id]),
                pending=states[tile.id].pending
                or (tile.id == _SERVICE_TILE and self.service_status_pending())
                or (tile.id == _SPAM_TILE and states[tile.id].value_allowed and self.first_interval_pending())
                or (tile.id == _DRIFT_TILE and states[tile.id].value_allowed and self.first_drift_check_pending()),
                fields=states[tile.id].fields,
                services=self._service_widget(actor)
                if tile.id == _SERVICE_TILE and states[tile.id].value_allowed
                else None,
            )
            for tile in TILES
        ]

    def _service_widget(self, actor: Actor) -> ServiceWidget:
        """The widget from the same service read as System → Services."""
        try:
            states = self._views.service_status(actor).data
        except NotSupportedError, DmsUnavailableError:
            states = []
        if not isinstance(states, list):
            states = []
        return build_service_widget(states, self._views.service_runtime(actor))

    def service_status_pending(self) -> bool:
        """The first background service check is still running; the adapter decides, a missing check is not pending."""
        reader = getattr(self._adapter, "service_status_pending", None)
        return bool(reader is not None and reader())

    def first_drift_check_pending(self) -> bool:
        """No drift check is stored and the first background round has not finished."""
        return self._first_drift_round_pending() and DriftRepository(self._db).latest_check() is None

    def first_interval_pending(self) -> bool:
        """No valid interval and fewer than two sampler rounds recorded: the first interval is still being measured."""
        now = self._clock()
        since = now - timedelta(hours=HOURS_24)
        deltas = self._deltas("spam.scanned", since, now)
        return first_interval_pending(deltas)

    def _unsupported(self, tile: TileDefinition) -> bool:
        """The real adapter has no implementation for every capability of the tile; a missing source is not this."""
        if self._adapter.simulated or not tile.capabilities:
            return False
        reader = getattr(self._adapter, "unsupported_capabilities", None)
        unsupported = frozenset() if reader is None else reader()
        capabilities = set(tile.capabilities)
        not_feasible = all(self._evidence.get(c, Evidence.UNVERIFIED) is Evidence.NOT_FEASIBLE for c in capabilities)
        return capabilities <= unsupported or not_feasible

    def _unsupported_reason(self, tile: TileDefinition) -> str:
        """The reason the adapter states for an unsupported capability of the tile; else the generic label."""
        reader = getattr(self._adapter, "unsupported_reasons", None)
        reasons = {} if reader is None else reader()
        stated = next((reasons[c] for c in tile.capabilities if c in reasons), None)
        return REASON_KIND_LABELS[REASON_KIND_NOT_SUPPORTED] if stated is None else stated

    def _reason_kind(self, tile: TileDefinition, status: TileStatus) -> str:
        """Why a tile has no value: not implemented by the adapter, not available (yet), or a failed read."""
        if status.state in {TileState.AVAILABLE, TileState.SIMULATED}:
            return ""
        if tile.id == QUOTA_TILE_ID:
            unavailable = status.reason in _QUOTA_UNAVAILABLE_REASONS
            return REASON_KIND_UNAVAILABLE if unavailable else REASON_KIND_UNREADABLE
        return REASON_KIND_NOT_SUPPORTED if self._unsupported(tile) else REASON_KIND_UNAVAILABLE

    def _status(self, tile: TileDefinition, available: frozenset[Capability]) -> TileStatus:
        if not tile.capabilities:
            return tile_status(tile, self._evidence)
        if self._unsupported(tile):
            return TileStatus(tile.id, TileState.UNAVAILABLE, self._unsupported_reason(tile))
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
            mailbox_view = self._views.mailboxes(actor)
            domain_view = self._views.domains(actor)
        except NotSupportedError:
            return None
        mailboxes, domains = mailbox_view.data, domain_view.data
        stale = mailbox_view.stale_since or domain_view.stale_since
        return {
            "mailboxes": len(mailboxes),
            "domains": len(domains),
            "stale_since": stale.isoformat() if stale else None,
        }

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
            view = self._views.service_status(actor)
        except NotSupportedError:
            return None
        except DmsUnavailableError:
            return {"overall": STATE_PARTIAL, "readable": False, "services": [], "monitor": None, "stale_since": None}
        return service_status_value(view.data, self._clock(), stale_since=view.stale_since)

    def _deltas(self, metric: str, since: datetime, now: datetime) -> list[Delta]:
        if self._store is None:
            return deltas_from_rows(MetricSampleRepository(self._db).range(metric, since, now))
        return [
            Delta(point.ts, point.value, point.gap_reason, point.raw_counter)
            for point in self._store.query(metric, TIER_RAW, since, now)
        ]

    def _expected_intervals(self) -> int:
        return HOURS_24 * expected_per_hour(self._sampler_options.interval)

    def traffic_totals(self) -> tuple[int | None, int | None, float]:
        """Inbound and outbound mail of the last 24 hours plus the share of expected intervals that were valid.

        A direction without a single valid interval is None; gaps never count as zero, so a sum with
        coverage below 1 is a lower bound.
        """
        if self._status(_TRAFFIC_TILE, available_capabilities(self._adapter.detect_capabilities())).state not in {
            TileState.AVAILABLE,
            TileState.SIMULATED,
        }:
            return None, None, 0.0
        now = self._clock()
        since = now - timedelta(hours=HOURS_24)
        expected = self._expected_intervals()
        totals: list[int | None] = []
        coverage = 1.0
        for metric in ("mail.inbound", "mail.outbound"):
            total, share = traffic_total(self._deltas(metric, since, now), expected)
            totals.append(total)
            coverage = min(coverage, share)
        return totals[0], totals[1], coverage

    def spam_value(self) -> dict[str, Any]:
        now = self._clock()
        since = now - timedelta(hours=HOURS_24)
        spam = self._deltas("spam.rejected_or_junk", since, now)
        scanned = self._deltas("spam.scanned", since, now)
        expected = self._expected_intervals()
        result = spam_rate(spam, scanned, expected_intervals=expected)
        return {
            "rate": result.rate,
            "reason": result.reason,
            "coverage": {"valid": result.valid_intervals, "expected": result.expected_intervals},
        }
