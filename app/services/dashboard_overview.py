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
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from app.runtime.startup_phase import STARTUP
from app.services.dashboard import (
    REASON_KIND_LABELS,
    REASON_KIND_UNAVAILABLE,
    REASON_KIND_UNREADABLE,
    STATE_DEGRADED,
    STATE_HEALTHY,
    TileView,
)
from app.services.quota_tile import LEVEL_CRITICAL, LEVEL_UNKNOWN, LEVEL_WARNING
from app.services.read_state import BADGE_KEY_PENDING
from app.services.readiness import PRODUCTION_CODES, Level, Readiness, Stage, production_reasons
from app.services.tiles import TileState

_ACTIVATION_VERIFIED = "verified"
_ACTIVATION_FAILED = "failed"
_SIMULATED_FAILURES = frozenset({"dms", "version"})


class OperatingState(StrEnum):
    HEALTHY = "healthy"
    PARTIALLY_VERIFIED = "partially_verified"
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
    OperatingState.PARTIALLY_VERIFIED: "Partially verified",
    OperatingState.DEGRADED: "Degraded",
    OperatingState.FAILED: "Failed",
    OperatingState.SETUP_REQUIRED: "Setup required",
    OperatingState.VERIFICATION_PENDING: "Verification pending",
}

_STATE_SUMMARIES = {
    OperatingState.HEALTHY: "Every required mail service answered a current protocol check.",
    OperatingState.PARTIALLY_VERIFIED: (
        "Nothing is proven down, but not every required mail service is confirmed by a current check."
    ),
    OperatingState.DEGRADED: "A required mail service is down or a check failed.",
    OperatingState.FAILED: "The mail server could not be read or its activation failed.",
    OperatingState.SETUP_REQUIRED: "The mail server is not set up yet.",
    OperatingState.VERIFICATION_PENDING: "The onboarding verification has not completed yet.",
}
_RSPAMD_DOWN = " Rspamd is down."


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
    headline: str | None = None
    summary: str = ""
    facts: tuple[str, ...] = ()
    status: str = ""
    status_text: str = ""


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
    production_ready: bool = False


@dataclass(frozen=True)
class CheckTimes:
    """``page_updated`` is the render time; only ``last_successful`` is a proven complete DMS check."""

    page_updated: str
    last_successful: str | None = None


MIN_TRAFFIC_COVERAGE = 0.9


@dataclass(frozen=True)
class TrafficSummary:
    inbound: int | None
    outbound: int | None
    coverage: float = 1.0


def _value(tiles: Mapping[str, TileView], tile_id: str) -> dict[str, Any] | None:
    tile = tiles.get(tile_id)
    return None if tile is None else tile.value


def _allowed(tiles: Mapping[str, TileView], tile_id: str) -> bool:
    tile = tiles.get(tile_id)
    return tile is not None and tile.state in {TileState.AVAILABLE, TileState.SIMULATED}


def _allowed_value(tiles: Mapping[str, TileView], tile_id: str) -> dict[str, Any] | None:
    return _value(tiles, tile_id) if _allowed(tiles, tile_id) else None


def _services(tiles: Mapping[str, TileView]) -> dict[str, Any] | None:
    """The service status value; None when nobody could read the services."""
    value = _value(tiles, "dms-status")
    return value if value is not None and value.get("readable", True) else None


def _rspamd_failed(tiles: Mapping[str, TileView]) -> bool:
    monitor = (_services(tiles) or {}).get("monitor")
    return monitor is not None and monitor["condition"] == "failed"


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


def _issue_checks(readiness: Readiness | None, *, simulated: bool) -> list[Any]:
    """Failed checks that count as open issues: operational failures, not the open production readiness items.

    TLS trust, DNS records and the postmaster login are open until the operator finishes them (a fresh install
    always starts with them open); the system card reports them as production readiness.
    """
    return [r for r in _failed_checks(readiness, simulated=simulated) if r.code not in PRODUCTION_CODES]


def _verified(readiness: Readiness | None, *, simulated: bool) -> bool:
    if simulated:
        return readiness is None or readiness.activation in (None, _ACTIVATION_VERIFIED)
    return (
        readiness is not None and readiness.stage is Stage.OPERATIONAL and readiness.activation == _ACTIVATION_VERIFIED
    )


