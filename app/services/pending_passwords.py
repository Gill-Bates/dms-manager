#!/usr/bin/env python3
#
# app/services/pending_passwords.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Plaintext of a staged mailbox password, held in memory only so the Apply can verify it by login.

Nothing here is persisted, logged or part of any snapshot. An entry is bound to its target hash, so a
later password never verifies against an older plaintext, and it expires, so a forgotten Change_Set
does not keep a password in memory for long. A restart drops everything; the verification then falls
back to what can be observed without the password.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

DEFAULT_TTL_SECONDS = 12 * 3600.0


class PendingPasswords:
    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[str, str, float]] = {}

    def __repr__(self) -> str:
        return f"PendingPasswords(entries={len(self._entries)})"

    def remember(self, address: str, target_hash: str, password: str) -> None:
        with self._lock:
            self._purge()
            self._entries[address] = (target_hash, password, self._clock() + self._ttl)

    def password_for(self, address: str, target_hash: str) -> str | None:
        with self._lock:
            self._purge()
            entry = self._entries.get(address)
            return entry[1] if entry is not None and entry[0] == target_hash else None

    def forget(self, address: str, target_hash: str) -> None:
        with self._lock:
            entry = self._entries.get(address)
            if entry is not None and entry[0] == target_hash:
                del self._entries[address]

    def _purge(self) -> None:
        now = self._clock()
        for address in [a for a, entry in self._entries.items() if entry[2] <= now]:
            del self._entries[address]
