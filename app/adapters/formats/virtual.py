#!/usr/bin/env python3
#
# app/adapters/formats/virtual.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`postfix-virtual.cf`: aliases and forwardings, `source target[,target...]`.

The source is an address, a local part or `@domain`. DMS writes the targets comma-separated;
whitespace-separated targets are accepted and keep their original text until the entry changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar

from .base import Entry, LineFormat, split_targets

_SPLIT_PARTS = 2
_SEPARATOR = re.compile(r"[ \t]+")


@dataclass(frozen=True)
class VirtualAliasEntry(Entry):
    source: str
    targets: tuple[str, ...]


class _VirtualCodec:
    file_name: ClassVar[str] = "postfix-virtual.cf"

    def parse_line(self, line: str) -> VirtualAliasEntry:
        if line[:1] in {" ", "\t"}:
            # Postfix reads a line that starts with whitespace as a continuation of the previous one.
            message = "a line must not start with whitespace"
            raise ValueError(message)
        parts = _SEPARATOR.split(line, maxsplit=1)
        source, rest = parts[0], parts[1] if len(parts) == _SPLIT_PARTS else ""
        targets = split_targets(rest)
        if not targets:
            message = "an alias needs at least one target"
            raise ValueError(message)
        return VirtualAliasEntry(source, targets)

    def canonical(self, entry: VirtualAliasEntry) -> str:
        return f"{entry.source} {','.join(entry.targets)}"


VIRTUAL_FORMAT = LineFormat[VirtualAliasEntry](_VirtualCodec())
