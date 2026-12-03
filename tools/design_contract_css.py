#!/usr/bin/env python3
#
# tools/design_contract_css.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Minimal CSS reader of the design-contract gate: rules, declarations and their source lines.

Stdlib only. It understands comments, strings, nested rules and at-rules, which is all the gate needs.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

# Each context entry is an enclosing at-rule prelude such as "@media (min-width: 48rem)" with its line.
Context = tuple[tuple[str, int], ...]
_IMPORTANT = re.compile(r"\s*!\s*important\s*$", re.IGNORECASE)
_NESTING_AT_RULES = ("@media", "@supports", "@layer", "@container", "@scope", "@keyframes", "@-webkit-keyframes")
_FUNCTIONAL_PSEUDO = re.compile(r":(?:not|where|is|has)\([^()]*\)")
_COMBINATOR = re.compile(r"\s*[>+~]\s*|\s+")
_CLASS = re.compile(r"\.(-?[A-Za-z_][\w-]*)")
_BRACKETS = re.compile(r"\[[^\]]*\]")


# Named colours; transparent and currentcolor are allowed and system colours are not in the list.
NAMED_COLORS = frozenset(
    [
        "aliceblue",
        "antiquewhite",
        "aqua",
        "aquamarine",
        "azure",
        "beige",
        "bisque",
        "black",
        "blanchedalmond",
        "blue",
        "blueviolet",
        "brown",
        "burlywood",
        "cadetblue",
        "chartreuse",
        "chocolate",
        "coral",
        "cornflowerblue",
        "cornsilk",
        "crimson",
        "cyan",
        "darkblue",
        "darkcyan",
        "darkgoldenrod",
        "darkgray",
        "darkgreen",
        "darkgrey",
        "darkkhaki",
        "darkmagenta",
        "darkolivegreen",
        "darkorange",
        "darkorchid",
        "darkred",
        "darksalmon",
        "darkseagreen",
        "darkslateblue",
        "darkslategray",
        "darkslategrey",
        "darkturquoise",
        "darkviolet",
        "deeppink",
        "deepskyblue",
        "dimgray",
        "dimgrey",
        "dodgerblue",
        "firebrick",
        "floralwhite",
        "forestgreen",
        "fuchsia",
        "gainsboro",
        "ghostwhite",
        "gold",
        "goldenrod",
        "gray",
        "green",
        "greenyellow",
        "grey",
        "honeydew",
        "hotpink",
        "indianred",
        "indigo",
        "ivory",
        "khaki",
        "lavender",
        "lavenderblush",
        "lawngreen",
        "lemonchiffon",
        "lightblue",
        "lightcoral",
        "lightcyan",
        "lightgoldenrodyellow",
        "lightgray",
        "lightgreen",
        "lightgrey",
        "lightpink",
        "lightsalmon",
        "lightseagreen",
        "lightskyblue",
        "lightslategray",
        "lightslategrey",
        "lightsteelblue",
        "lightyellow",
        "lime",
        "limegreen",
        "linen",
        "magenta",
        "maroon",
        "mediumaquamarine",
        "mediumblue",
        "mediumorchid",
        "mediumpurple",
        "mediumseagreen",
        "mediumslateblue",
        "mediumspringgreen",
        "mediumturquoise",
        "mediumvioletred",
        "midnightblue",
        "mintcream",
        "mistyrose",
        "moccasin",
        "navajowhite",
        "navy",
        "oldlace",
        "olive",
        "olivedrab",
        "orange",
        "orangered",
        "orchid",
        "palegoldenrod",
        "palegreen",
        "paleturquoise",
        "palevioletred",
        "papayawhip",
        "peachpuff",
        "peru",
        "pink",
        "plum",
        "powderblue",
        "purple",
        "rebeccapurple",
        "red",
        "rosybrown",
        "royalblue",
        "saddlebrown",
        "salmon",
        "sandybrown",
        "seagreen",
        "seashell",
        "sienna",
        "silver",
        "skyblue",
        "slateblue",
        "slategray",
        "slategrey",
        "snow",
        "springgreen",
        "steelblue",
        "tan",
        "teal",
        "thistle",
        "tomato",
        "turquoise",
        "violet",
        "wheat",
        "white",
        "whitesmoke",
        "yellow",
        "yellowgreen",
    ]
)


@dataclass(frozen=True)
class Decl:
    name: str
    value: str
    important: bool
    line: int


@dataclass(frozen=True)
class Block:
    selector: str
    context: Context
    decls: tuple[Decl, ...]
    line: int


