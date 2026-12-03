#!/usr/bin/env python3
#
# app/web/arrangement.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Reading-order entries of the dashboard tiles, mirrored by dashboard-layout.js (Requirement 50.6)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.services.tiles import MAX_TILE_HEIGHT, TILE_IDS, TILES, Placement

HEIGHT_CHOICES = tuple(range(1, MAX_TILE_HEIGHT + 1))


@dataclass(frozen=True)
class Entry:
    id: str
    w: int
    h: int
    hidden: bool = False
    x: int = 0
    y: int = 0


def ordered(placements: Sequence[Placement]) -> list[Placement]:
    """Reading order of a layout: rows first, then columns; a hidden tile sorts before the tile that took its slot."""
    index = {tile_id: position for position, tile_id in enumerate(TILE_IDS)}
    return sorted(placements, key=lambda item: (item.y, item.x, 0 if item.hidden else 1, index.get(item.id, 0)))


def entries_of(placements: Sequence[Placement]) -> list[Entry]:
    return [Entry(item.id, item.w, item.h, item.hidden, item.x, item.y) for item in ordered(placements)]


def default_entries() -> list[Entry]:
    return [
        Entry(tile.id, tile.default.w, tile.default.h, tile.default.hidden, tile.default.x, tile.default.y)
        for tile in TILES
    ]