def operating_state(tiles: Mapping[str, TileView], readiness: Readiness | None, *, simulated: bool) -> OperatingState:
    """Header state. "Verification pending" only describes the onboarding activation, never missing service checks."""
    services = _services(tiles)
    overall = None if services is None else services["overall"]
    if readiness is not None and readiness.level is Level.SETUP_REQUIRED:
        return OperatingState.SETUP_REQUIRED
    if _failed(readiness, simulated=simulated):
        return OperatingState.FAILED
    # Probe failures are expected while the activation is open or DMS is still starting (Requirement 56.11-56.13).
    activation_open = readiness is not None and readiness.activation not in (None, _ACTIVATION_VERIFIED)
    # Same exclusion list as "Open issues" (Requirement 22.11-22.12).
    degraded = overall == STATE_DEGRADED or _issue_checks(readiness, simulated=simulated)
    if degraded and not activation_open and not STARTUP.active():
        return OperatingState.DEGRADED
    if not _verified(readiness, simulated=simulated):
        return OperatingState.VERIFICATION_PENDING
    return OperatingState.HEALTHY if overall == STATE_HEALTHY else OperatingState.PARTIALLY_VERIFIED


def _production(readiness: Readiness | None) -> str:
    if readiness is None:
        return "Production readiness is unknown."
    if readiness.level is Level.READY:
        return "Production ready."
    open_checks = production_reasons(readiness)
    if not open_checks:
        return "Not yet production ready."
    noun = "check" if len(open_checks) == 1 else "checks"
    names = ", ".join(reason.label for reason in open_checks)
    return f"Not yet production ready: {len(open_checks)} {noun} open ({names})."


def _count(value: dict[str, Any] | None, key: str) -> int:
    return int(value.get(key) or 0) if value else 0


_SETUP = Link("Start setup", "/ui/setup")
_ACTIVATION = Link("Open activation", "/ui/setup")
_VERIFY = Link("Verify now", "/ui/setup")
_SERVICES = Link("Open service status", "/ui/system?tab=services")


