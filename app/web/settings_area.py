#!/usr/bin/env python3
#
# app/web/settings_area.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Stage the independent settings of one option area in a single submit (DMS-AREA-001)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.services.staging import StagingError
from app.web.support import Ctx, Notice, attempt, raw_value, stage_value
from app.web.text import ERROR_TEXT

_STAGED = "staged"
_UNCHANGED = "unchanged"
_NOT_AUTHORIZED = "Not authorized"


def parse_switch(text: str) -> bool:
    if text not in {"true", "false"}:
        message = "The value must be true or false."
        raise ValueError(message)
    return text == "true"


@dataclass(frozen=True)
class AreaTile:
    """One setting of an option area as the form was rendered.

    ``current`` is the selected value the form shows (staged value if present, else the approved one), so only a
    differing posted value is staged. ``check`` runs before staging and raises the refusal of a blocked key.
    """

    key: str
    label: str
    current: object
    stageable: bool = True
    refusal_title: str = ""
    parse: Callable[[str], object] = parse_switch
    check: Callable[[], object] | None = None


@dataclass(frozen=True)
class AreaResult:
    notice: Notice
    staged: int
    code: str = ""


def _apply(ctx: Ctx, tile: AreaTile, values: dict[str, list[str]], codes: list[str]) -> str:
    try:
        wanted = tile.parse(raw_value(values, tile.key).strip())
        if wanted == tile.current:
            return _UNCHANGED
        if not tile.stageable:
            message = "It is not available."
            raise ValueError(message)
        if tile.check is not None:
            tile.check()
        stage_value(ctx, tile.key, wanted)
    except StagingError as error:
        codes.append(error.code)
        raise
    return _STAGED


def _count_text(count: int) -> str:
    return f"{count} change staged." if count == 1 else f"{count} changes staged."


def stage_area(ctx: Ctx, values: dict[str, list[str]], tiles: Sequence[AreaTile]) -> AreaResult:
    """Stage every posted tile whose value differs from the rendered one, key by key through the staging use case.

    A key that is not posted (a disabled control) is skipped. A refusal of one key does not hide the others: the
    one short notice names the staged count and the first refused key. An authorization refusal stops at once.
    """
    if not ctx.access.stage:
        return AreaResult(Notice("error", _NOT_AUTHORIZED, ERROR_TEXT["permission_denied"]), 0)
    staged = 0
    failed: list[tuple[AreaTile, Notice, str]] = []
    for tile in tiles:
        if tile.key not in values:
            continue
        codes: list[str] = []
        outcome = attempt(lambda tile=tile, codes=codes: _apply(ctx, tile, values, codes), "Staged")
        if outcome.kind != "success":
            if outcome.title == _NOT_AUTHORIZED:
                return AreaResult(outcome, staged)
            failed.append((tile, outcome, codes[0] if codes else ""))
        elif outcome.text == _STAGED:
            staged += 1
    if not failed:
        text = _count_text(staged) if staged else "No changes to stage."
        return AreaResult(Notice("success" if staged else "info", "Staged" if staged else "No changes", text), staged)
    tile, outcome, code = failed[0]
    more = f" (+{len(failed) - 1} more)" if len(failed) > 1 else ""
    reason = f"{tile.label}{more}: {outcome.text}"
    if not staged:
        return AreaResult(Notice("error", tile.refusal_title or outcome.title, reason), 0, code)
    return AreaResult(Notice("warning", "Partly staged", f"{_count_text(staged)} {reason}"), staged, code)
