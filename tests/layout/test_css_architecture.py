#!/usr/bin/env python3
#
# tests/layout/test_css_architecture.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Responsibilities of the central stylesheets, checked on the parsed cascade and not on file positions."""

from __future__ import annotations

import re

from design_contract_css import Block
from layout_css import central_blocks, declared, in_layer, own_blocks, selector_members

_SINGLE_SIMPLE_SELECTOR = re.compile(r"^(?:\.[\w-]+|\[[^\]]+\])$")
_OUTLINE_REMOVED = re.compile(r"^(?:none|0|0px)$", re.IGNORECASE)
_PIXELS = re.compile(r"(\d+(?:\.\d+)?)px")
_MIN_FOCUS_OUTLINE_PX = 3.0


def _last(properties: dict[str, list], name: str) -> str:
    assert name in properties, f"{name} is not declared"
    return properties[name][-1].value


def test_hidden_attribute_hides_and_wins_over_equal_specificity_component_rules() -> None:
    blocks = central_blocks()
    hidden = [(index, block) for index, (_, block) in enumerate(blocks) if "[hidden]" in selector_members(block)]
    assert hidden, "no [hidden] rule in the central stylesheets"
    for _, block in hidden:
        assert not block.context, f"[hidden] at line {block.line} is conditional or layered"
        assert {decl.value for decl in block.decls if decl.name == "display"} == {"none"}
    # A single class has the specificity of [hidden], so only the later rule wins; position is judged in the cascade.
    position = max(index for index, _ in hidden)
    defeating = [
        (name, block.line, member)
        for index, (name, block) in enumerate(blocks)
        if index > position
        for member in selector_members(block)
        if _SINGLE_SIMPLE_SELECTOR.match(member)
        and any(decl.name == "display" and decl.value != "none" for decl in block.decls)
    ]
    assert not defeating, defeating


def test_no_stylesheet_gives_the_bare_hidden_selector_another_display() -> None:
    offenders = [
        (name, block.line)
        for name, block in own_blocks()
        if "[hidden]" in selector_members(block)
        for decl in block.decls
        if decl.name == "display" and decl.value != "none"
    ]
    assert not offenders, offenders


def _focus_ring_blocks(blocks: list[tuple[str, Block]]) -> list[tuple[str, Block, str]]:
    return [
        (name, block, member)
        for name, block in blocks
        if not any("forced-colors" in prelude for prelude, _ in block.context)
        for member in selector_members(block)
        if ":focus-visible" in member
    ]


def test_shared_focus_ring_exists_in_the_central_cascade() -> None:
    ring = [
        (member, decl.value)
        for _, block, member in _focus_ring_blocks(central_blocks())
        for decl in block.decls
        if decl.name == "outline" and "var(--color-focus)" in decl.value
    ]
    assert any(".app-sidebar" not in member for member, _ in ring)
    assert all(
        _PIXELS.search(value) and float(_PIXELS.search(value).group(1)) >= _MIN_FOCUS_OUTLINE_PX for _, value in ring
    )


def test_sidebar_focus_ring_uses_the_sidebar_token() -> None:
    sidebar = [
        decl.value
        for _, block, member in _focus_ring_blocks(central_blocks())
        if ".app-sidebar" in member
        for decl in block.decls
        if decl.name.startswith("outline")
    ]
    assert any("var(--color-focus-sidebar)" in value for value in sidebar), sidebar


def test_no_stylesheet_removes_or_weakens_the_focus_indicator() -> None:
    offenders = []
    for name, block, member in _focus_ring_blocks(own_blocks()):
        for decl in block.decls:
            if (decl.name, decl.value) in {("outline-style", "none"), ("outline-width", "0")}:
                offenders.append((name, block.line, member, decl.name))
            if decl.name == "outline":
                width = _PIXELS.search(decl.value)
                removed = _OUTLINE_REMOVED.match(decl.value.strip()) is not None
                if removed or (width and float(width.group(1)) < _MIN_FOCUS_OUTLINE_PX):
                    offenders.append((name, block.line, member, decl.value))
    assert not offenders, offenders


def test_disabled_controls_use_the_disabled_tokens_and_no_opacity() -> None:
    blocks = central_blocks()
    for selector in (".ui-button:disabled", ".ui-input:disabled", ".ui-segmented-option:disabled"):
        properties = declared(blocks, selector)
        assert _last(properties, "background") == "var(--color-disabled-bg)", selector
        assert _last(properties, "color") == "var(--color-disabled-fg)", selector
        assert "opacity" not in properties, selector


def test_behaviour_rules_of_the_central_stylesheets_stay_unlayered() -> None:
    # Layered rules lose to the unlayered Bootstrap rules (DMS-CASC-003), so behaviour rules stay unlayered.
    layered = [
        (name, block.line, member)
        for name, block in central_blocks()
        if in_layer(block)
        for member in selector_members(block)
        if member == "[hidden]" or ":focus-visible" in member or ":disabled" in member
    ]
    assert not layered, layered
