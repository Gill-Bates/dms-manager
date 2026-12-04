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
    HERO_IDS,
    HERO_WIDGETS,
    LAYOUT_IDS,
    LAYOUT_VERSION,
    MAX_TILE_HEIGHT,
    OPTIONAL_TILE_IDS,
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
_V1_VERSION = 1
# x, y, w, h, hidden of the optional tiles in the version 1 standard layout.
_V1_OPTIONAL_PLACEMENTS = {
    "spam-rate": (6, 0, 3, 1, False),
    "traffic-24h": (0, 1, 8, 2, False),
    "quota-usage": (0, 3, 12, 2, False),
}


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


def _validate_body(layout: object, *, version_1: bool = False) -> tuple[Placement, ...]:
    if not isinstance(layout, list):
        message = "layout is not a list"
        raise LayoutInvalidError(message)
    placements = tuple(_placement(entry) for entry in layout)
    ids = [placement.id for placement in placements]
    if len(set(ids)) != len(ids) or set(ids) != set(TILE_IDS if version_1 else LAYOUT_IDS):
        message = "tile ids are unknown, duplicated or missing"
        raise LayoutInvalidError(message)
    shown = [item for item in placements if not item.hidden]
    # The hero row and the tile grid are separate areas, so only tiles of the same area can overlap.
    groups = [shown]
    if not version_1:
        for hero in HERO_WIDGETS:
            placement = next(item for item in placements if item.id == hero.id)
            if (placement.w, placement.h) != (hero.default.w, hero.default.h):
                message = f"{hero.id}: a hero card has a fixed size"
                raise LayoutInvalidError(message)
        groups = [[item for item in shown if item.id in HERO_IDS], [item for item in shown if item.id not in HERO_IDS]]
    for group in groups:
        for index, first in enumerate(group):
            if any(_overlap(first, second) for second in group[index + 1 :]):
                message = f"{first.id}: tiles overlap"
                raise LayoutInvalidError(message)
    return placements


def validate_layout(version: object, layout: object) -> tuple[Placement, ...]:
    """The placements of a valid layout; raises LayoutInvalidError otherwise.

    Every registry tile must appear exactly once, so a tile added later never shows up silently. A hidden
    tile keeps valid bounds but takes no space, so it does not take part in the overlap check.
    """
    if not _integer(version) or version != LAYOUT_VERSION:
        message = "unknown layout version"
        raise LayoutInvalidError(message)
    return _validate_body(layout)


def migrate_v1_layout(layout: object) -> list[dict[str, object]]:
    """Version 1 to version 2: the core cards replace the old tiles, so only the optional tiles keep a placement.

    A version 1 layout is validated first. One that still holds the version 1 positions of the optional tiles was
    never arranged by the user and becomes the version 2 standard layout, where those tiles are hidden.
    """
    by_id = {placement.id: placement for placement in _validate_body(layout, version_1=True)}
    arranged = any(
        (by_id[tile_id].x, by_id[tile_id].y, by_id[tile_id].w, by_id[tile_id].h, by_id[tile_id].hidden) != original
        for tile_id, original in _V1_OPTIONAL_PLACEMENTS.items()
    )
    if not arranged:
        return [asdict(placement) for placement in default_layout()]
    return [asdict(by_id[item.id] if item.id in OPTIONAL_TILE_IDS else item) for item in default_layout()]


def with_core_tiles(layout: object) -> object:
    """The GUI arranges the heroes and the optional tiles; a missing core tile keeps its hidden default placement."""
    if not isinstance(layout, list) or not all(
        isinstance(entry, Mapping) and isinstance(entry.get("id"), str) for entry in layout
    ):
        return layout
    present = {entry.get("id") for entry in layout}
    selectable = {*OPTIONAL_TILE_IDS, *HERO_IDS}
    added = [asdict(tile.default) for tile in TILES if tile.id not in present and tile.id not in selectable]
    return [*layout, *added]


def _hero_row(layout: list[Mapping[str, object]]) -> int:
    """First free row of the hero row, below every hero a stored layout already holds."""
    bottoms = [
        entry["y"] + entry["h"]
        for entry in layout
        if entry.get("id") in HERO_IDS and _integer(entry.get("y")) and _integer(entry.get("h"))
    ]
    return max(bottoms, default=0)


def complete_stored_layout(layout: object, *, with_heroes: bool = True) -> object:
    """A stored layout that predates newer tiles gets them appended; core cards stay hidden, selectable tiles show.

    A layout without a hero card predates them: its ``mailboxes`` entry was a hidden core placeholder, not a choice.
    """
    if not isinstance(layout, list) or not all(
        isinstance(entry, Mapping) and isinstance(entry.get("id"), str) for entry in layout
    ):
        return layout
    if with_heroes and all(entry.get("id") not in HERO_IDS or entry.get("id") == "mailboxes" for entry in layout):
        layout = [entry for entry in layout if entry.get("id") != "mailboxes"]
    present = {entry.get("id") for entry in layout}
    added: list[dict[str, object]] = []
    if with_heroes:
        missing_heroes = [hero for hero in HERO_WIDGETS if hero.id not in present]
        hero_row = _hero_row(layout)
        for hero in missing_heroes:
            standard = len(missing_heroes) == len(HERO_WIDGETS)
            added.append(
                asdict(hero.default if standard else Placement(hero.id, 0, hero_row, hero.default.w, hero.default.h))
            )
            hero_row += hero.default.h
    selectable = HERO_IDS if with_heroes else ()
    missing = [tile for tile in TILES if tile.id not in present and tile.id not in selectable]
    bottoms = [
        entry["y"] + entry["h"]
        for entry in layout
        if entry.get("id") not in HERO_IDS
        and _integer(entry.get("y"))
        and _integer(entry.get("h"))
        and not entry.get("hidden")
    ]
    row = max(bottoms, default=0)
    for tile in missing:
        hidden = tile.id not in OPTIONAL_TILE_IDS
        added.append({"id": tile.id, "x": 0, "y": row, "w": tile.default.w, "h": tile.default.h, "hidden": hidden})
        row += 0 if hidden else tile.default.h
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
        version = record["version"]
        layout = complete_stored_layout(record["layout"], with_heroes=version != _V1_VERSION)
        if _integer(version) and version == _V1_VERSION:
            try:
                version, layout = LAYOUT_VERSION, migrate_v1_layout(layout)
            except LayoutInvalidError:
                logger.warning("stored version 1 dashboard layout rejected, Standard_Layout applies")
        return resolve_layout(version, layout)

    def save(self, actor: Actor, user_id: int, version: object, layout: object) -> tuple[Placement, ...]:
        """Validate, store and audit in one transaction; raises LayoutInvalidError before anything is written."""
        if _integer(version) and version == _V1_VERSION:
            version, layout = LAYOUT_VERSION, migrate_v1_layout(layout)
        placements = validate_layout(version, with_core_tiles(layout))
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
