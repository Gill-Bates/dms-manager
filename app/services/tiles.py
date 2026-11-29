#!/usr/bin/env python3
#
# app/services/tiles.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard tile registry and tile states (design C.10, Requirements 50.1, 50.11, 50.12, 41.13).

The Service_Layer, not the template, decides whether a tile may show a value: without a proven backend
interface a tile is "nicht verfügbar" or "Unknown" and carries no value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.adapters.capability_matrix import CapabilityMatrix, Evidence
from app.schemas.capabilities import Capability

GRID_COLUMNS = 12
MAX_TILE_HEIGHT = 4
LAYOUT_VERSION = 1


class TileKind(StrEnum):
    METRIC = "Kennzahl"
    CHART = "Diagramm"


class TileState(StrEnum):
    AVAILABLE = "verfügbar"
    UNAVAILABLE = "nicht verfügbar"
    SIMULATED = "simuliert"
    UNKNOWN = "Unknown"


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

    @property
    def value_allowed(self) -> bool:
        return self.state in {TileState.AVAILABLE, TileState.SIMULATED}


TILES: tuple[TileDefinition, ...] = (
    TileDefinition(
        "mailboxes",
        "Postfächer",
        TileKind.METRIC,
        "Anzahl Postfächer und Domains aus dem Actual_State",
        Placement("mailboxes", 0, 0, 3, 1),
        (Capability.MAILBOX_MANAGEMENT,),
    ),
    TileDefinition(
        "queue",
        "Mail Queue",
        TileKind.METRIC,
        "Queue-Umfang (postqueue)",
        Placement("queue", 3, 0, 3, 1),
        (Capability.MAIL_QUEUE,),
    ),
    TileDefinition(
        "spam-rate",
        "Spamquote",
        TileKind.METRIC,
        "Zeitreihe Spam/gesamt der letzten 24 Stunden",
        Placement("spam-rate", 6, 0, 3, 1),
        (Capability.SPAM_STATISTICS,),
        timeseries=True,
    ),
    TileDefinition(
        "dms-status",
        "DMS Status",
        TileKind.METRIC,
        "Operational_State je Dienst",
        Placement("dms-status", 9, 0, 3, 1),
        (Capability.SERVICE_STATUS,),
        unknown_when_unproven=True,
    ),
    TileDefinition(
        "traffic-24h",
        "Mailverkehr – letzte 24 Stunden",
        TileKind.CHART,
        "Zeitreihe ein- und ausgehend",
        Placement("traffic-24h", 0, 1, 8, 2),
        (Capability.LOG_ACCESS,),
        timeseries=True,
    ),
    TileDefinition(
        "pending-changes",
        "Pending Changes",
        TileKind.METRIC,
        "Anzahl vorgemerkter Änderungen",
        Placement("pending-changes", 8, 1, 4, 1),
    ),
    TileDefinition(
        "drift",
        "Configuration Drift",
        TileKind.METRIC,
        "letztes Abgleich-Ergebnis",
        Placement("drift", 8, 2, 4, 1),
    ),
    TileDefinition(
        "quota-usage",
        "Quota-Verbrauch je Postfach",
        TileKind.CHART,
        "Dovecot-Quota je Postfach (IMAP-Master-Account)",
        Placement("quota-usage", 0, 3, 12, 2),
    ),
)
TILE_IDS = tuple(tile.id for tile in TILES)


def default_layout() -> tuple[Placement, ...]:
    """The Standard_Layout on the 12-column grid."""
    return tuple(tile.default for tile in TILES)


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
        return TileStatus(tile.id, TileState.SIMULATED, "Demodaten des simulierten Adapters")
    states = [evidence.get(capability, Evidence.UNVERIFIED) for capability in tile.capabilities]
    if Evidence.PROVEN in states:
        if tile.timeseries and not live_sampling:
            return TileStatus(
                tile.id, TileState.UNAVAILABLE, "Zeitreihenerfassung gegen den echten Dienst ist nicht angebunden"
            )
        return TileStatus(tile.id, TileState.AVAILABLE, "")
    if all(state is Evidence.NOT_FEASIBLE for state in states):
        return TileStatus(tile.id, TileState.UNAVAILABLE, "kein Integrationsweg realisierbar")
    state = TileState.UNKNOWN if tile.unknown_when_unproven else TileState.UNAVAILABLE
    return TileStatus(tile.id, state, "Backend-Schnittstelle nicht verifiziert")


def tile_statuses(
    evidence: Mapping[Capability, Evidence], *, simulated: bool = False, live_sampling: bool = False
) -> dict[str, TileStatus]:
    return {tile.id: tile_status(tile, evidence, simulated=simulated, live_sampling=live_sampling) for tile in TILES}
