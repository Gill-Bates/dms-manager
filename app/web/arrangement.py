#!/usr/bin/env python3
#
# app/web/arrangement.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Row-flow arrangement of the dashboard tiles for the keyboard form "Customize dashboard" (Requirement 50.7, 50.10).
The same flow is rendered as Bootstrap columns and mirrored by dashboard-layout.js, so a saved layout looks the same
with and without script support.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.services.tiles import GRID_COLUMNS, MAX_TILE_HEIGHT, TILE_IDS, TILES, Placement

WIDTH_CHOICES = (3, 4, 6, 8, 12)
HEIGHT_CHOICES = tuple(range(1, MAX_TILE_HEIGHT + 1))
_DEFAULT_SIZE = {tile.id: (tile.default.w, tile.default.h) for tile in TILES}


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


def flow(entries: Sequence[Entry]) -> tuple[Placement, ...]:
    """Pack the entries left to right and top to bottom; a hidden tile keeps the slot it would take without using it."""
    x = y = row_height = 0
    placed: list[Placement] = []
    for entry in entries:
        if x + entry.w > GRID_COLUMNS:
            x, y, row_height = 0, y + row_height, 0
        placed.append(Placement(entry.id, x, y, entry.w, entry.h, entry.hidden))
        if not entry.hidden:
            x += entry.w
            row_height = max(row_height, entry.h)
    return tuple(placed)


def entries_of(placements: Sequence[Placement]) -> list[Entry]:
    return [Entry(item.id, item.w, item.h, item.hidden, item.x, item.y) for item in ordered(placements)]


_STEPS = {"up": -1, "down": 1}


def move(entries: Sequence[Entry], tile_id: str, direction: str) -> list[Entry]:
    """Swap a tile with its neighbour; a move beyond either end changes nothing, an unknown direction is refused."""
    if direction not in _STEPS:
        message = f"unknown move direction: {direction!r}"
        raise ValueError(message)
    result = list(entries)
    position = next((index for index, entry in enumerate(result) if entry.id == tile_id), None)
    target = None if position is None else position + _STEPS[direction]
    if position is None or target is None or not 0 <= target < len(result):
        return result
    result[position], result[target] = result[target], result[position]
    return result


def _number(raw: str | None, allowed: Sequence[int], fallback: int) -> int:
    try:
        value = int(raw or "")
    except ValueError:
        return fallback
    return value if value in allowed else fallback


def entries_from_form(current: Sequence[Entry], form: Mapping[str, Sequence[str]]) -> list[Entry]:
    """Entries as the form submitted them; unknown ids are dropped and sizes outside the grid keep their value."""
    by_id = {entry.id: entry for entry in current}
    submitted = [tile_id for tile_id in form.get("order", ()) if tile_id in by_id]
    order = [*dict.fromkeys(submitted)]
    order += [entry.id for entry in current if entry.id not in order]
    shown = set(form.get("visible", ()))
    result = []
    for tile_id in order:
        base = by_id[tile_id]
        width = _number((form.get(f"w_{tile_id}") or [None])[-1], range(1, GRID_COLUMNS + 1), base.w)
        height = _number((form.get(f"h_{tile_id}") or [None])[-1], HEIGHT_CHOICES, base.h)
        result.append(Entry(tile_id, width, height, tile_id not in shown))
    return result


def default_entries() -> list[Entry]:
    return [
        Entry(tile.id, tile.default.w, tile.default.h, tile.default.hidden, tile.default.x, tile.default.y)
        for tile in TILES
    ]
