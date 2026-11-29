#!/usr/bin/env python3
#
# app/adapters/formats/accounts.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""`postfix-accounts.cf`: one mailbox per line, `address|password-hash[|attributes]`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar

from .base import ADDRESS_FIELD, Entry, LineFormat

# Login and hash are mandatory; a third field carries the attributes.
_MANDATORY_FIELDS = 2
_WITH_ATTRIBUTES = 3
_HASH = re.compile(r"^[^\s|]+$", re.ASCII)


@dataclass(frozen=True)
class AccountEntry(Entry):
    """A mailbox; the hash is the stored target hash, never a password."""

    address: str
    password_hash: str
    attributes: str | None = None


class _AccountsCodec:
    file_name: ClassVar[str] = "postfix-accounts.cf"

    def parse_line(self, line: str) -> AccountEntry:
        # DMS reads `LOGIN|PASS|ATTRIBUTES` with the remainder, pipes included, as attributes.
        fields = line.split("|", 2)
        if len(fields) < _MANDATORY_FIELDS:
            message = "expected address|password-hash"
            raise ValueError(message)
        address, password_hash = fields[0], fields[1]
        if not ADDRESS_FIELD.fullmatch(address):
            message = "the first field is not an address (user@domain)"
            raise ValueError(message)
        if not _HASH.fullmatch(password_hash):
            message = "the password hash is empty or contains whitespace"
            raise ValueError(message)
        return AccountEntry(address, password_hash, fields[2] if len(fields) == _WITH_ATTRIBUTES else None)

    def canonical(self, entry: AccountEntry) -> str:
        base = f"{entry.address}|{entry.password_hash}"
        return base if entry.attributes is None else f"{base}|{entry.attributes}"


ACCOUNTS_FORMAT = LineFormat[AccountEntry](_AccountsCodec())
