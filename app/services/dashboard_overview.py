#!/usr/bin/env python3
#
# app/services/dashboard_overview.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operator view of the default dashboard: one mail system status, four core cards and guidance for data gaps.
Three levels stay apart: the operating state (header), the data quality of a card, and the feature state of a
data source (guidance only). An unobserved fact is never shown as healthy, zero or verified.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.services.dashboard import STATE_DEGRADED, STATE_HEALTHY, STATE_UNKNOWN, TileView
from app.services.quota_tile import LEVEL_CRITICAL, LEVEL_UNKNOWN, LEVEL_WARNING, REASON_NO_SOURCE
from app.services.readiness import Level, Readiness, Stage
from app.services.tiles import TileState

_ACTIVATION_VERIFIED = "verified"
_ACTIVATION_FAILED = "failed"
_PRODUCTION_CODES = frozenset({"tls", "dns", "postmaster"})
_SIMULATED_FAILURES = frozenset({"dms", "version"})


class OperatingState(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAILED = "failed"
    SETUP_REQUIRED = "setup_required"
    VERIFICATION_PENDING = "verification_pending"


class DataQuality(StrEnum):
    VERIFIED = "verified"
    PARTIAL = "partial"
    STALE = "stale"
    UNKNOWN = "unknown"


STATE_LABELS = {
    OperatingState.HEALTHY: "Healthy",
    OperatingState.DEGRADED: "Degraded",
    OperatingState.FAILED: "Failed",
    OperatingState.SETUP_REQUIRED: "Setup required",
    OperatingState.VERIFICATION_PENDING: "Verification pending",
}

_STATE_SUMMARIES = {
    OperatingState.HEALTHY: "The mail server runs and every observed service is active.",
    OperatingState.DEGRADED: "The mail server answers, but a service is not active or a check failed.",
    OperatingState.FAILED: "The mail server could not be read or its activation failed.",
    OperatingState.SETUP_REQUIRED: "The mail server is not set up yet.",
    OperatingState.VERIFICATION_PENDING: "Nothing failed, but some operating data is not verified yet.",
}

QUALITY_LABELS = {
    DataQuality.PARTIAL: "Partial data",
    DataQuality.STALE: "Outdated",
    DataQuality.UNKNOWN: "Not verified",
}


@dataclass(frozen=True)
class Link:
    text: str
    href: str


@dataclass(frozen=True)
class Line:
    """One labelled figure of a card; ``value`` None means the figure is not known and is never shown as 0."""

    label: str
    value: str | None
    link: Link | None = None
    tone: str = ""
    as_time: bool = False


@dataclass(frozen=True)
class Card:
    id: str
    title: str
    quality: DataQuality
    lines: tuple[Line, ...]
    link: Link | None = None
    details: tuple[str, ...] = ()

    @property
    def quality_label(self) -> str | None:
        return QUALITY_LABELS.get(self.quality)


@dataclass(frozen=True)
class Gap:
    code: str
    text: str
    link: Link


@dataclass(frozen=True)
class Overview:
    state: OperatingState
    label: str
    summary: str
    production: str
    action: Link | None
    checked_at: str
    simulated: bool
    cards: tuple[Card, ...]
    gaps: tuple[Gap, ...] = ()


@dataclass(frozen=True)
class CheckTimes:
    """``page_updated`` is the render time; only ``last_successful`` is a proven complete DMS check."""

    page_updated: str
    last_successful: str | None = None


@dataclass(frozen=True)
class TrafficSummary:
    inbound: int | None
    outbound: int | None


def _value(tiles: Mapping[str, TileView], tile_id: str) -> dict[str, Any] | None:
    tile = tiles.get(tile_id)
    return None if tile is None else tile.value


def _allowed(tiles: Mapping[str, TileView], tile_id: str) -> bool:
    tile = tiles.get(tile_id)
    return tile is not None and tile.state in {TileState.AVAILABLE, TileState.SIMULATED}


def _services(tiles: Mapping[str, TileView]) -> tuple[str | None, int, int]:
    """Overall service state, active count and total; overall is None when nobody could read the services."""
    value = _value(tiles, "dms-status")
    if value is None:
        return None, 0, 0
    services = value.get("services", [])
    return value.get("overall"), sum(1 for item in services if item["state"] == "active"), len(services)


def _failed(readiness: Readiness | None, *, simulated: bool) -> bool:
    """An observed failure; the simulated adapter reports DMS as unreachable by design, so it never counts."""
    if simulated or readiness is None:
        return False
    dms_failed = any(reason.code == "dms" and reason.status == "failed" for reason in readiness.reasons)
    return readiness.activation == _ACTIVATION_FAILED or dms_failed


def _failed_checks(readiness: Readiness | None, *, simulated: bool) -> list[Any]:
    """Failed readiness checks; the simulated adapter fails the DMS and version checks by design."""
    if readiness is None:
        return []
    return [r for r in readiness.reasons if r.status == "failed" and not (simulated and r.code in _SIMULATED_FAILURES)]


def _verified(readiness: Readiness | None, *, simulated: bool) -> bool:
    if simulated:
        return True
    return (
        readiness is not None and readiness.stage is Stage.OPERATIONAL and readiness.activation == _ACTIVATION_VERIFIED
    )


def operating_state(tiles: Mapping[str, TileView], readiness: Readiness | None, *, simulated: bool) -> OperatingState:
    overall, _, _ = _services(tiles)
    if readiness is not None and readiness.level is Level.SETUP_REQUIRED:
        state = OperatingState.SETUP_REQUIRED
    elif _failed(readiness, simulated=simulated):
        state = OperatingState.FAILED
    elif overall == STATE_DEGRADED or _failed_checks(readiness, simulated=simulated):
        state = OperatingState.DEGRADED
    elif overall != STATE_HEALTHY or not _verified(readiness, simulated=simulated):
        state = OperatingState.VERIFICATION_PENDING
    else:
        state = OperatingState.HEALTHY
    return state


def _production(readiness: Readiness | None) -> str:
    if readiness is None:
        return "Production readiness is unknown."
    if readiness.level is Level.READY:
        return "Production ready."
    open_checks = sum(1 for reason in readiness.reasons if reason.code in _PRODUCTION_CODES)
    if not open_checks:
        return "Not yet production ready."
    noun = "check" if open_checks == 1 else "checks"
    return f"Not yet production ready: {open_checks} {noun} open."


def _count(value: dict[str, Any] | None, key: str) -> int:
    return int(value.get(key) or 0) if value else 0


_SETUP = Link("Open setup", "/ui/setup")
_ACTIVATION = Link("Open activation", "/ui/setup")
_VERIFY = Link("Verify now", "/ui/setup")
_SERVICES = Link("Open service status", "/ui/system/services")


def _action(state: OperatingState, readiness: Readiness | None, tiles: Mapping[str, TileView]) -> Link | None:
    """The single most important next step, highest urgency first."""
    activation_open = readiness is not None and readiness.activation not in (None, _ACTIVATION_VERIFIED)
    if state is OperatingState.SETUP_REQUIRED:
        return _SETUP
    if state is not OperatingState.HEALTHY:
        if state is OperatingState.DEGRADED or not activation_open:
            return _SERVICES
        return _ACTIVATION if state is OperatingState.FAILED else _VERIFY
    if _count(_value(tiles, "pending-changes"), "count"):
        return Link("Review changes", "/ui/changes")
    if _count(_value(tiles, "drift"), "drift_count"):
        return Link("Open configuration drift", "/ui/drift")
    return None


def _system_card(
    state: OperatingState,
    tiles: Mapping[str, TileView],
    readiness: Readiness | None,
    *,
    simulated: bool,
    last_successful_check: str | None,
) -> Card:
    overall, active, total = _services(tiles)
    observed = overall not in (None, STATE_UNKNOWN)
    services = f"{active} of {total} active" if observed else None
    verification = "Not applicable" if simulated else "Complete" if _verified(readiness, simulated=False) else "Pending"
    if simulated:
        last_ok = Line("Last successful check", "Not applicable")
    elif last_successful_check is None:
        last_ok = Line("Last successful check", "Never verified")
    else:
        last_ok = Line("Last successful check", last_successful_check, as_time=True)
    value = _value(tiles, "dms-status") or {}
    details = tuple(f"{item['service']}: {item['state']}" for item in value.get("services", []))
    return Card(
        "system",
        "System status",
        DataQuality.VERIFIED if observed else DataQuality.UNKNOWN,
        (
            Line("Mail server", STATE_LABELS[state], tone=state.value),
            Line("Services", services),
            last_ok,
            Line("Verification", verification),
        ),
        _SERVICES,
        details,
    )


def _flow_card(tiles: Mapping[str, TileView], traffic: TrafficSummary | None) -> Card:
    queue = _value(tiles, "queue") if _allowed(tiles, "queue") else None
    total = None if queue is None else queue.get("total")
    stale = queue is not None and queue.get("state") == "stale"
    lines = [
        Line("Queued", None if total is None else str(total)),
        Line(
            "Deferred",
            None if total is None else str(queue["deferred"]),
            tone="warning" if total and queue["deferred"] else "",
        ),
    ]
    measured = traffic is not None and traffic.inbound is not None and traffic.outbound is not None
    if measured:
        lines.append(Line("Last 24 h", f"{traffic.inbound} in, {traffic.outbound} out"))
    if total is None:
        quality = DataQuality.UNKNOWN
    elif stale:
        quality = DataQuality.STALE
    elif not measured:
        quality = DataQuality.PARTIAL
    else:
        quality = DataQuality.VERIFIED
    return Card("mail-flow", "Mail flow", quality, tuple(lines), Link("Open mail queue", "/ui/queue"))


def _quota_counts(tiles: Mapping[str, TileView]) -> tuple[str, int | None]:
    """Quota monitoring status text and the number of mailboxes at or over the warning level (None if unknown)."""
    tile = tiles.get("quota-usage")
    if tile is None or tile.value is None:
        reason = "" if tile is None else tile.reason
        return ("Not configured" if reason == REASON_NO_SOURCE else "Unreadable"), None
    rows = tile.value.get("rows", [])
    if rows and all(row["level"] == LEVEL_UNKNOWN for row in rows):
        return "Unreadable", None
    near = sum(1 for row in rows if row["level"] in (LEVEL_WARNING, LEVEL_CRITICAL))
    if not near and any(row["level"] == LEVEL_UNKNOWN for row in rows):
        return "Partly unreadable", None
    return ("No mailbox near its limit" if not near else f"{near} near or over limit"), near


def _issues_card(tiles: Mapping[str, TileView], readiness: Readiness | None, *, simulated: bool) -> Card:
    pending = _value(tiles, "pending-changes")
    drift = _value(tiles, "drift")
    lines = [
        Line(
            "Pending changes",
            None if pending is None else str(pending["count"]),
            Link("Review", "/ui/changes") if pending and pending["count"] else None,
            "warning" if pending and pending["count"] else "",
        )
    ]
    if drift is None or not drift.get("checked"):
        lines.append(Line("Configuration drift", "Not checked yet", Link("Check", "/ui/drift")))
    else:
        count = drift["drift_count"]
        link = Link("Open", "/ui/drift") if count else None
        lines.append(Line("Configuration drift", str(count), link, "warning" if count else ""))
    queue = _value(tiles, "queue") if _allowed(tiles, "queue") else None
    if queue and queue.get("deferred"):
        lines.append(Line("Deferred mail", str(queue["deferred"]), Link("Open", "/ui/queue"), "warning"))
    _, near = _quota_counts(tiles)
    if near:
        lines.append(Line("Mailboxes near quota", str(near), Link("Open", "/ui/mailboxes#quota"), "warning"))
    failed = _failed_checks(readiness, simulated=simulated)
    if failed:
        lines.append(Line("Failed checks", str(len(failed)), tone="danger"))
    partial = pending is None or drift is None or not drift.get("checked") or not drift.get("complete", True)
    return Card("open-issues", "Open issues", DataQuality.PARTIAL if partial else DataQuality.VERIFIED, tuple(lines))


def _mailbox_card(tiles: Mapping[str, TileView]) -> Card:
    value = _value(tiles, "mailboxes") if _allowed(tiles, "mailboxes") else None
    quota_text, near = _quota_counts(tiles)
    quality = DataQuality.UNKNOWN if value is None else DataQuality.PARTIAL if near is None else DataQuality.VERIFIED
    return Card(
        "mailboxes",
        "Mailboxes",
        quality,
        (
            Line("Mailboxes", None if value is None else str(value["mailboxes"])),
            Line("Domains", None if value is None else str(value["domains"])),
            Line("Quota monitoring", quota_text, Link("Open quota details", "/ui/mailboxes#quota")),
        ),
        Link("Open mailboxes", "/ui/mailboxes"),
    )


def _gaps(tiles: Mapping[str, TileView], traffic: TrafficSummary | None) -> tuple[Gap, ...]:
    gaps: list[Gap] = []
    if _services(tiles)[0] is None:
        gaps.append(Gap("services", "Service status not verified yet", _SERVICES))
    queue = _value(tiles, "queue") if _allowed(tiles, "queue") else None
    if queue is None or queue.get("total") is None:
        gaps.append(Gap("queue", "Mail queue could not be read", Link("Open mail queue", "/ui/queue")))
    if traffic is None or traffic.inbound is None:
        gaps.append(Gap("traffic", "Traffic data not yet verified", Link("Open system status", "/ui/system")))
    quota_text, _ = _quota_counts(tiles)
    if quota_text == "Not configured":
        gaps.append(Gap("quota", "Quota access not configured", Link("Open quota details", "/ui/mailboxes#quota")))
    elif quota_text in ("Unreadable", "Partly unreadable"):
        gaps.append(Gap("quota", "Quota data could not be read", Link("Open quota details", "/ui/mailboxes#quota")))
    spam = _value(tiles, "spam-rate") if _allowed(tiles, "spam-rate") else None
    if spam is None or spam.get("rate") is None:
        gaps.append(Gap("spam", "Spam statistics not available yet", Link("Open anti-spam", "/ui/antispam")))
    return tuple(gaps)


def build_overview(
    tiles: Mapping[str, TileView],
    readiness: Readiness | None,
    *,
    simulated: bool,
    times: CheckTimes,
    traffic: TrafficSummary | None = None,
) -> Overview:
    state = operating_state(tiles, readiness, simulated=simulated)
    return Overview(
        state=state,
        label=STATE_LABELS[state],
        summary=_STATE_SUMMARIES[state],
        production=_production(readiness),
        action=_action(state, readiness, tiles),
        checked_at=times.page_updated,
        simulated=simulated,
        cards=(
            _system_card(state, tiles, readiness, simulated=simulated, last_successful_check=times.last_successful),
            _flow_card(tiles, traffic),
            _issues_card(tiles, readiness, simulated=simulated),
            _mailbox_card(tiles),
        ),
        gaps=_gaps(tiles, traffic),
    )
