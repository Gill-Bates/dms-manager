#!/usr/bin/env python3
#
# tests/layout/test_layout_css_resolution.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The token resolver of layout_css on synthetic stylesheets: what the palette and contrast tests rely on."""

from __future__ import annotations

import pytest
from design_contract_css import parse_css
from layout_css import STATES, ThemeState, contrast, effective_scheme, resolve, resolved_tokens

_DARK = next(state for state in STATES if state.name == "explicit-dark, OS dark")
_SYSTEM_DARK = next(state for state in STATES if state.name == "system, OS dark")
_SYSTEM_LIGHT = next(state for state in STATES if state.name == "system, OS light")
_EXPLICIT_LIGHT_OS_DARK = next(state for state in STATES if state.name == "explicit-light, OS dark")

# The dark palette is defined once and referenced from the media case and the explicit case.
_SINGLE_PALETTE = """
:root { color-scheme: light dark; --palette-dark-surface: #101010; --color-surface: #ffffff; }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) { --color-surface: var(--palette-dark-surface); }
}
:root[data-theme="dark"] { color-scheme: dark; --color-surface: var(--palette-dark-surface); }
:root[data-theme="light"] { color-scheme: light; }
"""
_DIVERGING_PALETTE = _SINGLE_PALETTE.replace(
    '  :root:not([data-theme="light"]) { --color-surface: var(--palette-dark-surface); }',
    '  :root:not([data-theme="light"]) { --color-surface: #222222; }',
)


def _blocks(source: str) -> list[tuple[str, object]]:
    return [("synthetic.css", block) for block in parse_css(source)]


def test_one_dark_palette_referenced_from_several_places_resolves_the_same() -> None:
    blocks = _blocks(_SINGLE_PALETTE)
    assert resolved_tokens(_SYSTEM_DARK, blocks) == resolved_tokens(_DARK, blocks)
    assert resolved_tokens(_DARK, blocks)["--color-surface"] == "#101010"


def test_a_diverging_dark_definition_is_detected_by_the_resolved_comparison() -> None:
    blocks = _blocks(_DIVERGING_PALETTE)
    assert resolved_tokens(_SYSTEM_DARK, blocks) != resolved_tokens(_DARK, blocks)


def test_light_dark_pairs_follow_the_effective_scheme() -> None:
    blocks = _blocks(
        ":root { color-scheme: light dark; --color-text: light-dark(#111111, #eeeeee); }\n"
        ':root[data-theme="light"] { color-scheme: light; }\n'
        ':root[data-theme="dark"] { color-scheme: dark; }\n'
    )
    assert resolved_tokens(_SYSTEM_LIGHT, blocks)["--color-text"] == "#111111"
    assert resolved_tokens(_SYSTEM_DARK, blocks)["--color-text"] == "#eeeeee"
    assert resolved_tokens(_EXPLICIT_LIGHT_OS_DARK, blocks)["--color-text"] == "#111111"
    assert effective_scheme(_EXPLICIT_LIGHT_OS_DARK, {"color-scheme": "light"}) == "light"


def test_var_chains_fallbacks_and_cycles() -> None:
    cascade = {"--a": "var(--b)", "--b": "light-dark(#111111, var(--c))", "--c": "#222222", "--loop": "var(--loop)"}
    assert resolve("var(--a)", cascade, "dark") == "#222222"
    assert resolve("var(--missing, #333333)", cascade, "light") == "#333333"
    with pytest.raises(ValueError, match="undefined custom property"):
        resolve("var(--missing)", cascade, "light")
    with pytest.raises(ValueError, match="circular"):
        resolve("var(--loop)", cascade, "light")


def test_unsupported_root_selector_with_tokens_fails_loudly() -> None:
    blocks = _blocks(':root:where([data-theme="dark"]) { --color-surface: #000000; }')
    with pytest.raises(AssertionError, match="unsupported root selector"):
        resolved_tokens(ThemeState("x", "dark", False), blocks)


def test_contrast_matches_the_wcag_reference_values() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#ffffff", "#ffffff") == pytest.approx(1.0)
    assert contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)
