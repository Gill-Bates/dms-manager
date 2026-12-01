#!/usr/bin/env python3
#
# app/adapters/formats/quotas.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`dovecot-quotas.cf`: one quota per line, `address:quota` (`0` means no limit)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar

from .base import ADDRESS_FIELD, Entry, LineFormat

# The format `setquota` accepts in DMS: a number with unit B, k, M, G or T, or 0.
_FIELDS = 2
QUOTA_PATTERN = re.compile(r"^(0|[0-9]+[BkMGT])$", re.ASCII)
_QUOTA_UNITS = {"B": 1, "k": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def quota_text(limit: int) -> str:
    """Return the DMS quota text for a byte limit (`0` means no limit)."""
    return "0" if limit == 0 else f"{limit}B"


def quota_bytes(text: str) -> int | None:
    """Return the byte limit of a DMS quota text, or None when the text is not a valid quota."""
    if not QUOTA_PATTERN.fullmatch(text):
        return None
    return 0 if text == "0" else int(text[:-1]) * _QUOTA_UNITS[text[-1]]


@dataclass(frozen=True)
class QuotaEntry(Entry):
    address: str
    quota: str


class _QuotasCodec:
    file_name: ClassVar[str] = "dovecot-quotas.cf"

    def parse_line(self, line: str) -> QuotaEntry:
        fields = line.split(":")
        if len(fields) != _FIELDS:
            message = "expected address:quota"
            raise ValueError(message)
        address, quota = fields
        if not ADDRESS_FIELD.fullmatch(address):
            message = "the first field is not an address (user@domain)"
            raise ValueError(message)
        if not QUOTA_PATTERN.fullmatch(quota):
            message = "the quota is a number with unit B, k, M, G or T, or 0"
            raise ValueError(message)
        return QuotaEntry(address, quota)

    def canonical(self, entry: QuotaEntry) -> str:
        return f"{entry.address}:{entry.quota}"


QUOTAS_FORMAT = LineFormat[QuotaEntry](_QuotasCodec())
