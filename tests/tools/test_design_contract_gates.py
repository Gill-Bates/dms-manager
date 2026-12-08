#!/usr/bin/env python3
#
# tests/tools/test_design_contract_gates.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""tools/check_design_contract.py and its CSS reader: inputs and motion guard may not pass unproven."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import check_design_contract as gate
import pytest
from design_contract_css import parse_css


def _motion(css: str) -> list[str]:
    sheet = gate.Sheet("app/static/css/page.css", "page", parse_css(css))
    return [finding.rule for finding in gate.check_responsive_and_motion(SimpleNamespace(sheets=[sheet]))]


@pytest.mark.parametrize(
    ("css", "expected"),
    [
        (".a { transition: opacity 1s; }", ["DMS-MOTION-001"]),
        (
            ".a { transition: opacity 1s; }\n@media (prefers-reduced-motion: reduce) { .b { transition: none; } }",
            [],
        ),
        (
            ".a { animation: spin 1s; }\n@media (prefers-reduced-motion: reduce) { .b { color: red; } }",
            ["DMS-MOTION-001"],
        ),
        ("@media (prefers-reduced-motion: no-preference) { .a { transition: opacity 1s; } }", []),
    ],
    ids=["unguarded", "reduce-rule-sets-motion", "reduce-rule-without-motion", "opt-in-query"],
)
def test_motion_guard_needs_a_reduce_rule_that_sets_motion(css: str, expected: list[str]) -> None:
    """DMS-MOTION-001 is partial: a reduce rule on an unrelated selector still passes (partial rule)."""
    assert _motion(css) == expected


@pytest.mark.parametrize(
    ("links", "expected"),
    [
        (("tokens.css", "components.css"), []),
        (("components.css", "tokens.css"), ["tokens.css must be linked before components.css"]),
        (("components.css",), ["tokens.css is not linked in base.html"]),
        (("tokens.css",), ["components.css is not linked in base.html"]),
        ((), ["tokens.css is not linked in base.html", "components.css is not linked in base.html"]),
    ],
    ids=["ordered", "wrong-order", "tokens-missing", "components-missing", "both-missing"],
)
def test_base_template_links_tokens_before_components(links: tuple[str, ...], expected: list[str]) -> None:
    base = "".join(f'<link rel="stylesheet" href="/static/css/{name}">' for name in links)
    project = SimpleNamespace(templates={"app/templates/base.html": base})
    found = gate.check_templates(project)
    assert [(item.rule, item.message) for item in found] == [("DMS-CASC-001", text) for text in expected]


def test_comment_markers_inside_strings_stay_part_of_the_value() -> None:
    blocks = parse_css('.a::before { content: "/* literal */"; color: red; } /* real */ .b { margin: 0; }')
    assert [(block.selector, [decl.name for decl in block.decls]) for block in blocks] == [
        (".a::before", ["content", "color"]),
        (".b", ["margin"]),
    ]
    assert blocks[0].decls[0].value == '"/* literal */"'


def test_missing_template_and_script_inputs_are_reported(tmp_path: Path) -> None:
    (tmp_path / "DESIGN.md").write_text("# Design\n", encoding="utf-8")
    (tmp_path / "app/static/css").mkdir(parents=True)
    (tmp_path / "app/static/css/tokens.css").write_text(":root { --a: 1; }\n", encoding="utf-8")
    project, problems = gate.load_project(tmp_path)
    assert project is not None
    assert {(item.rule, item.path) for item in problems} == {
        ("GATE-INPUT", "app/templates/base.html"),
        ("GATE-INPUT", "app/static/js"),
    }
