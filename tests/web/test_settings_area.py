#!/usr/bin/env python3
#
# tests/web/test_settings_area.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Area staging: the reported refusal and its error code belong to the same tile."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from app.services.staging import StagingError
from app.web.settings_area import AreaTile, stage_area


def _invalid(_raw: str) -> object:
    message = "not a switch value"
    raise ValueError(message)


def _refused() -> object:
    raise StagingError("setting_locked", "The setting is locked.")


def _ctx() -> Any:
    return cast("Any", SimpleNamespace(access=SimpleNamespace(stage=True)))


def test_the_reported_code_belongs_to_the_first_refused_tile_not_to_a_later_one() -> None:
    tiles = [
        AreaTile(key="a", label="Tile A", current=False, parse=_invalid),
        AreaTile(key="b", label="Tile B", current=False, check=_refused),
    ]
    result = stage_area(_ctx(), {"a": ["true"], "b": ["true"]}, tiles)
    assert result.notice.text.startswith("Tile A (+1 more)")
    assert result.code == ""


def test_a_staging_refusal_reports_its_own_code() -> None:
    tiles = [
        AreaTile(key="b", label="Tile B", current=False, check=_refused),
        AreaTile(key="a", label="Tile A", current=False, parse=_invalid),
    ]
    result = stage_area(_ctx(), {"a": ["true"], "b": ["true"]}, tiles)
    assert result.notice.text.startswith("Tile B (+1 more)")
    assert result.code == "setting_locked"
