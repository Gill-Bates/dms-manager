#!/usr/bin/env python3
#
# app/adapters/v17/logcursor.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Incremental, rotation-safe mail.log counting (Requirements 51.1, 51.7).

The reader keeps a cursor (device, inode, head fingerprint, byte offset) and monotonic cumulative event
counters in the manager's own state. Only appended complete lines are read, a bounded amount per call.
Only integer counts leave this module: no address, queue id or message content is stored or returned.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.adapters.base import TechnicalError
from app.db.sqlite.connection import Database

HEAD_BYTES = 256
MAX_READ_BYTES = 16 * 1024 * 1024
EVENTS = ("connections", "submitted")

_CLIENT = re.compile(rb"postfix/[\w/]*smtpd\[\d+\]: \w+: client=")
_SASL = re.compile(rb"sasl_username=")


def classify(line: bytes) -> str | None:
    """Connection or submission event of one log line, else None; unmatched lines are ignored."""
    if b"postfix/" in line and _CLIENT.search(line):
        return "submitted" if _SASL.search(line) else "connections"
    return None


@dataclass(frozen=True)
class CursorState:
    device: int
    inode: int
    head_len: int
    head_hash: str
    offset: int
    counters: dict[str, int] = field(default_factory=dict)


class CursorStore(Protocol):
    def load(self, source: str) -> CursorState | None: ...

    def save(self, source: str, state: CursorState) -> None: ...


class SqliteCursorStore:
    def __init__(self, database: Database, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._db = database
        self._clock = clock

    def load(self, source: str) -> CursorState | None:
        rows = self._db.query_all("SELECT * FROM log_cursor_state WHERE source = ?", (source,))
        if not rows:
            return None
        row = rows[0]
        counters = {str(k): int(v) for k, v in json.loads(row["counters_json"]).items()}
        return CursorState(row["device"], row["inode"], row["head_len"], row["head_hash"], row["offset"], counters)

    def save(self, source: str, state: CursorState) -> None:
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO log_cursor_state (source, device, inode, head_len, head_hash, offset, counters_json, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source) DO UPDATE SET "
                "device = excluded.device, inode = excluded.inode, head_len = excluded.head_len, "
                "head_hash = excluded.head_hash, offset = excluded.offset, counters_json = excluded.counters_json, "
                "updated_at = excluded.updated_at",
                (
                    source,
                    state.device,
                    state.inode,
                    state.head_len,
                    state.head_hash,
                    state.offset,
                    json.dumps(state.counters, sort_keys=True),
                    self._clock().isoformat(),
                ),
            )


def _head(handle, length: int) -> tuple[int, str]:
    handle.seek(0)
    data = handle.read(length)
    return len(data), hashlib.sha256(data).hexdigest()


class IncrementalLogCounter:
    """Cumulative event counters of one log file; they never decrease, whatever happens to the file."""

    def __init__(self, path: Path, store: CursorStore, max_read: int = MAX_READ_BYTES) -> None:
        self._path = path
        self._store = store
        self._max_read = max_read
        self._source = path.name

    def poll(self) -> dict[str, int]:
        """Read appended lines and return the cumulative counters; raises TechnicalError when unreadable."""
        try:
            with self._path.open("rb") as handle:
                return self._poll(handle)
        except OSError:
            raise TechnicalError("interface_unreachable", f"{self._path.name} is not readable") from None

    def _poll(self, handle) -> dict[str, int]:
        stat = os.fstat(handle.fileno())
        state = self._store.load(self._source)
        if state is None:
            # First sight: count from here on; history before the first sampling is not measured.
            head_len, head_hash = _head(handle, min(HEAD_BYTES, stat.st_size))
            state = CursorState(stat.st_dev, stat.st_ino, head_len, head_hash, stat.st_size, dict.fromkeys(EVENTS, 0))
            self._store.save(self._source, state)
            return dict(state.counters)
        counters = Counter(state.counters)
        if not self._same_file(handle, stat, state):
            counters.update(self._drain_rotated(state))
            state = replace(state, device=stat.st_dev, inode=stat.st_ino, offset=0)
        offset, found = self._read_new(handle, state.offset, stat.st_size)
        counters.update(found)
        head_len, head_hash = _head(handle, min(HEAD_BYTES, stat.st_size))
        new = CursorState(stat.st_dev, stat.st_ino, head_len, head_hash, offset, {e: counters[e] for e in EVENTS})
        self._store.save(self._source, new)
        return dict(new.counters)

    @staticmethod
    def _same_file(handle, stat: os.stat_result, state: CursorState) -> bool:
        if (stat.st_dev, stat.st_ino) != (state.device, state.inode) or stat.st_size < state.offset:
            return False
        length, digest = _head(handle, state.head_len)
        return length == state.head_len and digest == state.head_hash

    def _drain_rotated(self, state: CursorState) -> Counter[str]:
        """Count the unread tail of the file that was rotated away, where it is still readable."""
        found: Counter[str] = Counter()
        for candidate in sorted(self._path.parent.glob(f"{self._path.name}*")):
            if candidate == self._path or candidate.suffix == ".gz":
                continue
            try:
                with candidate.open("rb") as old:
                    stat = os.fstat(old.fileno())
                    if (stat.st_dev, stat.st_ino) != (state.device, state.inode) or stat.st_size < state.offset:
                        continue
                    if self._same_file(old, stat, state):
                        position = state.offset
                        while position < stat.st_size:
                            start = position
                            position, part = self._read_new(old, position, stat.st_size)
                            found.update(part)
                            if position == start:
                                # A rotated file is never appended to again, so its unterminated tail is a final line.
                                old.seek(position)
                                event = classify(old.read(self._max_read))
                                if event is not None:
                                    found[event] += 1
                                break
            except OSError:
                continue
            break
        return found

    def _read_new(self, handle, offset: int, size: int) -> tuple[int, Counter[str]]:
        """Count complete lines in a bounded chunk; an incomplete last line stays unread for the next call."""
        found: Counter[str] = Counter()
        if size <= offset:
            return offset, found
        handle.seek(offset)
        chunk = handle.read(min(self._max_read, size - offset))
        end = chunk.rfind(b"\n") + 1
        if end == 0:
            # A full chunk without any newline is no log line; skip it so the reader cannot stall.
            return (offset + len(chunk) if len(chunk) >= self._max_read else offset), found
        for line in chunk[:end].splitlines():
            event = classify(line)
            if event is not None:
                found[event] += 1
        return offset + end, found
