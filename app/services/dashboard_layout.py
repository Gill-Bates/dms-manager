#!/usr/bin/env python3
#
# app/services/dashboard_layout.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard_Layout validation, fallback and persistence (design C.11, Requirements 50.7 to 50.9, 42.12, 26.1).

Saving and resetting change the Management_Application_State only: one SQLite transaction, no
Change_Set, no re-authentication, audited in the same transaction so an audit failure rolls it back.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent, DashboardLayoutRepository
from app.services.ports import Actor, AuditSink
from app.services.tiles import (
    GRID_COLUMNS,
    LAYOUT_VERSION,
    MAX_TILE_HEIGHT,
    TILE_IDS,
    TILES,
    Placement,
    default_layout,
)

logger = logging.getLogger(__name__)

ACTION_SAVE = "dashboard_layout.save"
ACTION_RESET = "dashboard_layout.reset"
RESULT_SUCCESS = "success"

_REQUIRED_KEYS = frozenset({"id", "x", "y", "w", "h"})
_ALLOWED_KEYS = _REQUIRED_KEYS | {"hidden"}


class LayoutInvalidError(ValueError):
    """The layout violates the rules of design C.11; the API answers 422."""


@dataclass(frozen=True)
class ResolvedLayout:
    placements: tuple[Placement, ...]
    is_default: bool


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _placement(entry: object) -> Placement:
    if not isinstance(entry, Mapping):
        message = "entry is not an object"
        raise LayoutInvalidError(message)
    keys = set(entry)
    if not keys >= _REQUIRED_KEYS or not keys <= _ALLOWED_KEYS:
        message = "entry has missing or unknown fields"
        raise LayoutInvalidError(message)
    tile_id, x, y, w, h = (entry[key] for key in ("id", "x", "y", "w", "h"))
    hidden = entry.get("hidden", False)
    if (
        not isinstance(tile_id, str)
        or not all(_integer(number) for number in (x, y, w, h))
        or not isinstance(hidden, bool)
    ):
        message = "entry has a field of the wrong type"
        raise LayoutInvalidError(message)
    if x < 0 or y < 0 or not 1 <= w <= GRID_COLUMNS or x + w > GRID_COLUMNS or not 1 <= h <= MAX_TILE_HEIGHT:
        message = f"{tile_id}: position or size out of bounds"
        raise LayoutInvalidError(message)
    return Placement(tile_id, x, y, w, h, hidden)


def _overlap(first: Placement, second: Placement) -> bool:
    return (
        first.x < second.x + second.w
        and second.x < first.x + first.w
        and first.y < second.y + second.h
        and second.y < first.y + first.h
    )


def validate_layout(version: object, layout: object) -> tuple[Placement, ...]:
    """The placements of a valid layout; raises LayoutInvalidError otherwise.

    Every registry tile must appear exactly once, so a tile added later never shows up silently. A hidden
    tile keeps valid bounds but takes no space, so it does not take part in the overlap check.
    """
    if not _integer(version) or version != LAYOUT_VERSION:
        message = "unknown layout version"
        raise LayoutInvalidError(message)
    if not isinstance(layout, list):
        message = "layout is not a list"
        raise LayoutInvalidError(message)
    placements = tuple(_placement(entry) for entry in layout)
    ids = [placement.id for placement in placements]
    if len(set(ids)) != len(ids) or set(ids) != set(TILE_IDS):
        message = "tile ids are unknown, duplicated or missing"
        raise LayoutInvalidError(message)
    shown = [placement for placement in placements if not placement.hidden]
    for index, first in enumerate(shown):
        if any(_overlap(first, second) for second in shown[index + 1 :]):
            message = f"{first.id}: tiles overlap"
            raise LayoutInvalidError(message)
    return placements


def complete_stored_layout(layout: object) -> object:
    """A stored layout that predates newer tiles gets them appended below its shown tiles; invalid input stays as is."""
    if not isinstance(layout, list) or not all(isinstance(entry, Mapping) for entry in layout):
        return layout
    present = {entry.get("id") for entry in layout}
    missing = [tile for tile in TILES if tile.id not in present]
    bottoms = [
        entry["y"] + entry["h"]
        for entry in layout
        if _integer(entry.get("y")) and _integer(entry.get("h")) and not entry.get("hidden")
    ]
    row = max(bottoms, default=0)
    added = []
    for tile in missing:
        added.append({"id": tile.id, "x": 0, "y": row, "w": tile.default.w, "h": tile.default.h, "hidden": False})
        row += tile.default.h
    return [*layout, *added]


def resolve_layout(version: object, layout: object) -> ResolvedLayout:
    """A valid layout, otherwise the Standard_Layout; the reason is logged on the server only."""
    try:
        return ResolvedLayout(validate_layout(version, layout), is_default=False)
    except LayoutInvalidError as error:
        logger.warning("stored dashboard layout rejected, Standard_Layout applies: %s", error)
        return ResolvedLayout(default_layout(), is_default=True)


class DashboardLayoutService:
    def __init__(self, database: Database, audit: AuditSink) -> None:
        self._db = database
        self._audit = audit
        self._layouts = DashboardLayoutRepository(database)

    def load(self, user_id: int) -> ResolvedLayout:
        try:
            record = self._layouts.get(user_id)
        except json.JSONDecodeError:
            logger.warning("stored dashboard layout of user %s is not parsable, Standard_Layout applies", user_id)
            return ResolvedLayout(default_layout(), is_default=True)
        if record is None:
            return ResolvedLayout(default_layout(), is_default=True)
        return resolve_layout(record["version"], complete_stored_layout(record["layout"]))

    def save(self, actor: Actor, user_id: int, version: object, layout: object) -> tuple[Placement, ...]:
        """Validate, store and audit in one transaction; raises LayoutInvalidError before anything is written."""
        placements = validate_layout(version, layout)
        with self._db.transaction():
            self._layouts.save(user_id, LAYOUT_VERSION, [asdict(placement) for placement in placements])
            self._record(actor, ACTION_SAVE, user_id)
        return placements

    def reset(self, actor: Actor, user_id: int) -> None:
        with self._db.transaction():
            self._layouts.delete(user_id)
            self._record(actor, ACTION_RESET, user_id)

    def _record(self, actor: Actor, action: str, user_id: int) -> None:
        self._audit.record(
            AuditEvent(
                actor=actor.name,
                action=action,
                result=RESULT_SUCCESS,
                target=f"user:{user_id}",
                source_ip=actor.source_ip,
            )
        )