def _noun(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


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
        return Link("Review differences", "/ui/changes#changes-deviations")
    return None


def _core_checks(value: dict[str, Any] | None) -> str | None:
    if value is None:
        return None
    text = f"{value['confirmed']} of {value['required']} confirmed"
    if value["failed"]:
        text += f" ({value['failed']} failed)"
    if value["outdated"]:
        text += " (outdated)"
    return text


def _system_card(
    state: OperatingState,
    tiles: Mapping[str, TileView],
    readiness: Readiness | None,
    *,
    simulated: bool,
    last_successful_check: str | None,
) -> Card:
    value = _services(tiles)
    verification = "Not applicable" if simulated else "Complete" if _verified(readiness, simulated=False) else "Pending"
    if simulated:
        last_ok = Line("Last successful check", "Not applicable")
    elif last_successful_check is None:
        last_ok = Line("Last successful check", "Unknown (never verified)")
    else:
        last_ok = Line("Last successful check", last_successful_check, as_time=True)
    lines = [Line("Mail server", STATE_LABELS[state], tone=state.value), Line("Core checks", _core_checks(value))]
    monitor = None if value is None else value.get("monitor")
    if monitor is not None and monitor["condition"] != "disabled":
        lines.append(Line("Rspamd", monitor["label"], tone="danger" if monitor["condition"] == "failed" else ""))
    lines += [last_ok, Line("Onboarding verification", verification)]
    details = tuple(f"{item['display']}: {item['label']}" for item in (value or {}).get("services", []))
    if value is None:
        quality = DataQuality.UNKNOWN
    elif value["outdated"] or value.get("stale_since"):
        quality = DataQuality.STALE
    elif value["overall"] == STATE_HEALTHY:
        quality = DataQuality.VERIFIED
    else:
        quality = DataQuality.PARTIAL
    services_tile = tiles.get("dms-status")
    if services_tile is not None and services_tile.pending:
        # The first service check is in flight: no confirmed count is shown, and the badge says so.
        lines[1] = Line("Core checks", SERVICES_PENDING_TEXT)
        return Card(
            "system",
            "System status",
            quality,
            tuple(lines),
            _SERVICES,
            details,
            summary="Core checks are being read" + (" · Simulated data" if simulated else ""),
            status=BADGE_KEY_PENDING,
            status_text=SERVICES_PENDING_NOTE,
        )
    core = lines[1].value if lines[1].value is not None else "Unknown"
    summary = f"Core checks: {core}" + (" · Simulated data" if simulated else "")
    return Card("system", "System status", quality, tuple(lines), _SERVICES, details, summary=summary)


def _flow_card(tiles: Mapping[str, TileView], traffic: TrafficSummary | None) -> Card:
    queue_tile = tiles.get("queue")
    queue = _allowed_value(tiles, "queue")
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
    complete = measured and traffic.coverage >= MIN_TRAFFIC_COVERAGE
    if measured:
        suffix = "" if complete else f" (partial, {round(traffic.coverage * 100)}% of intervals)"
        lines.append(Line("Last 24 h", f"{traffic.inbound} in, {traffic.outbound} out{suffix}"))
    if total is None:
        quality = DataQuality.UNKNOWN
    elif stale:
        quality = DataQuality.STALE
    elif not complete:
        quality = DataQuality.PARTIAL
    else:
        quality = DataQuality.VERIFIED
    deferred = 0 if total is None else int(queue["deferred"])
    if total is None:
        summary = "The mail queue could not be read."
    else:
        summary = (
            ("Message" if total == 1 else "Messages") + " in the queue" + (f", {deferred} deferred" if deferred else "")
        )
        summary += " (outdated)" if stale else ""
    status, status_text = _statistics_note(tiles, traffic)
    if not status and measured:
        status_text = f"Last 24 h: {lines[-1].value}"
    if queue_tile is not None and queue_tile.simulated:
        summary += " · Simulated data"
    return Card(
        "mail-flow",
        "Mail flow",
        quality,
        tuple(lines),
        Link("Open mail queue", "/ui/queue"),
        summary=summary,
        status=status,
        status_text=status_text,
    )


def _statistics_note(tiles: Mapping[str, TileView], traffic: TrafficSummary | None) -> tuple[str, str]:
    """Badge key and plain sentence for the traffic and spam statistics; empty key when traffic is measured."""
    spam = _allowed_value(tiles, "spam-rate")
    spam_tile = tiles.get("spam-rate")
    if spam_tile is not None and spam_tile.pending and (traffic is None or traffic.inbound is None):
        return BADGE_KEY_PENDING, "Statistics are being read; the first measurement interval is not complete."
    missing = []
    if traffic is None or traffic.inbound is None or traffic.outbound is None:
        missing.append(("Traffic", _kind_label(tiles.get("traffic-24h"), allow_unreadable=False)))
    if spam is None or spam.get("rate") is None:
        missing.append(("Spam", _kind_label(tiles.get("spam-rate"), allow_unreadable=False)))
    if not missing:
        return "", ""
    subject = " and ".join(name.lower() if index else name for index, (name, _) in enumerate(missing))
    unavailable = any(label == REASON_KIND_LABELS[REASON_KIND_UNAVAILABLE] for _, label in missing)
    return (
        "unavailable" if unavailable else "unsupported",
        f"{subject} statistics are not available from this mail server.",
    )


def _kind_label(tile: TileView | None, *, allow_unreadable: bool) -> str:
    """The label of why a tile has no value; a read failure is only named where the dashboard can observe one."""
    kind = REASON_KIND_UNAVAILABLE if tile is None else tile.reason_kind or REASON_KIND_UNAVAILABLE
    if kind == REASON_KIND_UNREADABLE and not allow_unreadable:
        kind = REASON_KIND_UNAVAILABLE
    return REASON_KIND_LABELS[kind]


QUOTA_PENDING_TEXT = "Analyzing"
QUOTA_OUTDATED_TEXT = "Unknown (outdated)"
SERVICES_PENDING_TEXT = "Analyzing"
SERVICES_PENDING_NOTE = "Service status is being read."


def _quota_counts(tiles: Mapping[str, TileView]) -> tuple[str, int | None, bool]:
    """Status text, mailboxes at or over the warning level (None if unknown), and whether every row was read."""
    tile = tiles.get("quota-usage")
    if tile is None or tile.value is None or tile.pending:
        pending = tile is not None and tile.pending
        return (QUOTA_PENDING_TEXT if pending else _kind_label(tile, allow_unreadable=True)), None, False
    rows = tile.value.get("rows", [])
    if rows and all(row["level"] == LEVEL_UNKNOWN for row in rows):
        return REASON_KIND_LABELS[REASON_KIND_UNREADABLE], None, False
    near = sum(1 for row in rows if row["level"] in (LEVEL_WARNING, LEVEL_CRITICAL))
    if tile.value.get("stale_since"):
        return QUOTA_OUTDATED_TEXT, near, False
    complete = not any(row["level"] == LEVEL_UNKNOWN for row in rows)
    if not complete and not near:
        return "Partly unreadable", None, False
    if not complete:
        return f"{near} near or over limit, partly unreadable", near, False
    return ("No mailbox near its limit" if not near else f"{near} near or over limit"), near, True


def _issue_facts(
    tiles: Mapping[str, TileView], readiness: Readiness | None, failed: int, near: int
) -> tuple[list[str], int]:
    """Plain fact lines and the issue total: one per pending change, difference, failed check and near-limit mailbox."""
    pending, drift = _value(tiles, "pending-changes"), _value(tiles, "drift")
    queue = _allowed_value(tiles, "queue")
    deferred = int(queue["deferred"]) if queue and queue.get("deferred") else 0
    rspamd = _rspamd_failed(tiles)
    pending_count = 0 if pending is None else int(pending["count"])
    checked = drift is not None and drift.get("checked")
    drift_count = int(drift["drift_count"]) if checked else 0
    facts = [
        "Pending changes not read" if pending is None else _noun(pending_count, "pending change", "pending changes"),
        _noun(failed, "failed check", "failed checks") if readiness is not None else "Failed checks not read",
    ]
    if not checked:
        facts.append("Differences not checked yet")
    elif drift_count:
        facts.append(_noun(drift_count, "difference", "differences"))
    if deferred:
        facts.append(_noun(deferred, "deferred message", "deferred messages"))
    if near:
        facts.append(_noun(near, "mailbox near its storage limit", "mailboxes near their storage limit"))
    if rspamd:
        facts.append("Rspamd is down")
    total = pending_count + drift_count + failed + near + (1 if deferred else 0) + (1 if rspamd else 0)
    return facts, total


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
        lines.append(
            Line(
                "Differences", "Unknown (not checked yet)", Link("Review differences", "/ui/changes#changes-deviations")
            )
        )
    else:
        count = drift["drift_count"]
        link = Link("Review differences", "/ui/changes#changes-deviations") if count else None
        lines.append(Line("Differences", str(count), link, "warning" if count else ""))
    queue = _allowed_value(tiles, "queue")
    if queue and queue.get("deferred"):
        lines.append(Line("Deferred mail", str(queue["deferred"]), Link("Open", "/ui/queue"), "warning"))
    _, near, _ = _quota_counts(tiles)
    if near:
        lines.append(Line("Mailboxes near quota", str(near), Link("Open", "/ui/mailboxes#quota"), "warning"))
    rspamd = _rspamd_failed(tiles)
    if rspamd:
        lines.append(Line("Rspamd down", "Yes", Link("Open", _SERVICES.href), "danger"))
    failed = _issue_checks(readiness, simulated=simulated)
    if failed:
        lines.append(Line("Failed checks", str(len(failed)), tone="danger"))
    partial = (
        pending is None
        or readiness is None
        or drift is None
        or not drift.get("checked")
        or not drift.get("complete", True)
    )
    quality = DataQuality.PARTIAL if partial else DataQuality.VERIFIED
    facts, total = _issue_facts(tiles, readiness, len(failed), near or 0)
    open_production = production_reasons(readiness)
    if open_production:
        facts.append(
            f"{_noun(len(open_production), 'production readiness item', 'production readiness items')} open, "
            "not counted here"
        )
    if total:
        summary = "Issue needs attention" if total == 1 else "Issues need attention"
    else:
        summary = "No issues found so far" if partial else "No open issues"
    status = "failed" if failed or rspamd else "action_required" if total else "unknown" if partial else ""
    return Card(
        "open-issues",
        "Open issues",
        quality,
        tuple(lines),
        headline=None if pending is None or (partial and total == 0) else str(total),
        summary=summary,
        facts=tuple(facts),
        status=status,
        link=_issues_link(
            failed,
            rspamd=rspamd,
            changes=_count(pending, "count") + _count(drift, "drift_count"),
            deferred=_count(queue, "deferred"),
            near=near or 0,
        ),
    )


def _issues_link(failed: list[Any], *, rspamd: bool, changes: int, deferred: int, near: int) -> Link | None:
    """The page that lists the most urgent counted issue; None keeps the changes page for changes and differences."""
    if any(reason.code == "activation" for reason in failed):
        return _ACTIVATION
    if failed or rspamd:
        return _SERVICES
    if changes:
        return None
    if deferred:
        return Link("Open mail queue", "/ui/queue")
    return Link("Open quota details", "/ui/mailboxes#quota") if near else None


def _mailbox_card(tiles: Mapping[str, TileView]) -> Card:
    value = _allowed_value(tiles, "mailboxes")
    tile = tiles.get("mailboxes")
    quota_text, near, complete = _quota_counts(tiles)
    quality = DataQuality.UNKNOWN if value is None else DataQuality.VERIFIED if complete else DataQuality.PARTIAL
    if value is not None and (value.get("stale_since") or quota_text == QUOTA_OUTDATED_TEXT):
        quality = DataQuality.STALE
    status, status_text = _quota_note(quota_text, near, complete)
    if value is None:
        summary = "The mailbox list could not be read."
    else:
        summary = (
            f"{_noun(value['mailboxes'], 'mailbox', 'mailboxes')} in {_noun(value['domains'], 'domain', 'domains')}"
        )
        if tile is not None and tile.simulated:
            summary += " · Simulated data"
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
        summary=summary,
        status=status,
        status_text=status_text,
    )


