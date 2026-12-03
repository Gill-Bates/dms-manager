#!/usr/bin/env python3
#
# tests/layout/layout_css.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared CSS reader for the static design-contract tests: cascade, token resolution, colour maths.

It builds on the gate's parser (tools/design_contract_css.py, on the pytest path) and adds what a
value check needs: the cascade of the root tokens per theme state, var() and light-dark() resolution.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from design_contract_css import Block, Decl, parse_css, split_top

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "app" / "templates"
CSS = ROOT / "app" / "static" / "css"

# Central stylesheets in the order base.html loads them (DMS-CASC-001); page stylesheets follow.
CENTRAL_STYLESHEETS = ("tokens.css", "base.css", "layout.css", "components.css", "utilities.css")
_SRGB_LINEAR_THRESHOLD = 0.04045
_SHORT_HEX = 3
_LONG_HEX = 6
_HEX_COLOR = re.compile(r"^#(?:[\da-fA-F]{3}|[\da-fA-F]{6})$")
_VAR_OPEN = re.compile(r"var\(")
_ATTRIBUTE_VALUE = re.compile(r'\[data-theme="(\w+)"\]')
_ROOT_SELECTOR = re.compile(r"^(?:html|:root)(.*)$")
_NOT_THEME = re.compile(r'^:not\(\[data-theme="(\w+)"\]\)$')
_THEME = re.compile(r'^\[data-theme="(\w+)"\]$')


@dataclass(frozen=True)
class ThemeState:
    """One combination of the user's data-theme choice and the operating-system preference."""

    name: str
    data_theme: str
    os_dark: bool


# Explicit choices must ignore the OS preference, system must follow it (DMS-THEME-006).
STATES = (
    ThemeState("explicit-light, OS light", "light", False),
    ThemeState("explicit-light, OS dark", "light", True),
    ThemeState("explicit-dark, OS light", "dark", False),
    ThemeState("explicit-dark, OS dark", "dark", True),
    ThemeState("system, OS light", "system", False),
    ThemeState("system, OS dark", "system", True),
)


def stylesheet(name: str) -> list[Block]:
    return parse_css((CSS / name).read_text(encoding="utf-8"))


def own_stylesheets() -> list[str]:
    """Every own stylesheet in cascade order: the central ones, then the page stylesheets."""
    pages = sorted(path.name for path in CSS.glob("*.css") if path.name not in CENTRAL_STYLESHEETS)
    return [*CENTRAL_STYLESHEETS, *pages]


def own_blocks() -> list[tuple[str, Block]]:
    return [(name, block) for name in own_stylesheets() for block in stylesheet(name)]


def central_blocks() -> list[tuple[str, Block]]:
    """Blocks of the central stylesheets as (file name, block) in cascade order."""
    return [(name, block) for name in CENTRAL_STYLESHEETS for block in stylesheet(name)]


def selector_members(block: Block) -> list[str]:
    return split_top(block.selector, ",")


def declared(blocks: Iterable[tuple[str, Block]], selector: str) -> dict[str, list[Decl]]:
    """Declarations per property of every block that lists exactly ``selector``, in cascade order."""
    found: dict[str, list[Decl]] = {}
    for _, block in blocks:
        if selector in selector_members(block):
            for decl in block.decls:
                found.setdefault(decl.name, []).append(decl)
    return found


def in_layer(block: Block) -> bool:
    return any(prelude.startswith("@layer") for prelude, _ in block.context)


def _media_active(context: tuple[tuple[str, int], ...], state: ThemeState) -> bool | None:
    """Whether the block's media conditions hold; None for a condition this reader does not model."""
    for prelude, _ in context:
        if prelude.startswith("@layer"):
            continue
        if prelude.startswith("@media"):
            condition = prelude.removeprefix("@media").strip()
            if condition == "(prefers-color-scheme: dark)":
                if not state.os_dark:
                    return False
            elif condition == "(prefers-color-scheme: light)":
                if state.os_dark:
                    return False
            else:
                return None
            continue
        return None
    return True


def _root_specificity(selector: str, state: ThemeState) -> int | None:
    """Specificity of a root-element selector when it matches the state, None when it does not apply."""
    match = _ROOT_SELECTOR.match(selector.strip())
    if match is None:
        return None  # component-scoped custom properties do not define the root palette
    rest = match.group(1)
    if not rest:
        return 1
    if (theme := _THEME.match(rest)) is not None:
        return 11 if state.data_theme == theme.group(1) else None
    if (negated := _NOT_THEME.match(rest)) is not None:
        return 11 if state.data_theme != negated.group(1) else None
    message = f"unsupported root selector {selector!r}: extend layout_css._root_specificity"
    raise AssertionError(message)


