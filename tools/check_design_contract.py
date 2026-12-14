#!/usr/bin/env python3
#
# tools/check_design_contract.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Static design-contract gate: checks the machine-checkable subset of DESIGN.md without a server.

Stdlib only, no application import, no browser. It reads DESIGN.md, app/static/css, app/templates and
app/static/js below --root. Every finding names the DESIGN.md rule ID, file, line and message.
Exit 0: no finding. Exit 1: findings. Exit 2: the inputs are missing, so nothing could be checked.

Rules are keyed by their DESIGN.md ID. `--list-rules` prints the classification of every rule:
  A  automated: the statically decidable statement is fully checked here
  P  partial: the decidable part is checked here, the rest needs a browser check or human review
  B  browser: decided by the Playwright layers under tests/layout/browser, not by this gate
  M  manual: needs human acceptance (DMS-EVID-001)
  N  not a testable requirement (explanation, process or precedence)
A rule ID in DESIGN.md without a classification, or a classification without a rule, is a finding
(GATE-MAP), so a new rule cannot appear without a decision on how it is checked.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from design_contract_css import NAMED_COLORS, Block, Decl, classes_of, compounds, parse_css, split_top
from design_contract_extra import EXTRA_CHECKS
from design_contract_rules import RULES
from design_contract_status import (
    StatusInputs,
    build_status,
    load_demonstrations,
    open_records,
    render_json,
    render_markdown,
    safe_files,
)

ROOT = Path(__file__).resolve().parents[1]
DEMONSTRATIONS = Path(__file__).with_name("design_contract_demonstrations.json")
STYLELINT_CONFIG = "tools/stylelint.config.mjs"
EXIT_FINDINGS = 1
EXIT_NO_INPUT = 2
MAX_ANNOTATIONS = 10
LIGHT_DARK_OPERANDS = 2
MAX_EXCERPT = 80
MIN_EXCEPTION_CELLS = 5
TEXT_CONTRAST = 4.5
NON_TEXT_CONTRAST = 3.0
PX_PER_REM = 16.0
_SRGB_THRESHOLD = 0.04045
_SHORT_HEX = 3
_LONG_HEX = 6
SHARED_STEMS = frozenset({"tokens", "components", "app", "base", "layout", "utilities"})
SHARED_DIRS = frozenset({"components", "tokens", "base", "shared"})
_COLOR_PROPERTIES = re.compile(
    r"^(?:color|background(?:-color|-image)?|border(?:-[a-z]+)*-color|border(?:-[a-z]+)?|outline(?:-color)?"
    r"|fill|stroke|box-shadow|text-shadow|accent-color|caret-color|text-decoration(?:-color)?|scrollbar-color)$"
)
_COLOR_FUNCTION = re.compile(r"\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(", re.IGNORECASE)
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b")
_URL = re.compile(r"url\([^)]*\)", re.IGNORECASE)
_WORD = re.compile(r"[a-z]+")
_LENGTH = re.compile(r"(?<![\w#.-])[-+]?(?:\d+\.?\d*|\.\d+)(?:px|rem|em|ch|ex|vw|vh|vmin|vmax|pt|cm|mm|in|%)(?!\w)")
_ZERO = re.compile(r"^[-+]?0*\.?0+[a-z%]*$")
_VAR = re.compile(r"var\(\s*(--[\w-]+)")
_SPACING_PROPERTY = re.compile(
    r"^(?:(?:margin|padding)(?:-(?:top|right|bottom|left|inline|block)(?:-(?:start|end))?)?"
    r"|(?:grid-)?(?:row-|column-)?gap)$"
)
_RADIUS_PROPERTY = re.compile(r"^border(?:-(?:top|bottom|start|end)-(?:left|right|start|end))?-radius$")
_KEYWORDS = frozenset({"inherit", "initial", "unset", "revert", "auto", "none", "normal"})
_FONT_KEYWORDS = frozenset({"inherit", "initial", "unset"})
_ALLOWED_SHADOW = re.compile(r"^var\(--shadow-(?:panel|overlay|control|badge)\)$")
_SHARED_CLASS = re.compile(
    r"^(?:ui-[\w-]+|ju-tabs|nav-link|nav-pills|nav-item|panel|table-wrap|chart-panel|form-panel"
    r"|empty-state|key-value|page-heading|tile)$"
)
_TAB_CLASS = re.compile(r"^(?:ju-tabs|nav-link|nav-pills|nav-item)$")
_CONTROL_CLASS = re.compile(r"^(?:ui-button|ui-input|ui-select|ui-textarea|ui-icon-button|ui-segmented|ui-check)")
_APPEARANCE = (
    "color",
    "background",
    "border",
    "outline",
    "box-shadow",
    "font",
    "line-height",
    "letter-spacing",
    "text-transform",
    "text-decoration",
    "padding",
    "opacity",
    "filter",
    "accent-color",
    "fill",
    "stroke",
)
_HEIGHT_PROPERTIES = frozenset({"height", "min-height", "max-height", "block-size", "min-block-size", "max-block-size"})
_CONTAINER_BANNED = _HEIGHT_PROPERTIES | {"font-size"}
_HEIGHT_TOKENS = {
    f"ui-{kind}{suffix}": f"--control-height{token}"
    for kind in ("button", "input", "select")
    for suffix, token in (("", ""), ("-compact", "-compact"), ("-large", "-large"))
}
_CATEGORY_PREFIXES = ("--color-", "--font-", "--space-", "--radius-", "--shadow-", "--z-", "--control-")
_UI_CLASS = re.compile(r"(?<![\w./-])ui-[a-z0-9]+(?:-[a-z0-9]+)*(?![\w-])(?!\.(?:js|css))")
_BAD_VARIANT_NAME = re.compile(r"--|-(?:sm|lg|xs|md|xl)$")
_REQUIRED_TOKEN = re.compile(r"`(--[a-z0-9-]+)`")
_FILE_REFERENCE = re.compile(r"`([\w./-]+/[\w./-]+\.(?:py|mjs|js|css|html|md|yml|toml|sh|json))`")
_RULE_DEFINITION = re.compile(r"^\s*-?\s*\*\*DMS-([A-Z0-9]+-\d{3}[A-Za-z0-9-]*)|^\|\s*DMS-(EX-\d{3}[A-Za-z0-9-]*)\s*\|")
_RULE_ID = re.compile(r"^[A-Z0-9]+-\d{3}$")
_HEADING = re.compile(r"^(#{2,3})\s+(\d+(?:\.\d+)?)\s")
_SIZE_VALUE = re.compile(r"^\s*(\d*\.?\d+)(rem|px)\b")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_PAIRS_TEXT = (
    ("--color-text", "--color-surface"),
    ("--color-text", "--color-canvas"),
    ("--color-text-muted", "--color-surface"),
    ("--color-sidebar-text", "--color-sidebar"),
    ("--color-sidebar-muted", "--color-sidebar"),
    ("--color-sidebar-active-text", "--color-sidebar-active"),
    ("--color-action-primary-fg", "--color-action-primary-bg"),
    ("--color-action-primary-fg", "--color-action-primary-hover-bg"),
    ("--color-success-fg", "--color-success-bg"),
    ("--color-warning-fg", "--color-warning-bg"),
    ("--color-danger-fg", "--color-danger-bg"),
    ("--color-info-fg", "--color-info-bg"),
    ("--color-neutral-fg", "--color-neutral-bg"),
    ("--color-pending-fg", "--color-pending-bg"),
    ("--color-disabled-fg", "--color-disabled-bg"),
)
_PAIRS_UI = (
    ("--color-focus", "--color-surface"),
    ("--color-focus-sidebar", "--color-sidebar"),
    ("--color-border", "--color-surface"),
    ("--color-border-strong", "--color-surface"),
    ("--color-disabled-border", "--color-disabled-bg"),
    ("--color-action-primary-bg", "--color-surface"),
)


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    message: str


