#!/usr/bin/env python3
#
# app/adapters/formats/regexp.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`postfix-regexp.cf`: regex aliases, `/pattern/flags target[,target...]`.

The pattern syntax is Postfix's `regexp:` table (POSIX regular expressions, not PCRE), so the codec does not
compile it; it only requires the `/.../` delimiters and a target. Conditional blocks (`if`/`endif`) are not
supported and are reported as invalid lines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar

from .base import Entry, LineFormat, split_targets

_LINE = re.compile(
    r"^/(?P<pattern>(?:[^/\\]|\\.)+)/(?P<flags>[A-Za-z]*)(?P<space>[ \t]+)(?P<rest>.*)$", re.ASCII | re.DOTALL
)


@dataclass(frozen=True)
class RegexAliasEntry(Entry):
    pattern: str
    flags: str
    targets: tuple[str, ...]


class _RegexpCodec:
    file_name: ClassVar[str] = "postfix-regexp.cf"

    def parse_line(self, line: str) -> RegexAliasEntry:
        match = _LINE.match(line)
        if match is None:
            message = "expected /pattern/flags target"
            raise ValueError(message)
        targets = split_targets(match["rest"])
        if not targets:
            message = "a regex alias needs at least one target"
            raise ValueError(message)
        return RegexAliasEntry(match["pattern"], match["flags"], targets)

    def canonical(self, entry: RegexAliasEntry) -> str:
        return f"/{entry.pattern}/{entry.flags} {','.join(entry.targets)}"


REGEXP_FORMAT = LineFormat[RegexAliasEntry](_RegexpCodec())
