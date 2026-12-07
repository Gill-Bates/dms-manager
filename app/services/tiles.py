#!/usr/bin/env python3
#
# app/services/tiles.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard tile registry and tile states (design C.10, Requirements 50.1, 50.11, 50.12, 41.13).

The Service_Layer, not the template, decides whether a tile may show a value: without a proven backend
interface a tile is "unavailable" or "unknown" and carries no value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.adapters.capability_matrix import CapabilityMatrix, Evidence
from app.schemas.capabilities import Capability
from app.services.read_state import FieldRead

GRID_COLUMNS = 12
MAX_TILE_HEIGHT = 4
LAYOUT_VERSION = 2
REASON_SIMULATED = "Sample data from the simulated adapter"
REASON_NOT_WIRED = "Unavailable: live collection is not connected yet"
REASON_NOT_VERIFIED = "Unavailable: the backend interface is not verified"
REASON_NOT_SUPPORTED = "Not supported by the current DMS Manager adapter"


class TileKind(StrEnum):
    METRIC = "metric"
    CHART = "chart"


class TileState(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    SIMULATED = "simulated"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Placement:
    id: str
    x: int
    y: int
    w: int
    h: int
    hidden: bool = False


@dataclass(frozen=True)
class TileDefinition:
    id: str
    title: str
    kind: TileKind
    source: str
    default: Placement
    # Any one proven capability suffices; empty means the tile needs no DMS interface.
    capabilities: tuple[Capability, ...] = ()
    timeseries: bool = False
    unknown_when_unproven: bool = False


@dataclass(frozen=True)
class TileStatus:
    tile_id: str
    state: TileState
    reason: str
    # Web only: the API keeps state and reason as they are while a first read is in flight.
    pending: bool = False
    fields: tuple[FieldRead, ...] = ()

    @property
    def value_allowed(self) -> bool:
        return self.state in {TileState.AVAILABLE, TileState.SIMULATED}


TILES: tuple[TileDefinition, ...] = (
    TileDefinition(
        "mailboxes",
        "Mailboxes",
        TileKind.METRIC,
        "Mailbox and domain counts from actual state",
        Placement("mailboxes", 9, 0, 3, 1),
        (Capability.MAILBOX_MANAGEMENT,),
    ),
    TileDefinition(
        "queue",
        "Mail Queue",
        TileKind.METRIC,
        "Queue size",
        Placement("queue", 3, 4, 3, 1, hidden=True),
        (Capability.MAIL_QUEUE_READ,),
    ),
    TileDefinition(
        "spam-rate",
        "Spam rate",
        TileKind.METRIC,
        "Spam share over the last 24 hours",
        Placement("spam-rate", 0, 0, 4, 1, hidden=True),
        (Capability.SPAM_STATISTICS,),
        timeseries=True,
    ),
    TileDefinition(
        "dms-status",
        "Services",
        TileKind.METRIC,
        "Observed service status",
        Placement("dms-status", 6, 4, 3, 1, hidden=True),
        (Capability.SERVICE_STATUS,),
        unknown_when_unproven=True,
    ),
    TileDefinition(
        "traffic-24h",
        "Mail traffic – last 24 hours",
        TileKind.CHART,
        "Inbound and outbound traffic",
        Placement("traffic-24h", 4, 0, 8, 2, hidden=True),
        (Capability.LOG_ACCESS,),
        timeseries=True,
    ),
    TileDefinition(
        "pending-changes",
        "Pending Changes",
        TileKind.METRIC,
        "Staged configuration changes",
        Placement("pending-changes", 9, 4, 3, 1, hidden=True),
    ),
    TileDefinition(
        "drift",
        "Differences",
        TileKind.METRIC,
        "Latest reconciliation result",
        Placement("drift", 0, 5, 3, 1, hidden=True),
    ),
    TileDefinition(
        "quota-usage",
        "Quota usage per mailbox",
        TileKind.CHART,
        "Dovecot quota per mailbox (IMAP master account)",
        Placement("quota-usage", 0, 2, 12, 2, hidden=True),
    ),
)
TILE_IDS = tuple(tile.id for tile in TILES)
# The core cards replace the other tiles in the GUI; these stay selectable as optional detail tiles.
OPTIONAL_TILE_IDS = ("spam-rate", "traffic-24h", "quota-usage", "dms-status")


@dataclass(frozen=True)
class HeroWidget:
    """A core card of the dashboard overview that the user can show, hide and order like a tile."""

    id: str
    title: str
    default: Placement


# The hero row keeps its own order: heroes are compared with each other only, never with the grid tiles.
HERO_WIDGETS: tuple[HeroWidget, ...] = (
    HeroWidget("system", "System status", Placement("system", 0, 0, 3, 1)),
    HeroWidget("mail-flow", "Mail flow", Placement("mail-flow", 3, 0, 3, 1)),
    HeroWidget("open-issues", "Open issues", Placement("open-issues", 6, 0, 3, 1)),
    HeroWidget("mailboxes", "Mailboxes", Placement("mailboxes", 9, 0, 3, 1)),
)
HERO_IDS = tuple(hero.id for hero in HERO_WIDGETS)
# Every id a layout holds: the heroes first, then the registry tiles that are not a hero.
LAYOUT_IDS = (*HERO_IDS, *(tile_id for tile_id in TILE_IDS if tile_id not in HERO_IDS))


def default_layout() -> tuple[Placement, ...]:
    """The Standard_Layout on the 12-column grid."""
    return (*(hero.default for hero in HERO_WIDGETS), *(tile.default for tile in TILES if tile.id not in HERO_IDS))


def evidence_from_matrix(matrix: CapabilityMatrix) -> dict[Capability, Evidence]:
    return {entry.id: entry.evidence for entry in matrix.functions}


def tile_status(
    tile: TileDefinition,
    evidence: Mapping[Capability, Evidence],
    *,
    simulated: bool = False,
    live_sampling: bool = False,
) -> TileStatus:
    """State of one tile.

    ``simulated`` marks demo data of the simulated adapter. ``live_sampling`` says that the time-series
    sampler reads a real backend; until then a time-series tile never counts as available.
    """
    if not tile.capabilities:
        return TileStatus(tile.id, TileState.AVAILABLE, "")
    if simulated:
        return TileStatus(tile.id, TileState.SIMULATED, REASON_SIMULATED)
    states = [evidence.get(capability, Evidence.UNVERIFIED) for capability in tile.capabilities]
    if Evidence.PROVEN in states:
        if tile.timeseries and not live_sampling:
            return TileStatus(tile.id, TileState.UNAVAILABLE, REASON_NOT_WIRED)
        return TileStatus(tile.id, TileState.AVAILABLE, "")
    if all(state is Evidence.NOT_FEASIBLE for state in states):
        return TileStatus(tile.id, TileState.UNAVAILABLE, REASON_NOT_SUPPORTED)
    state = TileState.UNKNOWN if tile.unknown_when_unproven else TileState.UNAVAILABLE
    return TileStatus(tile.id, state, REASON_NOT_VERIFIED)


def tile_statuses(
    evidence: Mapping[Capability, Evidence], *, simulated: bool = False, live_sampling: bool = False
) -> dict[str, TileStatus]:
    return {tile.id: tile_status(tile, evidence, simulated=simulated, live_sampling=live_sampling) for tile in TILES}
