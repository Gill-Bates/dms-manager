#!/usr/bin/env python3
#
# app/schemas/regex.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Syntax validation for canonical regular-expression alias sources."""

from __future__ import annotations

import re
from dataclasses import dataclass

_MAX_REGEX_INTERVAL = 255
_INTERVAL = re.compile(r"\{(\d+)(,(\d*))?\}")


@dataclass(frozen=True)
class RegexProblem:
    position: int
    reason: str


def check_alias_pattern(pattern: str) -> RegexProblem | None:
    """Validate the POSIX extended core of canonical alias patterns; return the first problem and its position.

    Groups, brackets, quantifiers and intervals share the same syntax at the model and staging boundaries.
    This syntax check does not prove that a particular backend accepts a pattern.
    """
    return _RegexScanner(pattern).run()


class _RegexScanner:
    """Walks the pattern token by token; ``repeatable`` tells whether a quantifier may follow."""

    def __init__(self, pattern: str) -> None:
        self._pattern = pattern
        self._index = 0
        self._repeatable = False
        self._quantified = False
        self._groups: list[int] = []

    def run(self) -> RegexProblem | None:
        while self._index < len(self._pattern):
            if (problem := self._step(self._pattern[self._index])) is not None:
                return problem
        if self._groups:
            return RegexProblem(self._groups[-1], "'(' nicht geschlossen")
        return None

    def _step(self, char: str) -> RegexProblem | None:
        handlers = {
            "\\": self._escape,
            "[": self._bracket,
            "(": self._open,
            ")": self._close,
            "|": self._alternation,
            "*": self._quantifier,
            "+": self._quantifier,
            "?": self._quantifier,
            "{": self._interval,
        }
        return handlers.get(char, self._literal)(char)

    def _advance(self, width: int, *, repeatable: bool, quantified: bool = False) -> None:
        self._index += width
        self._repeatable = repeatable
        self._quantified = quantified

    def _stacked(self) -> RegexProblem | None:
        return RegexProblem(self._index, "Quantoren dürfen nicht aufeinander folgen") if self._quantified else None

    def _escape(self, _char: str) -> RegexProblem | None:
        if self._index + 1 >= len(self._pattern):
            return RegexProblem(self._index, "Backslash am Ende des Ausdrucks")
        self._advance(2, repeatable=True)
        return None

    def _bracket(self, _char: str) -> RegexProblem | None:
        end = _bracket_end(self._pattern, self._index)
        if isinstance(end, RegexProblem):
            return end
        self._advance(end - self._index, repeatable=True)
        return None

    def _open(self, _char: str) -> RegexProblem | None:
        if self._pattern.startswith("(?", self._index):
            return RegexProblem(self._index, "'(?' ist in POSIX-Ausdrücken nicht definiert")
        self._groups.append(self._index)
        self._advance(1, repeatable=False)
        return None

    def _close(self, _char: str) -> RegexProblem | None:
        if not self._groups:
            return RegexProblem(self._index, "')' ohne öffnende Klammer")
        self._groups.pop()
        self._advance(1, repeatable=True)
        return None

    def _alternation(self, _char: str) -> RegexProblem | None:
        self._advance(1, repeatable=False)
        return None

    def _quantifier(self, char: str) -> RegexProblem | None:
        if (stacked := self._stacked()) is not None:
            return stacked
        if not self._repeatable:
            return RegexProblem(self._index, f"'{char}' ohne vorangehendes Element")
        # POSIX leaves stacked duplication symbols undefined; backends disagree on a** or a?+.
        self._advance(1, repeatable=False, quantified=True)
        return None

    def _interval(self, _char: str) -> RegexProblem | None:
        if (stacked := self._stacked()) is not None:
            return stacked
        end = _interval_end(self._pattern, self._index, repeatable=self._repeatable)
        if isinstance(end, RegexProblem):
            return end
        self._advance(end - self._index, repeatable=False, quantified=True)
        return None

    def _literal(self, char: str) -> RegexProblem | None:
        self._advance(1, repeatable=char != "^")
        return None


def _bracket_end(pattern: str, start: int) -> int | RegexProblem:
    index = start + 1
    if index < len(pattern) and pattern[index] == "^":
        index += 1
    if index < len(pattern) and pattern[index] == "]":
        index += 1
    while index < len(pattern) and pattern[index] != "]":
        if pattern[index] == "[" and index + 1 < len(pattern) and pattern[index + 1] in ":.=":
            close = pattern.find(pattern[index + 1] + "]", index + 2)
            if close == -1:
                return RegexProblem(index, "Zeichenklasse nicht geschlossen")
            index = close + 2
        else:
            index += 1
    if index >= len(pattern):
        return RegexProblem(start, "'[' nicht geschlossen")
    return index + 1


def _interval_end(pattern: str, index: int, *, repeatable: bool) -> int | RegexProblem:
    match = _INTERVAL.match(pattern, index)
    if match is None:
        return RegexProblem(index, "ungültiges Intervall")
    if not repeatable:
        return RegexProblem(index, "Intervall ohne vorangehendes Element")
    low = int(match.group(1))
    high = int(match.group(3)) if match.group(3) else low
    if match.group(2) is not None and not match.group(3):
        high = _MAX_REGEX_INTERVAL
    if high < low or high > _MAX_REGEX_INTERVAL:
        return RegexProblem(index, "ungültige Grenzen im Intervall")
    return match.end()
