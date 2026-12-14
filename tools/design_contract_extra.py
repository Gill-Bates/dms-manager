#!/usr/bin/env python3
#
# tools/design_contract_extra.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Statically decidable rules of the viewport, scroll, stacking, chart and exception sections of DESIGN.md.

Each check takes the loaded project (duck-typed: ``sheets``, ``templates``, ``scripts``, ``tokens``) and returns
``(rule ID, path, line, message)`` tuples; check_design_contract.py wraps them into findings.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from itertools import pairwise
from typing import Any

Hit = tuple[str, str, int, str]
Z_SCALE = ("--z-raised", "--z-dropdown", "--z-sticky", "--z-toast", "--z-skip-link")
_VH_LENGTH = re.compile(r"\d(?:\.\d+)?vh\b|\.\d+vh\b")
_DVH_LENGTH = re.compile(r"\d(?:\.\d+)?dvh\b|\.\d+dvh\b")
_VIEWPORT_FIT = re.compile(r"viewport-fit\s*=\s*(?:cover|contain)", re.IGNORECASE)
_VIEWPORT_META = re.compile(r"<meta[^>]+name=[\"']viewport[\"'][^>]*>", re.IGNORECASE)
_RAW_COLOUR = re.compile(r"(?<![\w&])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![\w-])|\b(?:rgba?|hsla?)\(")
_SCROLLING = frozenset({"auto", "scroll"})
_EXCEPTION_ROW = re.compile(r"DMS-EX-\d{3}")
_EXCEPTION_CELLS = (("check", 4), ("agreement", 5), ("expiry", 6))
_EMPTY_CELLS = frozenset({"", "-", "n/a", "none", "tbd", "pending"})
_EXPIRY_INDEX = 6
_ISO_DATE = re.compile(r"(?<![\d-])\d{4}-\d{2}-\d{2}(?![\d-])")
_CSS_COMMENT = re.compile(r"/\*(.*?)\*/", re.DOTALL)
STYLELINT_CONFIG = "tools/stylelint.config.mjs"
# Only the two colour-literal rules, only for tokens.css, define DMS-TOK-001; anything wider needs a DMS-EX row.
_TOKEN_OWNER_FILES = re.compile(r"files\s*:\s*\[\s*[\"']tokens\.css[\"']\s*\]")
_RELAXES = re.compile(r":\s*(?:null|false)\b")
_RELAXED_RULE = re.compile(r"[\"']([^\"']+)[\"']\s*:\s*(?:null|false)\b")
_TOKEN_OWNER_RULES = frozenset({"color-no-hex", "color-named"})


def _blocks(project: Any) -> Iterator[tuple[Any, Any]]:
    for sheet in project.sheets:
        for block in sheet.blocks:
            yield sheet, block


def check_z_scale(project: Any) -> list[Hit]:
    """DMS-ELEV-004: the five z-index tokens exist in tokens.css and rise in the named order."""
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
    for sheet, block in _blocks(project):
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
    for sheet, block in _blocks(project):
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


def _overscroll_axes(decls: Any) -> dict[str, str]:
    """Per-axis overscroll-behavior after the one- and two-value shorthand and the longhands, in cascade order."""
    state = {"x": "auto", "y": "auto"}
    for decl in decls:
        parts = decl.value.replace("!important", "").split()
        if decl.name == "overscroll-behavior":
            if len(parts) == 1:
                state["x"] = state["y"] = parts[0]
            elif len(parts) == len(state):
                state["x"], state["y"] = parts
            else:
                state["x"] = state["y"] = "invalid"
        elif decl.name in {"overscroll-behavior-x", "overscroll-behavior-y"}:
            state[decl.name[-1]] = parts[0] if len(parts) == 1 else "invalid"
    return state


def check_overscroll(project: Any) -> list[Hit]:
    """DMS-SCROLL-003: a scrolling region sets overscroll-behavior: contain for its scrolling axis."""
    hits: list[Hit] = []
    for sheet, block in _blocks(project):
        axes: dict[str, str] = {}
        for decl in block.decls:
            parts = decl.value.split()
            if decl.name == "overflow" and parts:
                axes["x"], axes["y"] = parts[0], parts[-1]
            elif decl.name in {"overflow-x", "overflow-y"}:
                axes[decl.name[-1]] = decl.value.strip()
        overscroll = _overscroll_axes(block.decls)
        for axis, value in axes.items():
            if value in _SCROLLING and overscroll[axis] != "contain":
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


def check_exception_rows(project: Any) -> list[Hit]:
    """DMS-EXC-001: every exception row names its check, its agreement and its expiry."""
    return [
        ("DMS-EXC-001", "DESIGN.md", line, f"{cells[0]} has no {name} (a row without it is invalid)")
        for line, cells in project.design.table_rows("9")
        if _EXCEPTION_ROW.fullmatch(cells[0])
        for name, index in _EXCEPTION_CELLS
        if index >= len(cells) or cells[index].lower() in _EMPTY_CELLS
    ]