def _blank_comments(text: str) -> str:
    """Replace comments by spaces, keeping newlines; comment markers inside quoted strings stay."""
    out: list[str] = []
    pos, quote = 0, ""
    while pos < len(text):
        char = text[pos]
        if quote:
            if char == "\\" and pos + 1 < len(text):
                out.append(text[pos : pos + 2])
                pos += 2
                continue
            quote = "" if char in (quote, "\n") else quote
        elif char in "\"'":
            quote = char
        elif text.startswith("/*", pos):
            close = text.find("*/", pos + 2)
            end = len(text) if close < 0 else close + 2
            out.append(re.sub(r"[^\n]", " ", text[pos:end]))
            pos = end
            continue
        out.append(char)
        pos += 1
    return "".join(out)


def _scan(text: str, pos: int, end: int, stops: str) -> int:
    """Index of the first character of ``stops`` outside quotes and parentheses, or ``end``."""
    depth = 0
    quote = ""
    while pos < end:
        char = text[pos]
        if quote:
            if char == "\\":
                pos += 1
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and char in stops:
            return pos
        pos += 1
    return end


def _matching_brace(text: str, open_pos: int, end: int) -> int:
    depth = 0
    pos = open_pos
    while pos < end:
        pos = _scan(text, pos, end, "{}")
        if pos >= end:
            break
        depth += 1 if text[pos] == "{" else -1
        if depth == 0:
            return pos
        pos += 1
    message = f"unbalanced braces from offset {open_pos}"
    raise ValueError(message)


def split_top(text: str, separator: str) -> list[str]:
    """Split on ``separator`` outside parentheses, brackets and quotes."""
    parts: list[str] = []
    depth = 0
    quote = ""
    start = 0
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        elif depth == 0 and char == separator:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()]


def combine_selectors(parent: str, child: str) -> str:
    """Selector of a nested rule: ``&`` stands for the parent, otherwise the child is a descendant."""
    if not parent:
        return child
    joined = [
        part.replace("&", outer) if "&" in part else f"{outer} {part}"
        for part in split_top(child, ",")
        for outer in split_top(parent, ",")
    ]
    return ", ".join(joined)


def compounds(selector: str) -> list[list[str]]:
    """Per comma-separated selector, its compound selectors from ancestor to subject."""
    result = []
    for part in split_top(selector, ","):
        plain = _FUNCTIONAL_PSEUDO.sub("", part)
        result.append([item for item in _COMBINATOR.split(plain.strip()) if item])
    return result


def classes_of(compound: str) -> list[str]:
    """Class names of one compound selector; attribute selectors and strings are ignored."""
    return _CLASS.findall(_BRACKETS.sub("", compound))


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = _blank_comments(text)
        self.newlines = [index for index, char in enumerate(self.text) if char == "\n"]
        self.blocks: list[Block] = []

    def line(self, offset: int) -> int:
        return bisect.bisect_left(self.newlines, offset) + 1

    def declaration(self, start: int, stop: int) -> Decl | None:
        raw = self.text[start:stop]
        stripped = raw.lstrip()
        if not stripped or stripped.startswith("@"):
            return None
        name, separator, value = stripped.partition(":")
        if not separator:
            return None
        value = value.strip()
        important = bool(_IMPORTANT.search(value))
        name = name.strip()
        return Decl(
            name if name.startswith("--") else name.lower(),
            _IMPORTANT.sub("", value),
            important,
            self.line(start + len(raw) - len(stripped)),
        )

    def read(self, start: int, end: int, context: Context, selector: str) -> None:
        decls: list[Decl] = []
        pos = start
        while pos < end:
            stop = _scan(self.text, pos, end, ";{")
            if stop >= end or self.text[stop] == ";":
                found = self.declaration(pos, stop)
                if found:
                    decls.append(found)
                pos = stop + 1
                continue
            close = _matching_brace(self.text, stop, end)
            self.nested(pos, stop, close, context, selector)
            pos = close + 1
        if decls:
            self.blocks.append(Block(selector, context, tuple(decls), decls[0].line))

    def nested(self, head: int, open_pos: int, close: int, context: Context, selector: str) -> None:
        raw = self.text[head:open_pos]
        prelude = " ".join(raw.split())
        line = self.line(head + len(raw) - len(raw.lstrip()))
        if prelude.startswith(_NESTING_AT_RULES):
            self.read(open_pos + 1, close, (*context, (prelude, line)), selector)
        elif prelude.startswith("@"):
            self.read(open_pos + 1, close, context, prelude)
        else:
            self.read(open_pos + 1, close, context, combine_selectors(selector, prelude))


def parse_css(text: str) -> list[Block]:
    """Blocks of a stylesheet in source order; raises ``ValueError`` on unbalanced braces."""
    reader = _Reader(text)
    reader.read(0, len(reader.text), (), "")
    return reader.blocks