def _quota_note(quota_text: str, near: int | None, complete: bool) -> tuple[str, str]:
    """Badge key and plain sentence for the storage limits of the mailboxes."""
    if complete and not near:
        return "verified", "No mailbox is near its storage limit."
    if near:
        suffix = "" if complete else "; usage only partly read"
        return "warning", _noun(near, "mailbox is", "mailboxes are") + f" near or over the storage limit{suffix}."
    notes = {
        QUOTA_PENDING_TEXT: (BADGE_KEY_PENDING, "Storage usage is being read."),
        QUOTA_OUTDATED_TEXT: ("unknown", "Storage usage is outdated; the last read failed."),
        REASON_KIND_LABELS[REASON_KIND_UNAVAILABLE]: ("unavailable", "Storage usage is unavailable right now."),
        REASON_KIND_LABELS[REASON_KIND_UNREADABLE]: ("unknown", "Storage usage is not read."),
    }
    if quota_text in notes:
        return notes[quota_text]
    return "unknown", "Storage usage is only partly read."


def _gaps(tiles: Mapping[str, TileView], traffic: TrafficSummary | None, *, state: OperatingState) -> tuple[Gap, ...]:
    gaps: list[Gap] = []
    if _services(tiles) is None:
        gaps.append(Gap("services", "Service status: Unknown", _SERVICES))
    elif state is OperatingState.PARTIALLY_VERIFIED:
        gaps.append(Gap("services", "Core checks: not all confirmed by a current check", _SERVICES))
    queue = _allowed_value(tiles, "queue")
    if queue is None or queue.get("total") is None:
        gaps.append(Gap("queue", "Mail queue could not be read", Link("Open mail queue", "/ui/queue")))
    if traffic is None or traffic.inbound is None or traffic.outbound is None:
        label = _kind_label(tiles.get("traffic-24h"), allow_unreadable=False)
        gaps.append(Gap("traffic", f"Mail traffic: {label}", Link("Open system status", "/ui/system")))
    quota_text, _, complete = _quota_counts(tiles)
    if not complete:
        gaps.append(Gap("quota", f"Quota usage: {quota_text}", Link("Open quota details", "/ui/mailboxes#quota")))
    spam = _allowed_value(tiles, "spam-rate")
    if spam is None or spam.get("rate") is None:
        label = _kind_label(tiles.get("spam-rate"), allow_unreadable=False)
        gaps.append(Gap("spam", f"Spam statistics: {label}", Link("Open anti-spam", "/ui/antispam")))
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
        summary=_STATE_SUMMARIES[state] + (_RSPAMD_DOWN if _rspamd_failed(tiles) else ""),
        production=_production(readiness),
        production_ready=readiness is not None and readiness.level is Level.READY,
        action=_action(state, readiness, tiles),
        checked_at=times.page_updated,
        simulated=simulated,
        cards=(
            _system_card(state, tiles, readiness, simulated=simulated, last_successful_check=times.last_successful),
            _flow_card(tiles, traffic),
            _issues_card(tiles, readiness, simulated=simulated),
            _mailbox_card(tiles),
        ),
        gaps=_gaps(tiles, traffic, state=state),
    )


def with_starting_point(overview: Overview, reason: str) -> Overview:
    """Badge the open-issues card with the missing starting point and its reason; it is not counted as an issue.

    A failed state keeps the card's one badge; the reason then stays only in the hidden detail.
    """
    text = f"No starting point saved: {reason}"
    changes = Link("Review changes", "/ui/changes")

    def mark(card: Card) -> Card:
        if card.id != "open-issues":
            return card
        if card.status not in ("", "action_required", "unknown"):
            return replace(card, facts=(*card.facts, text))
        return replace(card, status="no_starting_point", status_text=text, link=changes)

    return replace(overview, cards=tuple(mark(card) for card in overview.cards))
