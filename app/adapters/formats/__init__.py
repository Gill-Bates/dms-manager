#!/usr/bin/env python3
#
# app/adapters/formats/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Parsers and printers of the DMS configuration files, assigned to an adapter version (Requirement 14.5).

The codecs below follow the file formats of DMS 17.0.0 as the project's gate exercised them. Other
adapter versions may reuse them where their tests confirm the format (design C.4).
"""

from __future__ import annotations

from .accounts import ACCOUNTS_FORMAT, AccountEntry
from .base import ConfigFile, ConfigFormatError, RawLine
from .quotas import QUOTAS_FORMAT, QuotaEntry
from .regexp import REGEXP_FORMAT, RegexAliasEntry
from .virtual import VIRTUAL_FORMAT, VirtualAliasEntry

FORMATS_BY_FILE = {
    ACCOUNTS_FORMAT.file_name: ACCOUNTS_FORMAT,
    VIRTUAL_FORMAT.file_name: VIRTUAL_FORMAT,
    REGEXP_FORMAT.file_name: REGEXP_FORMAT,
    QUOTAS_FORMAT.file_name: QUOTAS_FORMAT,
}

__all__ = [
    "ACCOUNTS_FORMAT",
    "FORMATS_BY_FILE",
    "QUOTAS_FORMAT",
    "REGEXP_FORMAT",
    "VIRTUAL_FORMAT",
    "AccountEntry",
    "ConfigFile",
    "ConfigFormatError",
    "QuotaEntry",
    "RawLine",
    "RegexAliasEntry",
    "VirtualAliasEntry",
]