def _exception_ids(project: Any) -> set[str]:
    return {cells[0] for _, cells in project.design.table_rows("9") if _EXCEPTION_ROW.fullmatch(cells[0])}


def _names_exception(text: str, known: set[str]) -> str | None:
    """None when ``text`` names a known DMS-EX row, else the problem."""
    named = _EXCEPTION_ROW.findall(text)
    if not named:
        return "names no DMS-EX-<nnn> row"
    unknown = [name for name in named if name not in known]
    return f"names {unknown[0]}, which has no row in DESIGN.md section 9" if unknown else None


def _override_entries(config: str) -> list[tuple[int, str]]:
    """Line and text of each object in the ``overrides`` array of a Stylelint config."""
    match = re.search(r"\boverrides\s*:\s*\[", config)
    if match is None:
        return []
    entries: list[tuple[int, str]] = []
    depth, start, index, end = 0, 0, match.end(), len(config)
    while index < end:
        char = config[index]
        if config.startswith("//", index):
            index = config.find("\n", index) if "\n" in config[index:] else end
            continue
        if char in "\"'":
            index = config.find(char, index + 1)
            if index < 0:
                break
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                lines = config[:start].split("\n")[:-1]
                lead = []
                for text in reversed(lines):
                    if not text.strip().startswith("//"):
                        break
                    lead.append(text)
                entries.append((len(lines) + 1, "\n".join([*reversed(lead), config[start : index + 1]])))
        elif char == "]" and depth == 0:
            break
        index += 1
    return entries


def _is_token_colour_override(entry: str) -> bool:
    """True for the DMS-TOK-001 override: only tokens.css, relaxing only the two colour-literal rules."""
    code = "\n".join(line for line in entry.split("\n") if not line.strip().startswith("//"))
    relaxed = set(_RELAXED_RULE.findall(code))
    return bool(_TOKEN_OWNER_FILES.search(code)) and bool(relaxed) and relaxed <= _TOKEN_OWNER_RULES


def check_suppressions(project: Any) -> list[Hit]:
    """DMS-EXC-005: a Stylelint suppression or a relaxing config override names the DMS-EX row it stands for."""
    known = _exception_ids(project)
    hits: list[Hit] = []
    for path, text in project.css_texts.items():
        for match in _CSS_COMMENT.finditer(text):
            if "stylelint-disable" not in match.group(1):
                continue
            if (problem := _names_exception(match.group(1), known)) is not None:
                line = text.count("\n", 0, match.start()) + 1
                hits.append(("DMS-EXC-005", path, line, f"stylelint-disable comment {problem}"))
    config = project.stylelint_config
    for line, entry in _override_entries(config or ""):
        if not _RELAXES.search(entry) or _is_token_colour_override(entry):
            continue
        if (problem := _names_exception(entry, known)) is not None:
            hits.append(("DMS-EXC-005", STYLELINT_CONFIG, line, f"config override that relaxes a rule {problem}"))
    return hits


def check_exception_expiry(project: Any) -> list[Hit]:
    """DMS-EXC-006: an ISO date in the expiry cell of an exception row that has passed; conditions stay manual."""
    today = datetime.now(UTC).date()
    hits: list[Hit] = []
    for line, cells in project.design.table_rows("9"):
        if not _EXCEPTION_ROW.fullmatch(cells[0]) or len(cells) <= _EXPIRY_INDEX:
            continue
        for text in _ISO_DATE.findall(cells[_EXPIRY_INDEX]):
            try:
                expired = date.fromisoformat(text) < today
            except ValueError:
                continue
            if expired:
                hits.append(("DMS-EXC-006", "DESIGN.md", line, f"{cells[0]} expired on {text}: remove it or renew it"))
    return hits


def check_table_header_size(project: Any) -> list[Hit]:
    """DMS-TABLE-004: the header cells of .ui-table take their font size from --font-size-label."""
    expected = "var(--font-size-label)"
    declared = False
    hits: list[Hit] = []
    for sheet, block in _blocks(project):
        if ".ui-table th" not in {" ".join(part.split()) for part in block.selector.split(",")}:
            continue
        for decl in block.decls:
            if decl.name == "font-size":
                declared = True
                if decl.value.strip() != expected:
                    hits.append(
                        ("DMS-TABLE-004", sheet.path, decl.line, f".ui-table th sets font-size: {decl.value.strip()}")
                    )
    if not declared:
        hits.append(("DMS-TABLE-004", "app/static/css/components.css", 1, ".ui-table th sets no font-size"))
    return hits


EXTRA_CHECKS = (
    check_z_scale,
    check_viewport_units,
    check_viewport_meta,
    check_overscroll,
    check_chart_colours,
    check_exception_rows,
    check_suppressions,
    check_exception_expiry,
    check_table_header_size,
)
