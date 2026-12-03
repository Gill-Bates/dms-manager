#!/usr/bin/env python3
#
# tests/layout/test_scroll_and_pinned.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Static checks of the scroll and viewport rules: DMS-SCROLL-006, -008, -009, -010, DMS-VP-006 and DMS-EXC-006.

The scroll-region and pinned-element registries are read from DESIGN.md, so a new region or pinned
element fails here until its row exists (DMS-CHG-001).
"""

from __future__ import annotations

import re

import check_design_contract as gate
import pytest
from design_contract_css import Block, parse_css, split_top
from layout_css import CSS, ROOT, own_blocks, stylesheet

DESIGN = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
_CLASS = re.compile(r"\.[A-Za-z][\w-]*")
_SCROLLING = ("auto", "scroll")
_NEAREST = re.compile(r"""block\s*:\s*["']nearest["']""")
# A selector part that cannot be a region of its own: pseudo-elements and the document roots.
EXCEPTION_CELLS = 7
_ROOTS = {"html", "body", ":root"}


def _between(start: str, end: str) -> str:
    first = DESIGN.index(start)
    return DESIGN[first : DESIGN.index(end, first)]


def _registry_classes(start: str, end: str) -> set[str]:
    return set(_CLASS.findall(_between(start, end)))


def _declaring(
    blocks: list[tuple[str, Block]], prop_names: set[str], values: set[str]
) -> list[tuple[str, str, int, str]]:
    found = []
    for name, block in blocks:
        if "@keyframes" in str(block.context) or "forced-colors" in str(block.context):
            continue
        found.extend(
            (name, block.selector, block.line, decl.name)
            for decl in block.decls
            if decl.name in prop_names and decl.value.strip().split()[0] in values
        )
    return found


def _fixture_blocks(css: str) -> list[tuple[str, Block]]:
    return [("fixture.css", block) for block in parse_css(css)]


def _scroll_region_problems(blocks: list[tuple[str, Block]], registered: set[str]) -> list[str]:
    problems = []
    for name, selector, line, prop in _declaring(blocks, {"overflow", "overflow-x", "overflow-y"}, set(_SCROLLING)):
        for member in split_top(selector, ","):
            classes = _CLASS.findall(member)
            if not classes and not {part for part in re.split(r"[\s>+~]+", member) if part} <= _ROOTS | {"main", "nav"}:
                problems.append(f"{name}:{line} {member} ({prop}) names no class of the registry")
            elif classes and not set(classes) & registered:
                problems.append(f"{name}:{line} {member} ({prop}) has no row in the DMS-SCROLL-006 registry")
    return problems


def _pinned_problems(blocks: list[tuple[str, Block]], registered: set[str]) -> list[str]:
    problems = []
    for name, selector, line, prop in _declaring(blocks, {"position"}, {"fixed", "sticky"}):
        problems.extend(
            f"{name}:{line} {member} ({prop}) has no row in the DMS-VP-006 registry"
            for member in split_top(selector, ",")
            if not set(_CLASS.findall(member)) & registered
        )
    return problems


def _scroll_into_view_problems(sources: dict[str, str]) -> list[str]:
    problems = []
    for name, text in sources.items():
        problems.extend(
            f'{name}:{text.count(chr(10), 0, match.start()) + 1} scrollIntoView without block: "nearest"'
            for match in re.finditer(r"scrollIntoView\s*\(([^)]*)\)", text)
            if not _NEAREST.search(match.group(1))
        )
    return problems


def _overscroll_problems(blocks: list[Block]) -> list[str]:
    contained = {
        selector
        for block in blocks
        for selector in split_top(block.selector, ",")
        if any(decl.name == "overscroll-behavior-y" and decl.value.strip() == "contain" for decl in block.decls)
    }
    return [
        f"{owner} lacks overscroll-behavior-y: contain"
        for owner in (".page-content", ".app-shell")
        if not any(owner in selector for selector in contained)
    ]


def test_every_scroll_region_in_the_css_has_a_row_in_the_registry() -> None:
    """DMS-SCROLL-006: a selector that scrolls names only classes of the registry table."""
    registered = _registry_classes("**DMS-SCROLL-006**", "**DMS-SCROLL-007**")
    assert _scroll_region_problems(own_blocks(), registered) == []


def test_scroll_region_check_fails_on_a_region_without_a_registry_row() -> None:
    """DMS-SCROLL-006 negative fixture: the clean tree passes above, an unregistered region fails here."""
    registered = _registry_classes("**DMS-SCROLL-006**", "**DMS-SCROLL-007**")
    problems = _scroll_region_problems(_fixture_blocks(".not-in-the-registry{overflow-y:auto}"), registered)
    assert problems == ["fixture.css:1 .not-in-the-registry (overflow-y) has no row in the DMS-SCROLL-006 registry"]


def test_every_pinned_element_in_the_css_has_a_row_in_the_registry() -> None:
    """DMS-VP-006: a fixed or sticky selector names a class of the pinned-element registry."""
    registered = _registry_classes("**DMS-VP-006**", "## 5 ")
    assert _pinned_problems(own_blocks(), registered) == []


def test_pinned_element_check_fails_on_an_element_without_a_registry_row() -> None:
    """DMS-VP-006 negative fixture: the clean tree passes above, an unregistered pinned element fails here."""
    registered = _registry_classes("**DMS-VP-006**", "## 5 ")
    problems = _pinned_problems(_fixture_blocks(".not-in-the-registry{position:sticky;top:0}"), registered)
    assert problems == ["fixture.css:1 .not-in-the-registry (position) has no row in the DMS-VP-006 registry"]


def test_programmatic_scrolling_uses_block_nearest() -> None:
    """DMS-SCROLL-008: every scrollIntoView call passes block: "nearest"."""
    sources = {path.name: path.read_text(encoding="utf-8") for path in sorted((ROOT / "app/static/js").glob("*.js"))}
    assert _scroll_into_view_problems(sources) == []


@pytest.mark.parametrize(
    "call", ["el.scrollIntoView()", "el.scrollIntoView(true)", 'el.scrollIntoView({block: "center"})']
)
def test_scroll_into_view_check_fails_without_block_nearest(call: str) -> None:
    """DMS-SCROLL-008 negative fixture: a call without block: "nearest" fails; the compliant call passes."""
    assert _scroll_into_view_problems({"fixture.js": f"{call};"}) == [
        'fixture.js:1 scrollIntoView without block: "nearest"'
    ]
    assert _scroll_into_view_problems({"fixture.js": 'el.scrollIntoView({block: "nearest"});'}) == []


def test_both_page_owners_contain_overscroll() -> None:
    """DMS-SCROLL-009: main.page-content and .app-shell set overscroll-behavior-y: contain. The iOS check is manual."""
    assert _overscroll_problems(stylesheet("layout.css")) == []


@pytest.mark.parametrize(
    ("css", "lacking"),
    [
        (".page-content{overscroll-behavior-y:contain}", ".app-shell"),
        (".app-shell{overscroll-behavior-y:contain}.page-content{overscroll-behavior-y:auto}", ".page-content"),
    ],
)
def test_overscroll_check_fails_when_a_page_owner_does_not_contain(css: str, lacking: str) -> None:
    """DMS-SCROLL-009 negative fixture: an owner without overscroll-behavior-y: contain fails."""
    assert _overscroll_problems(parse_css(css)) == [f"{lacking} lacks overscroll-behavior-y: contain"]


def test_the_scroll_lock_is_declarative_and_defined_once() -> None:
    """DMS-SCROLL-010: dialog:modal locks html in base.css and both owners in layout.css; no script pins the body."""

    def locks(sheet: str, needle: str) -> bool:
        return any(
            "dialog:modal" in block.selector
            and needle in block.selector
            and any(decl.name == "overflow" and decl.value.strip() == "hidden" for decl in block.decls)
            for block in stylesheet(sheet)
        )

    assert locks("base.css", "html")
    assert locks("layout.css", ".page-content")
    assert locks("layout.css", ".app-shell")
    for path in (CSS.parent / "js").glob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""body\.style\.position|style\.position\s*=\s*["']fixed""", text), path.name


def test_every_exception_row_carries_an_expiry() -> None:
    """DMS-EXC-006: the Expiry cell of each exception row is filled."""
    rows = [cells for _, cells in gate.Design(DESIGN).table_rows("9") if cells[0].startswith("DMS-EX-")]
    assert rows, "no exception row found"
    empty = [
        cells[0] for cells in rows if len(cells) < EXCEPTION_CELLS or cells[EXCEPTION_CELLS - 1] in {"", "-", "n/a"}
    ]
    assert empty == []


@pytest.mark.parametrize("prop", ["overflow", "position"])
def test_the_scan_finds_declarations(prop: str) -> None:
    """The scans above must see declarations, or an empty result would pass for the wrong reason."""
    assert _declaring(own_blocks(), {prop}, {"auto", "fixed", "sticky", "hidden"})
