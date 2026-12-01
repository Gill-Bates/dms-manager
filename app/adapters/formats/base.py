#!/usr/bin/env python3
#
# app/adapters/formats/base.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Line-based file model shared by the DMS configuration formats.

A file is a sequence of unmanaged lines (blank lines and comments, kept verbatim) and typed
entries. Comment lines directly above an entry belong to that entry and stay with it. A line that
does not print back identically from its typed fields keeps its original text (`raw`), so
parsing and printing never rewrite an entry that nobody changed (Requirements 14.10 to 14.12). The
guarantee is lossless text handling within the supported formats, not byte fidelity: the model works on
`str` lines and rejects entry lines with control characters such as CR.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import ClassVar, Protocol

_COMMENT = re.compile(r"^[ \t]*#")
_BLANK = re.compile(r"^[ \t]*$")
_TARGET_BLANKS = re.compile(r"[ \t]+")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
# An address field of a DMS file; `|` and `:` are the field separators of the formats.
ADDRESS_FIELD = re.compile(r"^[^\s@|:]+@[^\s@|:]+$", re.ASCII)


def split_targets(text: str) -> tuple[str, ...]:
    """Alias targets separated by commas, blanks or both; empty pieces are dropped."""
    return tuple(target for chunk in _TARGET_BLANKS.split(text.strip()) for target in chunk.split(",") if target)


class ConfigFormatError(ValueError):
    """An invalid line, with file name, line number and reason (Requirement 14.2)."""

    def __init__(self, file_name: str, line: int, reason: str) -> None:
        super().__init__(f"{file_name}:{line}: {reason}")
        self.file_name = file_name
        self.line = line
        self.reason = reason


@dataclass(frozen=True)
class RawLine:
    """A blank line or a comment that is not attached to an entry."""

    text: str


@dataclass(frozen=True)
class Entry:
    """Base of the typed entries; `comments` are the comment lines directly above the entry."""

    comments: tuple[str, ...] = field(default=(), kw_only=True)
    raw: str | None = field(default=None, compare=False, kw_only=True)


class LineCodec[E: Entry](Protocol):
    file_name: ClassVar[str]

    def parse_line(self, line: str) -> E:
        """Parse one entry line; raise ValueError(reason) when it is invalid."""

    def canonical(self, entry: E) -> str:
        """The line the printer writes for the typed fields."""


@dataclass(frozen=True)
class ConfigFile[E: Entry]:
    items: tuple[RawLine | E, ...] = ()
    trailing_newline: bool = False

    def __post_init__(self) -> None:
        if self.trailing_newline and not self.items:
            message = "a file with a final newline has at least one line"
            raise ValueError(message)
        if self.items and self.items[-1] == RawLine("") and not self.trailing_newline:
            # The text ends with the line break of the previous line; the model would not read back.
            message = "a last empty line needs the final newline"
            raise ValueError(message)

    @property
    def entries(self) -> tuple[E, ...]:
        return tuple(item for item in self.items if not isinstance(item, RawLine))


class LineFormat[E: Entry]:
    """Parser and printer of one file type, built from a codec for its entry lines."""

    def __init__(self, codec: LineCodec[E]) -> None:
        self._codec = codec
        self.file_name = codec.file_name

    def parse(self, text: str) -> ConfigFile[E]:
        if not text:
            return ConfigFile()
        trailing = text.endswith("\n")
        lines = (text[:-1] if trailing else text).split("\n")
        items: list[RawLine | E] = []
        pending: list[str] = []
        for number, line in enumerate(lines, start=1):
            # Unchanged comment lines stay verbatim, control characters included; only entries are checked.
            if _BLANK.match(line):
                items.extend(RawLine(comment) for comment in pending)
                pending.clear()
                items.append(RawLine(line))
            elif _COMMENT.match(line):
                pending.append(line)
            else:
                items.append(self._entry(line, number, tuple(pending)))
                pending.clear()
        items.extend(RawLine(comment) for comment in pending)
        return ConfigFile(tuple(items), trailing)

    def print(self, file: ConfigFile[E]) -> str:
        lines: list[str] = []
        for item in file.items:
            if isinstance(item, RawLine):
                lines.append(item.text)
            else:
                lines.extend(item.comments)
                lines.append(self.print_entry(item))
        return "\n".join(lines) + ("\n" if file.trailing_newline else "")

    def print_entry(self, entry: E) -> str:
        """The original text if the entry still means the same, otherwise the canonical form."""
        if entry.raw is not None and self._same_fields(entry.raw, entry):
            return entry.raw
        return self._codec.canonical(entry)

    def _same_fields(self, raw: str, entry: E) -> bool:
        try:
            parsed = self._codec.parse_line(raw)
        except ValueError:
            return False
        return replace(parsed, comments=entry.comments) == entry

    def _entry(self, line: str, number: int, comments: Sequence[str]) -> E:
        if CONTROL_CHARACTERS.search(line):
            raise ConfigFormatError(self.file_name, number, "control character in line")
        try:
            parsed = self._codec.parse_line(line)
        except ValueError as exc:
            raise ConfigFormatError(self.file_name, number, str(exc)) from exc
        return replace(parsed, comments=tuple(comments), raw=None if self._codec.canonical(parsed) == line else line)
