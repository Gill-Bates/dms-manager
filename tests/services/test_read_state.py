#!/usr/bin/env python3
#
# tests/services/test_read_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The typed pending state: Analyzing is produced only by a pending read and never outlives it."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.read_state import (
    BADGE_KEY_PENDING,
    REASON_REFRESH_EXHAUSTED,
    REFRESH_LIMIT,
    FieldRead,
    ReadState,
    exhausted,
    settle,
)

APP = Path(__file__).resolve().parents[2] / "app"


def test_only_the_pending_state_maps_to_the_analyzing_badge() -> None:
    assert ReadState.PENDING.badge_key == BADGE_KEY_PENDING == "analyzing"
    assert {state.badge_key for state in ReadState if state is not ReadState.PENDING}.isdisjoint({BADGE_KEY_PENDING})


def test_python_code_names_the_analyzing_key_only_in_the_state_module() -> None:
    offenders = [
        str(path.relative_to(APP))
        for path in APP.rglob("*.py")
        if path.name != "read_state.py" and '"analyzing"' in path.read_text(encoding="utf-8")
    ]
    assert not offenders, "use read_state.BADGE_KEY_PENDING or ReadState.PENDING.badge_key: " + ", ".join(offenders)


@pytest.mark.parametrize("state", [ReadState.KNOWN, ReadState.UNKNOWN, ReadState.UNAVAILABLE])
def test_a_final_state_is_never_changed_by_settling(state: ReadState) -> None:
    read = FieldRead("a@mail-test.org", state, "why")
    assert settle(read, REFRESH_LIMIT + 5) == read


def test_a_pending_field_stays_pending_within_the_limit_and_settles_as_unknown_after_it() -> None:
    read = FieldRead("a@mail-test.org", ReadState.PENDING)
    assert not exhausted(REFRESH_LIMIT - 1)
    assert settle(read, REFRESH_LIMIT - 1) == read
    assert exhausted(REFRESH_LIMIT)
    assert settle(read, REFRESH_LIMIT) == FieldRead("a@mail-test.org", ReadState.UNKNOWN, REASON_REFRESH_EXHAUSTED)