@dataclass
class Sheet:
    path: str
    kind: str
    blocks: list[Block]


@dataclass
class Design:
    text: str
    lines: list[str] = field(init=False)

    def __post_init__(self) -> None:
        self.lines = self.text.splitlines()

    def section(self, number: str) -> list[tuple[int, str]]:
        """Numbered lines of the section whose heading starts with ``number``, subsections included."""
        start = level = None
        for index, line in enumerate(self.lines):
            heading = _HEADING.match(line)
            if start is None:
                if heading and heading.group(2) == number:
                    start, level = index, len(heading.group(1))
            elif heading and len(heading.group(1)) <= (level or 0):
                return [(i + 1, self.lines[i]) for i in range(start, index)]
        return [] if start is None else [(i + 1, self.lines[i]) for i in range(start, len(self.lines))]

    def rule_definitions(self) -> list[tuple[str, int]]:
        """Every rule ID definition in source order, duplicates included.

        An exception table row defines its ID only in section 9; the same ID in the rule map is a reference.
        """
        exception_lines = {number for number, _ in self.section("9")}
        found = []
        for number, line in enumerate(self.lines, 1):
            match = _RULE_DEFINITION.match(line)
            if match and (match.group(1) or number in exception_lines):
                found.append((match.group(1) or match.group(2), number))
        return found

    def rule_ids(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for rule, number in self.rule_definitions():
            found.setdefault(rule, number)
        return found

    def table_rows(self, number: str) -> list[tuple[int, list[str]]]:
        rows = []
        for line_number, line in self.section(number):
            stripped = line.strip()
            if stripped.startswith("|") and not re.fullmatch(r"\|[\s:|-]+\|?", stripped):
                rows.append((line_number, [cell.strip() for cell in stripped.strip("|").split("|")]))
        return rows

    def documented_classes(self) -> tuple[set[str], list[re.Pattern[str]]]:
        """ui- class names DESIGN.md names, with the suffixes of a row composed onto its component names."""
        names: set[str] = set()
        patterns: list[re.Pattern[str]] = []
        for line in self.lines:
            ticked = re.findall(r"`([^`]+)`", line)
            explicit = [item for item in ticked if re.fullmatch(r"ui-[a-z0-9-]+\*?", item)]
            suffixes = [item for item in ticked if re.fullmatch(r"-[a-z0-9]+", item)]
            for item in explicit:
                if item.endswith("*"):
                    patterns.append(re.compile(re.escape(item[:-1]) + r"[a-z0-9-]*"))
                else:
                    names.add(item)
                    names.update(item + suffix for suffix in suffixes)
        return names, patterns

    def exceptions(self) -> list[tuple[int, set[str], set[str], list[str]]]:
        """Exception rows of section 9: line, stylesheets, properties (empty = all) and named checks."""
        found = []
        for line_number, cells in self.table_rows("9"):
            if not re.fullmatch(r"DMS-EX-\d{3}", cells[0]) or len(cells) < MIN_EXCEPTION_CELLS:
                continue
            ticked = re.findall(r"`([^`]+)`", cells[2])
            files = {item for item in ticked if item.endswith(".css")}
            checks = re.findall(r"`([^`]+)`", cells[4])
            found.append((line_number, files, {item for item in ticked if item not in files}, checks))
        return found


@dataclass
class Project:
    root: Path
    design: Design
    sheets: list[Sheet]
    templates: dict[str, str]
    scripts: dict[str, str]
    defined: set[str]
    tokens: Sheet | None
    vendor_classes: frozenset[str] = frozenset()
    css_texts: dict[str, str] = field(default_factory=dict)
    stylelint_config: str | None = None


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _kind(path: Path, css_root: Path) -> str:
    parts = path.relative_to(css_root).parts
    if path.stem == "tokens" or "tokens" in parts[:-1]:
        return "tokens"
    if path.stem in SHARED_STEMS or SHARED_DIRS.intersection(parts[:-1]):
        return "shared"
    return "page"


def load_project(root: Path) -> tuple[Project | None, list[Finding]]:
    root = root.resolve()
    problems: list[Finding] = []
    design_path = root / "DESIGN.md"
    css_root = root / "app/static/css"
    if not design_path.is_file():
        return None, [Finding("GATE-INPUT", "DESIGN.md", 1, "DESIGN.md is missing, so there is no contract to check")]
    sheets = []
    css_texts: dict[str, str] = {}
    if not (root / "app/templates/base.html").is_file():
        problems.append(Finding("GATE-INPUT", "app/templates/base.html", 1, "required input is missing"))
    for path in safe_files(css_root, "*.css", root):
        css_texts[_rel(path, root)] = path.read_text(encoding="utf-8", errors="replace")
        try:
            blocks = parse_css(css_texts[_rel(path, root)])
        except ValueError as error:
            problems.append(Finding("GATE-INPUT", _rel(path, root), 1, f"stylesheet cannot be parsed: {error}"))
            continue
        sheets.append(Sheet(_rel(path, root), _kind(path, css_root), blocks))
    if not sheets:
        return None, [Finding("GATE-INPUT", "app/static/css", 1, "no stylesheet found, so nothing could be checked")]
    texts = {
        "templates": {
            _rel(p, root): p.read_text(encoding="utf-8", errors="replace")
            for p in safe_files(root / "app/templates", "*.html", root)
        },
        "scripts": {
            _rel(p, root): p.read_text(encoding="utf-8", errors="replace")
            for p in safe_files(root / "app/static/js", "*.js", root)
        },
    }
    defined = {
        decl.name for sheet in sheets for block in sheet.blocks for decl in block.decls if decl.name.startswith("--")
    }
    vendor_classes: set[str] = set()
    for path in safe_files(root / "app/static/vendor", "*.css", root):
        vendor_text = path.read_text(encoding="utf-8", errors="replace")
        defined.update(re.findall(r"(--[\w-]+)\s*:", vendor_text))
        vendor_classes.update(re.findall(r"\.(ui-[a-z0-9-]+)", vendor_text))
    for text in texts["scripts"].values():
        defined.update(re.findall(r"setProperty\(\s*[\"'](--[\w-]+)", text))
    if not texts["scripts"]:
        problems.append(Finding("GATE-INPUT", "app/static/js", 1, "no script found, so its rules cannot run"))
    tokens = next((sheet for sheet in sheets if sheet.kind == "tokens"), None)
    design = Design(design_path.read_text(encoding="utf-8", errors="replace"))
    documented, patterns = design.documented_classes()
    foreign = frozenset(name for name in vendor_classes if not _documented(name, documented, patterns))
    config = root / STYLELINT_CONFIG
    config_text = config.read_text(encoding="utf-8", errors="replace") if config.is_file() else None
    project = Project(
        root, design, sheets, texts["templates"], texts["scripts"], defined, tokens, foreign, css_texts, config_text
    )
    return project, problems


def _excerpt(value: str) -> str:
    cleaned = _clean(value)
    return cleaned if len(cleaned) <= MAX_EXCERPT else cleaned[:MAX_EXCERPT] + "..."


def _decls(sheet: Sheet):
    for block in sheet.blocks:
        for decl in block.decls:
            yield block, decl


def check_token_references(project: Project) -> list[Finding]:
    found = []
    for sheet in project.sheets:
        for _, decl in _decls(sheet):
            found.extend(
                Finding(
                    "DMS-TOK-004", sheet.path, decl.line, f"{name} is referenced in '{decl.name}' but never defined"
                )
                for name in dict.fromkeys(_VAR.findall(decl.value))
                if name not in project.defined
            )
    return found


def _theme_of(block: Block) -> str:
    context = " ".join(text for text, _ in block.context)
    if "prefers-color-scheme: dark" in context:
        return "dark-media"
    for theme in ("dark", "light"):
        if f'data-theme="{theme}"' in block.selector:
            return f"{theme}-attr"
    return "light"


def _theme_values(project: Project) -> dict[str, dict[str, list[tuple[str, int]]]]:
    themes: dict[str, dict[str, list[tuple[str, int]]]] = {}
    if project.tokens is None:
        return themes
    for block, decl in _decls(project.tokens):
        if decl.name.startswith("--") or decl.name == "color-scheme":
            themes.setdefault(_theme_of(block), {}).setdefault(decl.name, []).append((decl.value, decl.line))
    return themes


def _resolve(name: str, values: dict[str, str]) -> str | None:
    value = values.get(name)
    for _ in range(5):
        match = re.fullmatch(r"var\(\s*(--[\w-]+)\s*\)", value or "")
        if not match:
            break
        value = values.get(match.group(1))
    return value


def _pick(value: str, mode: str | None) -> str:
    """The operand of ``light-dark(a, b)`` that applies to ``mode`` (light: a, dark: b); other values stay."""
    match = re.fullmatch(r"light-dark\((.*)\)", value.strip(), re.DOTALL)
    if mode is None or not match:
        return value
    operands = split_top(match.group(1), ",")
    if len(operands) != LIGHT_DARK_OPERANDS:
        return value
    return operands[0 if mode == "light" else 1].strip()


def _effective(
    themes: dict[str, dict[str, list[tuple[str, int]]]], *layers: str, mode: str | None = None
) -> dict[str, str]:
    merged: dict[str, str] = {}
    for layer in layers:
        merged.update({name: _pick(items[-1][0], mode) for name, items in themes.get(layer, {}).items()})
    return merged


def _to_px(value: str | None) -> float | None:
    match = _SIZE_VALUE.match(value or "")
    if not match:
        return None
    return float(match.group(1)) * (PX_PER_REM if match.group(2) == "rem" else 1.0)


def check_theme_definitions(project: Project) -> list[Finding]:
    if project.tokens is None:
        return [Finding("DMS-TOK-001", "app/static/css", 1, "tokens.css is missing: tokens have no owner")]
    path = project.tokens.path
    themes = _theme_values(project)
    found = []
    for theme, names in themes.items():
        found.extend(
            Finding("DMS-THEME-004", path, items[1][1], f"{name} is defined {len(items)} times for {theme}")
            for name, items in names.items()
            if len(items) > 1
        )
    both = set(themes.get("dark-media", {})) & set(themes.get("dark-attr", {}))
    found.extend(
        Finding(
            "DMS-THEME-004",
            path,
            themes["dark-attr"][name][0][1],
            f"{name} repeats its dark value for media and attribute",
        )
        for name in sorted(both)
    )
    light = _effective(themes, "light", mode="light")
    if light.get("--color-border") and light.get("--color-border") == light.get("--color-border-strong"):
        line = themes["light"]["--color-border-strong"][0][1]
        found.append(Finding("DMS-COLOR-002", path, line, "--color-border-strong has the value of --color-border"))
    for theme, expected in (("light-attr", "light"), ("dark-attr", "dark")):
        value = _effective(themes, theme).get("color-scheme")
        if value != expected:
            found.append(
                Finding("DMS-THEME-006", path, 1, f'[data-theme="{expected}"] must set color-scheme: {expected}')
            )
    return found


def _luminance(color: str) -> float:
    digits = color.lstrip("#")
    if len(digits) == _SHORT_HEX:
        digits = "".join(char * 2 for char in digits)
    channels = [int(digits[index : index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [c / 12.92 if c <= _SRGB_THRESHOLD else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _hex(value: str | None) -> str | None:
    return value if value and re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value) else None


def check_contrast(project: Project) -> list[Finding]:
    if project.tokens is None:
        return []
    themes = _theme_values(project)
    path = project.tokens.path
    found = []
    layers = {"light": ("light",), "dark": ("light", "dark-media", "dark-attr")}
    for theme, layer in layers.items():
        values = _effective(themes, *layer, mode=theme)
        for pairs, minimum in ((_PAIRS_TEXT, TEXT_CONTRAST), (_PAIRS_UI, NON_TEXT_CONTRAST)):
            for first, second in pairs:
                if first not in project.defined or second not in project.defined:
                    continue
                front, back = _hex(_resolve(first, values)), _hex(_resolve(second, values))
                if front is None or back is None:
                    found.append(
                        Finding("DMS-A11Y-001", path, 1, f"{theme}: {first} or {second} is not a hex colour token")
                    )
                    continue
                ratio = contrast(front, back)
                if ratio < minimum:
                    found.append(
                        Finding(
                            "DMS-A11Y-001", path, 1, f"{theme}: {first} on {second} is {ratio:.2f}:1, needs {minimum}:1"
                        )
                    )
    return found


def _required_tokens(design: Design) -> list[tuple[int, str, str | None]]:
    """Tokens DESIGN.md names in section 3 tables with the size it prescribes in 3.2 and 3.4."""
    found: list[tuple[int, str, str | None]] = []
    for number in ("3.2", "3.3", "3.4", "3.5"):
        for line_number, cells in design.table_rows(number):
            tokens = [token for cell in cells for token in _REQUIRED_TOKEN.findall(cell)]
            expected = next((cell for cell in cells[2:] if _SIZE_VALUE.match(cell)), None)
            if number in ("3.2", "3.4") and tokens:
                found.append((line_number, tokens[0], expected))
            else:
                found.extend((line_number, token, None) for token in tokens)
    return found


def _token_rule(token: str) -> str:
    if token.startswith(("--font-size", "--font-weight", "--line-height")):
        return "DMS-TYPE-001"
    if token.startswith("--space"):
        return "DMS-SPACE-001"
    if token.startswith("--radius"):
        return "DMS-SIZE-003"
    return "DMS-SIZE-001" if token.startswith(("--control", "--target")) else "DMS-TOK-001"


def check_token_values(project: Project) -> list[Finding]:
    if project.tokens is None:
        return []
    values = _effective(_theme_values(project), "light", mode="light")
    lines = {name: items[0][1] for name, items in _theme_values(project).get("light", {}).items()}
    path = project.tokens.path
    found = []
    owned = {
        decl.name
        for sheet in project.sheets
        if sheet.kind == "tokens"
        for block in sheet.blocks
        for decl in block.decls
        if decl.name.startswith("--")
    }
    for _, token, expected in _required_tokens(project.design):
        if token not in owned:
            found.append(
                Finding("DMS-TOK-001", path, 1, f"{token} is named by DESIGN.md but not defined in tokens.css")
            )
            continue
        wanted = _to_px(expected)
        actual = _to_px(_resolve(token, values))
        if wanted is not None and actual != wanted:
            found.append(
                Finding(
                    _token_rule(token),
                    path,
                    lines.get(token, 1),
                    f"{token} is {values.get(token)}, DESIGN.md prescribes {expected}",
                )
            )
    spacing = re.findall(r"`(--space-\d)`\s+(\d+)\s*px", "\n".join(text for _, text in project.design.section("3.3")))
    found.extend(
        Finding(
            "DMS-SPACE-001", path, lines.get(token, 1), f"{token} is {values.get(token)}, DESIGN.md prescribes {size}px"
        )
        for token, size in spacing
        if _to_px(_resolve(token, values)) != float(size)
    )
    typography = "\n".join(text for _, text in project.design.section("3.2"))
    found.extend(
        Finding(
            "DMS-TYPE-001",
            path,
            lines.get(token, 1),
            f"{token} is {values.get(token) or 'not defined'}, DESIGN.md prescribes {weight}",
        )
        for token, weight in re.findall(r"`(--font-weight-\w+)`\s+(\d{3})", typography)
        if (_resolve(token, values) or "").strip() != weight
    )
    return found


def _caption_px(design: Design) -> float | None:
    for _, cells in design.table_rows("3.2"):
        if any("`--font-size-caption`" in cell for cell in cells):
            return _to_px(next((cell for cell in cells if _SIZE_VALUE.match(cell)), None))
    return None


def _bad_parts(value: str, *, allow_percent: bool = False) -> bool:
    for part in split_top(value, " "):
        if part == "/" or "var(" in part or part.lower() in _KEYWORDS or _ZERO.match(part):
            continue
        if _LENGTH.search(part) and not (allow_percent and part.endswith("%")):
            return True
    return False


def _color_findings(path: str, decl: Decl) -> list[Finding]:
    value = _URL.sub("", decl.value)
    text = value.lower()
    named = (_COLOR_PROPERTIES.match(decl.name) or "color" in decl.name) and any(
        word in NAMED_COLORS for word in _WORD.findall(re.sub(r"var\([^)]*\)", "", text))
    )
    if _HEX_COLOR.search(value) or _COLOR_FUNCTION.search(value) or named:
        return [
            Finding("DMS-TOK-002", path, decl.line, f"raw colour in '{decl.name}: {_excerpt(decl.value)}', use a token")
        ]
    return []


def _literal_problems(decl: Decl, caption: float | None) -> list[tuple[str, str]]:
    """Rule ID and message per literal that a token must replace in this declaration."""
    name, value = decl.name, decl.value.strip()
    lowered = value.lower()
    where = f"'{name}: {_excerpt(value)}'"
    tokenized = "var(" in value or lowered in _FONT_KEYWORDS
    problems: list[tuple[str, str]] = []
    if name == "font-size" and not (tokenized or lowered == "1em" or _ZERO.match(value)):
        problems.append(("DMS-TYPE-001", f"literal font size {where}, use a --font-size-* token"))
        size = _to_px(value)
        if size is not None and caption is not None and size < caption:
            problems.append(("DMS-TYPE-002", f"{where} is smaller than the caption size"))
    elif name in {"font-weight", "line-height"} and not tokenized:
        problems.append(("DMS-TYPE-001", f"literal {name} {where}, use a token"))
    elif name in {"font-family", "font"} and not tokenized:
        problems.append(("DMS-PRIN-005", f"literal typeface or font shorthand {where}, use --font-sans or --font-mono"))
    elif _SPACING_PROPERTY.match(name) and _bad_parts(value):
        problems.append(("DMS-SPACE-001", f"literal spacing {where}, use a --space-* token or 0"))
    elif _RADIUS_PROPERTY.match(name) and _bad_parts(value):
        problems.append(("DMS-SIZE-003", f"literal radius {where}, use a --radius-* token"))
    elif name == "z-index" and not tokenized and lowered != "auto":
        problems.append(("DMS-ELEV-002", f"literal z-index {where}, use a --z-* token"))
    elif name == "box-shadow" and lowered not in {"none", *_FONT_KEYWORDS} and not _ALLOWED_SHADOW.match(lowered):
        problems.append(("DMS-ELEV-001", f"box-shadow {where} must be none or a --shadow-* elevation token"))
    return problems


def _literal_findings(path: str, decl: Decl, caption: float | None) -> list[Finding]:
    return [Finding(rule, path, decl.line, message) for rule, message in _literal_problems(decl, caption)]


def check_literals(project: Project) -> list[Finding]:
    caption = _caption_px(project.design)
    found = []
    for sheet in project.sheets:
        if sheet.kind == "tokens":
            continue
        for _, decl in _decls(sheet):
            found.extend(_color_findings(sheet.path, decl))
            if not decl.name.startswith("--"):
                found.extend(_literal_findings(sheet.path, decl, caption))
            elif decl.name.startswith(_CATEGORY_PREFIXES):
                found.append(
                    Finding(
                        "DMS-TOK-001", sheet.path, decl.line, f"{decl.name} is a token category owned by tokens.css"
                    )
                )
            elif decl.name.startswith("--bs-") and sheet.kind == "page":
                found.append(
                    Finding(
                        "DMS-COLOR-003", sheet.path, decl.line, f"{decl.name}: pages must not map Bootstrap variables"
                    )
                )
    return found


def check_important(project: Project) -> list[Finding]:
    allowed = project.design.exceptions()
    found = []
    for sheet in project.sheets:
        name = Path(sheet.path).name
        for _, decl in _decls(sheet):
            if not decl.important:
                continue
            if any(name in files and (not props or decl.name in props) for _, files, props, _ in allowed):
                continue
            found.append(
                Finding(
                    "DMS-TOK-007",
                    sheet.path,
                    decl.line,
                    f"'{decl.name}: ... !important' has no exception row in DESIGN.md section 9",
                )
            )
    return found


def _forbidden_for_shared(name: str, controls: list[str]) -> bool:
    if name.startswith(_APPEARANCE) and not name.startswith("border-spacing"):
        return True
    return bool(controls) and name in _HEIGHT_PROPERTIES


def _page_rule(classes: list[str], decl_name: str, vendor: frozenset[str] = frozenset()) -> str | None:
    """Rule ID when a page stylesheet declaration restyles the shared component named by ``classes``."""
    if any(_TAB_CLASS.match(c) for c in classes):
        return "DMS-TAB-001"
    shared = [c for c in classes if _SHARED_CLASS.match(c) and c not in vendor]
    if not shared:
        return None
    controls = [c for c in shared if _CONTROL_CLASS.match(c)]
    if not _forbidden_for_shared(decl_name, controls):
        return None
    return "DMS-MODAL-004" if any(c.startswith("ui-modal") for c in shared) else "DMS-PAGE-002"


def check_page_stylesheets(project: Project) -> list[Finding]:
    found = []
    for sheet in (s for s in project.sheets if s.kind == "page"):
        for block in sheet.blocks:
            subjects = [chain[-1] for chain in compounds(block.selector) if chain]
            for decl in block.decls:
                found.extend(_page_declaration(sheet.path, block, decl, subjects, project.vendor_classes))
    return found


def _heading_or_eyebrow(subjects: list[str]) -> bool:
    """Heading elements and classes, and eyebrow text other than the named ui-eyebrow variant."""
    for subject in subjects:
        if re.match(r"h[1-6]\b", subject.strip()):
            return True
        names = classes_of(subject)
        if any(re.search(r"(?:^|-)(?:heading|title)$", name) for name in names):
            return True
        if any("eyebrow" in name and name != "ui-eyebrow" for name in names):
            return True
    return False


def _page_declaration(
    path: str, block: Block, decl: Decl, subjects: list[str], vendor: frozenset[str]
) -> list[Finding]:
    found = []
    for subject in subjects:
        rule = _page_rule(classes_of(subject), decl.name, vendor)
        if rule:
            found.append(
                Finding(rule, path, decl.line, f"page rule '{subject} {{ {decl.name} }}' restyles a shared component")
            )
    if decl.name in {"letter-spacing", "text-transform"} and _heading_or_eyebrow(subjects):
        found.append(
            Finding(
                "DMS-TYPE-005",
                path,
                decl.line,
                f"page stylesheet sets {decl.name} on a heading or eyebrow (selector {_excerpt(block.selector)})",
            )
        )
    focus = re.search(r":focus(?!-within)", block.selector) is not None and decl.name.startswith(
        ("outline", "box-shadow", "border", "background", "color")
    )
    if focus or (decl.name == "outline" and decl.value.strip().lower() in {"none", "0"}):
        found.append(Finding("DMS-FOCUS-001", path, decl.line, "page stylesheet defines or removes a focus style"))
    return found


def check_control_geometry(project: Project) -> list[Finding]:
    found = []
    for sheet in project.sheets:
        for block in sheet.blocks:
            coarse = any("pointer: coarse" in text for text, _ in block.context)
            for chain in (c for c in compounds(block.selector) if c):
                sized = [c for c in classes_of(chain[-1]) if c in _HEIGHT_TOKENS]
                if sized:
                    found.extend(_geometry(sheet.path, block, chain, max(sized, key=len), coarse))
    return found


def _geometry(path: str, block: Block, chain: list[str], size_class: str, coarse: bool) -> list[Finding]:
    found = []
    expected = {f"var({_HEIGHT_TOKENS[size_class]})"} | ({"var(--target-min)"} if coarse else set())
    for decl in block.decls:
        if len(chain) > 1 and (decl.name in _CONTAINER_BANNED or decl.name.startswith("padding")):
            rule = "DMS-BTN-003" if any("ui-table" in c or c == "td" for c in chain[:-1]) else "DMS-FORM-002"
            found.append(
                Finding(
                    rule,
                    path,
                    decl.line,
                    f"container selector sizes a control: {_excerpt(block.selector)} sets {decl.name}",
                )
            )
        elif (
            len(chain) == 1
            and decl.name in {"height", "min-height", "block-size", "min-block-size"}
            and decl.value.strip() not in expected
        ):
            rule = "DMS-BTN-001" if size_class.startswith("ui-button") else "DMS-SIZE-001"
            wanted = f"var({_HEIGHT_TOKENS[size_class]})"
            found.append(
                Finding(rule, path, decl.line, f"{size_class} sets {decl.name}: {_excerpt(decl.value)}, wants {wanted}")
            )
    return found


def check_selectors(project: Project) -> list[Finding]:
    found = []
    for sheet in project.sheets:
        for block in sheet.blocks:
            if "data-bs-theme" in block.selector:
                found.append(
                    Finding("DMS-THEME-002", sheet.path, block.line, "own CSS must not select on data-bs-theme")
                )
            if sheet.kind != "tokens" and "data-theme" in block.selector:
                found.append(
                    Finding(
                        "DMS-THEME-003",
                        sheet.path,
                        block.line,
                        f"theme branch in a component rule: {_excerpt(block.selector)}",
                    )
                )
            if sheet.kind != "tokens":
                found.extend(
                    Finding("DMS-CASC-003", sheet.path, line, f"cascade layer outside tokens.css: {_excerpt(text)}")
                    for text, line in block.context
                    if text.startswith("@layer")
                )
    return found


def _selector_parts(selector: str) -> list[str]:
    """Comma-separated selectors at bracket depth 0, whitespace-normalised."""
    parts, depth, current = [], 0, []
    for char in selector:
        depth += (char in "([") - (char in ")]")
        if char == "," and depth <= 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return [" ".join(part.split()) for part in parts if part.strip()]


def _universal_reduce_guard(selector: str) -> bool:
    return all(part in {"*", "*::before", "*::after", "*, *::before, *::after"} for part in _selector_parts(selector))


def check_responsive_and_motion(project: Project) -> list[Finding]:
    found = []
    for sheet in project.sheets:
        seen: set[tuple[str, int]] = set()
        animated: list[tuple[str, int]] = []
        guards: set[str] = set()
        universal = False
        for block in sheet.blocks:
            for text, line in block.context:
                if (
                    text.startswith(("@media", "@container"))
                    and re.search(r"\d\s*px", text)
                    and (text, line) not in seen
                ):
                    seen.add((text, line))
                    found.append(
                        Finding("DMS-RESP-002", sheet.path, line, f"pixel breakpoint: {_excerpt(text)}, use rem")
                    )
            queries = [text for text, _ in block.context if "prefers-reduced-motion" in text]
            opt_in = any("no-preference" in text for text in queries)
            for decl in block.decls:
                # Only a rule that sets motion properties inside a reduce query guards its own selectors.
                if queries and not opt_in and decl.name.startswith(("transition", "animation")):
                    guards.update(_selector_parts(block.selector))
                    universal = universal or _universal_reduce_guard(block.selector)
                moving = (
                    decl.name in {"transition", "animation"}
                    and not opt_in
                    and not re.match(r"^(?:none|0s?)\b", decl.value.strip())
                )
                if moving:
                    animated.append((block.selector, decl.line))
        if universal:
            continue
        reported: set[str] = set()
        for selector, line in animated:
            unguarded = [part for part in _selector_parts(selector) if part not in guards and part not in reported]
            reported.update(unguarded)
            if unguarded:
                found.append(
                    Finding(
                        "DMS-MOTION-001",
                        sheet.path,
                        line,
                        f"{_excerpt(', '.join(unguarded))} has transitions or animations without a "
                        "prefers-reduced-motion rule for the same selector",
                    )
                )
    return found


def _documented(name: str, names: set[str], patterns: list[re.Pattern[str]]) -> bool:
    return name in names or any(pattern.fullmatch(name) for pattern in patterns)


def check_variants(project: Project) -> list[Finding]:
    names, patterns = project.design.documented_classes()
    found: list[Finding] = []
    seen: set[tuple[str, str]] = set()

    def report(path: str, line: int, name: str) -> None:
        if (path, name) in seen or name in project.vendor_classes or _documented(name, names, patterns):
            return
        seen.add((path, name))
        if _BAD_VARIANT_NAME.search(name):
            found.append(
                Finding(
                    "DMS-VAR-001",
                    path,
                    line,
                    f"class {name} breaks the naming scheme (no BEM modifiers or abbreviations)",
                )
            )
        else:
            found.append(
                Finding("DMS-VAR-002", path, line, f"class {name} is not a documented variant in DESIGN.md section 5")
            )

    for sheet in project.sheets:
        for block in sheet.blocks:
            for chain in compounds(block.selector):
                for compound in chain:
                    for name in classes_of(compound):
                        if name.startswith("ui-"):
                            report(sheet.path, block.line, name)
    for path, text in {**project.templates, **project.scripts}.items():
        for number, line in enumerate(text.splitlines(), 1):
            for match in _UI_CLASS.finditer(line):
                report(path, number, match.group())
    return found


def check_templates(project: Project) -> list[Finding]:
    found = []
    for path, text in project.templates.items():
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(r"\sstyle\s*=|<style\b", line, re.IGNORECASE):
                found.append(
                    Finding(
                        "DMS-EXT-003", path, number, "inline style attribute or style block, use the owning stylesheet"
                    )
                )
    base = project.templates.get("app/templates/base.html")
    if base is not None:
        links = re.findall(r"href=\"[^\"]*?/([\w.-]+\.css)\"", base)
        missing = [name for name in ("tokens.css", "components.css") if name not in links]
        if missing:
            found.extend(
                Finding("DMS-CASC-001", "app/templates/base.html", 1, f"{name} is not linked in base.html")
                for name in missing
            )
        elif links.index("tokens.css") > links.index("components.css"):
            found.append(
                Finding("DMS-CASC-001", "app/templates/base.html", 1, "tokens.css must be linked before components.css")
            )
    return found


def check_registry(project: Project) -> list[Finding]:
    found = []
    ids = project.design.rule_ids()
    first_seen: dict[str, int] = {}
    for rule, line in project.design.rule_definitions():
        if rule in first_seen:
            found.append(
                Finding(
                    "GATE-MAP", "DESIGN.md", line, f"DMS-{rule} is defined twice (first at line {first_seen[rule]})"
                )
            )
        first_seen.setdefault(rule, line)
    found.extend(
        Finding("GATE-MAP", "DESIGN.md", line, f"DMS-{rule} has an invalid rule ID; expected DMS-<AREA>-<nnn>")
        for rule, line in ids.items()
        if not _RULE_ID.fullmatch(rule)
    )
    found.extend(
        Finding("GATE-MAP", "DESIGN.md", line, f"DMS-{rule} has no classification in tools/check_design_contract.py")
        for rule, line in ids.items()
        if rule not in RULES
    )
    found.extend(
        Finding(
            "GATE-MAP",
            "tools/check_design_contract.py",
            1,
            f"DMS-{rule} is classified but no longer defined in DESIGN.md",
        )
        for rule in RULES
        if rule not in ids
    )
    section_8 = "\n".join(text for _, text in project.design.section("8.1"))
    for sheet in project.sheets:
        name = Path(sheet.path).name
        if sheet.kind == "page" and f"`{name}`" not in section_8:
            found.append(
                Finding(
                    "DMS-OWN-001", sheet.path, 1, f"{name} is not listed as a page stylesheet in DESIGN.md section 8.1"
                )
            )
    for number, line in enumerate(project.design.lines, 1):
        for reference in _FILE_REFERENCE.findall(line):
            candidates = (
                project.root / reference,
                *(project.root / base / reference for base in ("app/templates", "app/static/css", "app/static/js")),
            )
            if not any(path.is_file() for path in candidates):
                found.append(Finding("DMS-REF-001", "DESIGN.md", number, f"names {reference}, which does not exist"))
    return found


def check_extra(project: Project) -> list[Finding]:
    return [
        Finding(rule, path, line, message) for check in EXTRA_CHECKS for rule, path, line, message in check(project)
    ]


CHECKS = (
    check_extra,
    check_token_references,
    check_theme_definitions,
    check_contrast,
    check_token_values,
    check_literals,
    check_important,
    check_page_stylesheets,
    check_control_geometry,
    check_selectors,
    check_responsive_and_motion,
    check_variants,
    check_templates,
    check_registry,
)


def run(root: Path) -> tuple[list[Finding], Project | None]:
    project, findings = load_project(root)
    if project is None:
        return findings, None
    for check in CHECKS:
        findings.extend(check(project))
    unique = dict.fromkeys(findings)
    return sorted(unique, key=lambda f: (f.path, f.line, f.rule, f.message)), project


def _clean(text: str) -> str:
    return _CONTROL_CHARS.sub(" ", text)


def _annotation(finding: Finding) -> str:
    def escape(value: str, *, prop: bool = False) -> str:
        value = _clean(value).replace("%", "%25")
        return value.replace(":", "%3A").replace(",", "%2C") if prop else value

    location = f"file={escape(finding.path, prop=True)},line={finding.line},title={finding.rule}"
    return f"::error {location}::{escape(finding.message)}"


def print_findings(findings: list[Finding], *, github: bool) -> None:
    for finding in findings:
        # A leading bracket keeps repository text from forming a workflow command at the line start.
        print(f"[{finding.rule}] {_clean(finding.path)}:{finding.line}: {_clean(finding.message)}")
    if github:
        for finding in findings[:MAX_ANNOTATIONS]:
            print(_annotation(finding))


def print_rules() -> None:
    for rule, (level, how) in sorted(RULES.items()):
        print(f"{level}  DMS-{rule}: {how}")


def _emitted_rules() -> set[str]:
    """Rule IDs this gate can report, read from its own source so the list cannot drift."""
    sources = (Path(__file__), Path(__file__).with_name("design_contract_extra.py"))
    return {rule for path in sources for rule in re.findall(r"DMS-([A-Z0-9]+-\d{3})", path.read_text(encoding="utf-8"))}


def print_rule_status(args: argparse.Namespace, findings: list[Finding], project: Project | None) -> int:
    if project is None:
        print_findings(findings, github=False)
        return EXIT_NO_INPUT
    demonstrations, problem = load_demonstrations(args.demonstrations)
    if problem:
        print(f"[GATE-INPUT] {problem}", file=sys.stderr)
    records = build_status(
        StatusInputs(
            root=project.root,
            design_ids=project.design.rule_ids(),
            rules=RULES,
            emitted=_emitted_rules(),
            findings=findings,
            run=lambda root: run(root)[0],
            demonstrations=demonstrations,
        )
    )
    if args.rule_status == "markdown":
        print(render_markdown(records, only_open=args.only_open))
    else:
        print(render_json(open_records(records) if args.only_open else records, source="DESIGN.md"))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Static design-contract gate for DESIGN.md.")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root to check (default: this repository)")
    parser.add_argument("--list-rules", action="store_true", help="print the classification of every DESIGN.md rule")
    parser.add_argument(
        "--rule-status",
        nargs="?",
        const="json",
        choices=("json", "markdown"),
        help="print Specified/Implemented/Verified per rule ID as JSON or a Markdown table (exit 0)",
    )
    parser.add_argument(
        "--only-open",
        action="store_true",
        help="with --rule-status, list only rules the gate does not show as verified",
    )
    parser.add_argument(
        "--demonstrations",
        type=Path,
        default=DEMONSTRATIONS,
        help="JSON of deliberate violations per rule ID that --rule-status replays on a temporary copy",
    )
    args = parser.parse_args(argv)
    if args.list_rules:
        print_rules()
        return 0
    findings, project = run(args.root)
    if args.rule_status:
        return print_rule_status(args, findings, project)
    print_findings(findings, github=os.environ.get("GITHUB_ACTIONS") == "true")
    if project is None:
        return EXIT_NO_INPUT
    if findings:
        rules, files = len({f.rule for f in findings}), len({f.path for f in findings})
        print(f"design contract: {len(findings)} finding(s) of {rules} rule(s) in {files} file(s)")
        return EXIT_FINDINGS
    scanned = (len(project.sheets), len(project.templates), len(project.scripts))
    print(f"design contract: ok ({scanned[0]} stylesheets, {scanned[1]} templates, {scanned[2]} scripts)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