def root_cascade(state: ThemeState, blocks: Iterable[tuple[str, Block]] | None = None) -> dict[str, str]:
    """Winning value of every custom property and of color-scheme on the root element for the state."""
    pool = list(blocks) if blocks is not None else central_blocks()
    ranked: dict[str, tuple[tuple[int, int, int, int], str]] = {}
    for order, (_, block) in enumerate(pool):
        relevant = [decl for decl in block.decls if decl.name.startswith("--") or decl.name == "color-scheme"]
        if not relevant:
            continue
        active = _media_active(block.context, state)
        for member in selector_members(block):
            specificity = _root_specificity(member, state)
            if specificity is None or not active:
                continue
            for decl in relevant:
                rank = (int(decl.important), 0 if in_layer(block) else 1, specificity, order)
                if decl.name not in ranked or rank >= ranked[decl.name][0]:
                    ranked[decl.name] = (rank, decl.value)
    return {name: value for name, (_, value) in ranked.items()}


def effective_scheme(state: ThemeState, cascade: dict[str, str] | None = None) -> str:
    """The colour scheme the root renders in: the declared color-scheme, with OS preference for 'light dark'."""
    declared_scheme = (root_cascade(state) if cascade is None else cascade).get("color-scheme", "normal").split()
    if declared_scheme == ["light"]:
        return "light"
    if declared_scheme == ["dark"]:
        return "dark"
    if set(declared_scheme) == {"light", "dark"}:
        return "dark" if state.os_dark else "light"
    return "light"


def _call_end(text: str, open_paren: int) -> int:
    depth = 0
    for index in range(open_paren, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    message = f"unbalanced parentheses in {text!r}"
    raise ValueError(message)


def resolve(value: str, cascade: dict[str, str], scheme: str, _seen: tuple[str, ...] = ()) -> str:
    """Substitute var() and light-dark() in ``value`` for one cascade and scheme."""
    while (match := _VAR_OPEN.search(value)) is not None:
        end = _call_end(value, match.end() - 1)
        arguments = split_top(value[match.end() : end], ",")
        name = arguments[0]
        if name in _seen:
            message = f"circular custom property {name}"
            raise ValueError(message)
        if name in cascade:
            replacement = resolve(cascade[name], cascade, scheme, (*_seen, name))
        elif len(arguments) > 1:
            replacement = resolve(", ".join(arguments[1:]), cascade, scheme, _seen)
        else:
            message = f"undefined custom property {name}"
            raise ValueError(message)
        value = value[: match.start()] + replacement + value[end + 1 :]
    while (match := re.search(r"light-dark\(", value)) is not None:
        end = _call_end(value, match.end() - 1)
        light, dark = split_top(value[match.end() : end], ",")
        value = value[: match.start()] + (dark if scheme == "dark" else light) + value[end + 1 :]
    return value.strip()


def resolved_tokens(state: ThemeState, blocks: Iterable[tuple[str, Block]] | None = None) -> dict[str, str]:
    """Every ``--color-*`` token as the resolved colour string the root computes for the state."""
    cascade = root_cascade(state, blocks)
    scheme = effective_scheme(state, cascade)
    return {name: resolve(value, cascade, scheme) for name, value in cascade.items() if name.startswith("--color-")}


def to_rgb(color: str) -> tuple[int, int, int]:
    """sRGB channels of a #rgb or #rrggbb colour; anything else (alpha, functions) is not a contrast operand."""
    if _HEX_COLOR.match(color) is None:
        message = f"not an opaque hex colour: {color!r}"
        raise ValueError(message)
    digits = color[1:]
    if len(digits) == _SHORT_HEX:
        digits = "".join(char * 2 for char in digits)
    red, green, blue = (int(digits[index : index + 2], 16) for index in range(0, _LONG_HEX, 2))
    return red, green, blue


def luminance(color: str) -> float:
    linear = [
        channel / 255 / 12.92 if channel / 255 <= _SRGB_LINEAR_THRESHOLD else ((channel / 255 + 0.055) / 1.055) ** 2.4
        for channel in to_rgb(color)
    ]
    return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))


def contrast(foreground: str, background: str) -> float:
    low, high = sorted((luminance(foreground), luminance(background)))
    return (high + 0.05) / (low + 0.05)
