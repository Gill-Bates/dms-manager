#!/usr/bin/env python3
#
# tests/layout/test_theme_contrast.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Resolved semantic colours per theme state and the contrast tiers of DMS-A11Y-001 (DMS-COLOR-002, THEME-006)."""

from __future__ import annotations

import pytest
from layout_css import STATES, ThemeState, contrast, effective_scheme, resolved_tokens

_TEXT = 4.5
_NON_TEXT = 3.0

# Text roles on the surfaces they are painted on (DMS-A11Y-001: text 4.5:1).
_TEXT_PAIRS = (
    ("--color-text", "--color-surface"),
    ("--color-text", "--color-canvas"),
    ("--color-text", "--color-surface-muted"),
    ("--color-text-muted", "--color-surface"),
    ("--color-text-muted", "--color-canvas"),
    ("--color-text-muted", "--color-surface-muted"),
    ("--color-sidebar-text", "--color-sidebar"),
    ("--color-sidebar-muted", "--color-sidebar"),
    ("--color-sidebar-active-text", "--color-sidebar-active"),
    ("--color-action-primary-bg", "--color-surface"),
    ("--color-action-primary-fg", "--color-action-primary-bg"),
    ("--color-action-primary-fg", "--color-action-primary-hover-bg"),
    ("--color-action-primary-fg", "--color-action-primary-active-bg"),
    ("--color-success-fg", "--color-success-bg"),
    ("--color-warning-fg", "--color-warning-bg"),
    ("--color-danger-fg", "--color-danger-bg"),
    ("--color-info-fg", "--color-info-bg"),
    ("--color-neutral-fg", "--color-neutral-bg"),
    ("--color-pending-fg", "--color-pending-bg"),
    ("--color-badge-success-fg", "--color-badge-success-bg"),
    ("--color-badge-warning-fg", "--color-badge-warning-bg"),
    ("--color-badge-danger-fg", "--color-badge-danger-bg"),
    ("--color-badge-info-fg", "--color-badge-info-bg"),
    ("--color-badge-neutral-fg", "--color-badge-neutral-bg"),
    ("--color-action-danger-fg", "--color-action-danger-bg"),
    ("--color-action-danger-fg", "--color-action-danger-hover-bg"),
    ("--color-action-danger-fg", "--color-action-danger-active-bg"),
    ("--color-notification-fg", "--color-notification-bg"),
)
# Functional control boundaries against every surface a control sits on (non-text 3:1).
_CONTROL_SURFACES = ("--color-surface", "--color-canvas", "--color-surface-muted")
_FOCUS_PAIRS = (
    ("--color-focus", "--color-surface"),
    ("--color-focus", "--color-canvas"),
    ("--color-focus", "--color-surface-muted"),
    ("--color-focus-sidebar", "--color-sidebar"),
)
_CHART_SERIES = tuple(f"--color-chart-series-{index}" for index in range(1, 8))
_STATE_INDICATOR_PAIRS = (("--color-sidebar-accent", "--color-sidebar-active"),)


def _by_state() -> list[tuple[ThemeState, dict[str, str]]]:
    return [(state, resolved_tokens(state)) for state in STATES]


def _ratio(tokens: dict[str, str], foreground: str, background: str) -> float:
    return contrast(tokens[foreground], tokens[background])


def test_dark_palette_resolves_identically_in_explicit_and_system_dark() -> None:
    by_name = {state.name: tokens for state, tokens in _by_state()}
    assert by_name["system, OS dark"] == by_name["explicit-dark, OS dark"]
    assert by_name["system, OS dark"] == by_name["explicit-dark, OS light"]


def test_light_palette_resolves_identically_in_explicit_and_system_light() -> None:
    by_name = {state.name: tokens for state, tokens in _by_state()}
    assert by_name["system, OS light"] == by_name["explicit-light, OS light"]
    assert by_name["system, OS light"] == by_name["explicit-light, OS dark"]


def test_light_and_dark_palettes_are_distinct_for_every_role_that_defines_a_pair() -> None:
    by_name = {state.name: tokens for state, tokens in _by_state()}
    light, dark = by_name["explicit-light, OS light"], by_name["explicit-dark, OS dark"]
    assert set(light) == set(dark)
    for role in ("--color-canvas", "--color-surface", "--color-text", "--color-border", "--color-divider"):
        assert light[role] != dark[role], role


def test_effective_color_scheme_follows_the_resolved_theme() -> None:
    expected = {
        "explicit-light, OS light": "light",
        "explicit-light, OS dark": "light",
        "explicit-dark, OS light": "dark",
        "explicit-dark, OS dark": "dark",
        "system, OS light": "light",
        "system, OS dark": "dark",
    }
    assert {state.name: effective_scheme(state) for state in STATES} == expected


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_text_pairs_reach_normal_text_contrast(state: ThemeState) -> None:
    tokens = resolved_tokens(state)
    for foreground, background in _TEXT_PAIRS:
        assert _ratio(tokens, foreground, background) >= _TEXT, (foreground, background)


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_control_borders_reach_non_text_contrast_on_every_surface(state: ThemeState) -> None:
    tokens = resolved_tokens(state)
    for surface in _CONTROL_SURFACES:
        assert _ratio(tokens, "--color-border", surface) >= _NON_TEXT, surface


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_focus_indicators_reach_non_text_contrast(state: ThemeState) -> None:
    tokens = resolved_tokens(state)
    for foreground, background in _FOCUS_PAIRS:
        assert _ratio(tokens, foreground, background) >= _NON_TEXT, (foreground, background)


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_active_navigation_accent_reaches_non_text_contrast(state: ThemeState) -> None:
    tokens = resolved_tokens(state)
    for foreground, background in _STATE_INDICATOR_PAIRS:
        assert _ratio(tokens, foreground, background) >= _NON_TEXT, (foreground, background)


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_disabled_state_keeps_the_documented_project_standard(state: ThemeState) -> None:
    # WCAG exempts the disabled state; DMS-A11Y-001 documents 4.5:1 as the stricter project standard.
    tokens = resolved_tokens(state)
    assert _ratio(tokens, "--color-disabled-fg", "--color-disabled-bg") >= _TEXT


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_dividers_and_control_borders_have_separate_roles(state: ThemeState) -> None:
    # DMS-COLOR-002: the divider is decorative and carries no 3:1 demand; two tokens with one role are merged.
    tokens = resolved_tokens(state)
    assert tokens["--color-divider"] != tokens["--color-border"]
    assert tokens.get("--color-border-strong", "") != tokens["--color-border"]


@pytest.mark.parametrize("state", STATES, ids=lambda state: state.name)
def test_chart_series_colours_reach_non_text_contrast_on_the_chart_surface(state: ThemeState) -> None:
    tokens = resolved_tokens(state)
    for series in _CHART_SERIES:
        assert _ratio(tokens, series, "--color-surface") >= _NON_TEXT, series
