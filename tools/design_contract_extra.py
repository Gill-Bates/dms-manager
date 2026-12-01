#!/usr/bin/env python3
#
# tools/design_contract_extra.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Statically decidable rules of the viewport, scroll, stacking and chart sections of DESIGN.md.

Each check takes the loaded project (duck-typed: ``sheets``, ``templates``, ``scripts``, ``tokens``) and returns
``(rule ID, path, line, message)`` tuples; check_design_contract.py wraps them into findings.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Any

Hit = tuple[str, str, int, str]
Z_SCALE = ("--z-raised", "--z-dropdown", "--z-sticky", "--z-skip-link")
_VH_LENGTH = re.compile(r"\d(?:\.\d+)?vh\b|\.\d+vh\b")
_DVH_LENGTH = re.compile(r"\d(?:\.\d+)?dvh\b|\.\d+dvh\b")
_VIEWPORT_FIT = re.compile(r"viewport-fit\s*=\s*(?:cover|contain)", re.IGNORECASE)
_VIEWPORT_META = re.compile(r"<meta[^>]+name=[\"']viewport[\"'][^>]*>", re.IGNORECASE)
_RAW_COLOUR = re.compile(r"(?<![\w&])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![\w-])|\b(?:rgba?|hsla?)\(")
_SCROLLING = frozenset({"auto", "scroll"})


def _decls(project: Any):
    for sheet in project.sheets:
        for block in sheet.blocks:
            yield sheet, block


def check_z_scale(project: Any) -> list[Hit]:
    """DMS-ELEV-004: the four z-index tokens exist in tokens.css and rise in the named order."""
    if project.tokens is None:
        return []
    values: dict[str, tuple[int | None, int]] = {}
    for block in project.tokens.blocks:
        for decl in block.decls:
            if decl.name.startswith("--z-"):
                text = decl.value.strip()
                values[decl.name] = (int(text) if re.fullmatch(r"-?\d+", text) else None, decl.line)
    path = project.tokens.path
    hits: list[Hit] = []
    for name in Z_SCALE:
        if name not in values:
            hits.append(("DMS-ELEV-004", path, 1, f"{name} is named by DESIGN.md but defined nowhere"))
        elif values[name][0] is None:
            hits.append(("DMS-ELEV-004", path, values[name][1], f"{name} must be an integer to take part in the scale"))
    ordered = [(name, values[name]) for name in Z_SCALE if name in values and values[name][0] is not None]
    hits.extend(
        ("DMS-ELEV-004", path, later[1][1], f"{later[0]} must be above {earlier[0]}")
        for earlier, later in pairwise(ordered)
        if later[1][0] <= earlier[1][0]
    )
    top = values.get("--z-skip-link", (None, 1))[0]
    hits.extend(
        ("DMS-ELEV-004", path, line, f"{name} is not below --z-skip-link, the focused skip link must be on top")
        for name, (value, line) in values.items()
        if name != "--z-skip-link" and top is not None and value is not None and value >= top
    )
    return hits


def check_viewport_units(project: Any) -> list[Hit]:
    """DMS-VP-001: a vh length is allowed only as the fallback before a dvh declaration of the same property."""
    hits: list[Hit] = []
    for sheet, block in _decls(project):
        for index, decl in enumerate(block.decls):
            if not _VH_LENGTH.search(decl.value):
                continue
            later = block.decls[index + 1 :]
            if not any(item.name == decl.name and _DVH_LENGTH.search(item.value) for item in later):
                hits.append(
                    (
                        "DMS-VP-001",
                        sheet.path,
                        decl.line,
                        f"{decl.name}: {decl.value} uses vh without a later dvh declaration of the same property",
                    )
                )
    return hits


def check_viewport_meta(project: Any) -> list[Hit]:
    """DMS-VP-002: default viewport-fit; env(safe-area-inset-*) only as an additive term."""
    hits: list[Hit] = []
    found = False
    for path, text in project.templates.items():
        for match in _VIEWPORT_META.finditer(text):
            found = True
            if _VIEWPORT_FIT.search(match.group()):
                line = text.count("\n", 0, match.start()) + 1
                hits.append(("DMS-VP-002", path, line, "viewport meta sets viewport-fit; the default stays"))
    if project.templates and not found:
        hits.append(("DMS-VP-002", "app/templates", 1, "no viewport meta tag found"))
    for sheet, block in _decls(project):
        for decl in block.decls:
            if "env(" in decl.value and "safe-area-inset" in decl.value:
                additive = decl.name.startswith("padding") or re.search(r"\b(?:max|calc)\(", decl.value)
                if not additive:
                    hits.append(
                        (
                            "DMS-VP-002",
                            sheet.path,
                            decl.line,
                            f"{decl.name}: env(safe-area-inset-*) must be an additive term in max(), calc() or padding",
                        )
                    )
    return hits


def check_overscroll(project: Any) -> list[Hit]:
    """DMS-SCROLL-003: a scrolling region sets overscroll-behavior: contain for its scrolling axis."""
    hits: list[Hit] = []
    for sheet, block in _decls(project):
        axes: dict[str, str] = {}
        for decl in block.decls:
            parts = decl.value.split()
            if decl.name == "overflow" and parts:
                axes["x"], axes["y"] = parts[0], parts[-1]
            elif decl.name in {"overflow-x", "overflow-y"}:
                axes[decl.name[-1]] = decl.value.strip()
        contained = {
            "x": any(
                d.name in {"overscroll-behavior", "overscroll-behavior-x"} and "contain" in d.value for d in block.decls
            ),
            "y": any(
                d.name in {"overscroll-behavior", "overscroll-behavior-y"} and "contain" in d.value for d in block.decls
            ),
        }
        for axis, value in axes.items():
            if value in _SCROLLING and not contained[axis]:
                line = next((d.line for d in block.decls if d.name.startswith("overflow")), block.line)
                hits.append(
                    (
                        "DMS-SCROLL-003",
                        sheet.path,
                        line,
                        f"{block.selector.strip()[:60]} scrolls on the {axis} axis without overscroll contain",
                    )
                )
    return hits


def check_chart_colours(project: Any) -> list[Hit]:
    """DMS-CHART-005: chart scripts hold no raw colour value."""
    hits: list[Hit] = []
    for path, text in project.scripts.items():
        if "chart" not in path.rsplit("/", 1)[-1]:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if _RAW_COLOUR.search(line):
                hits.append(("DMS-CHART-005", path, number, f"raw colour value in a chart script: {line.strip()[:60]}"))
    return hits


EXTRA_CHECKS = (check_z_scale, check_viewport_units, check_viewport_meta, check_overscroll, check_chart_colours)
