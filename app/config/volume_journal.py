#!/usr/bin/env python3
#
# app/config/volume_journal.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Configuration snapshot journal of the managed volume (Requirement 14.5, 43.10).

Every write stores the previous content under the file name; content of a secret file is stored
encrypted and never without a key. A file that did not exist is stored with the hash ``absent``
and empty content, so "was missing" and "was empty" differ. A second row ``<file>@after`` carries
the hash of the written content, ``absent`` after a removal, so a new process can tell what the
last manager write left behind.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection

from app.config.manager import seal_snapshot
from app.config.volume import ABSENT_HASH
from app.db.sqlite.repositories import ConfigSnapshotRepository
from app.security.crypto import KeyRing

AFTER_SUFFIX = "@after"


class ConfigSnapshotJournal:
    """ManagedVolume journal on the ``config_snapshots`` table."""

    def __init__(
        self,
        snapshots: ConfigSnapshotRepository,
        *,
        secret_files: Collection[str],
        keyring: KeyRing | None,
    ) -> None:
        self._snapshots = snapshots
        self._secret_files = frozenset(secret_files)
        self._keyring = keyring

    def last_known(self, name: str) -> str | None:
        row = self._snapshots.latest_for_file(name + AFTER_SUFFIX)
        return None if row is None else str(row["content_sha256"])

    def last_change_set(self, name: str) -> int | None:
        row = self._snapshots.latest_for_file(name + AFTER_SUFFIX)
        return None if row is None else int(row["change_set_id"])

    def record_before(self, change_set_id: int, name: str, content: bytes | None) -> None:
        plain = b"" if content is None else content
        secret = name in self._secret_files
        stored = seal_snapshot(self._keyring, name, plain) if secret else plain
        digest = ABSENT_HASH if content is None else hashlib.sha256(plain).hexdigest()
        self._snapshots.add(change_set_id, name, stored, digest, encrypted=secret)

    def record_after(self, change_set_id: int, name: str, digest: str) -> None:
        self._snapshots.add(change_set_id, name + AFTER_SUFFIX, b"", digest, encrypted=False)
