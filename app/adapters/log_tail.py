#!/usr/bin/env python3
#
# app/adapters/log_tail.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Bounded, read-only tail of one log file with a rotation-safe opaque position (live logs)."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.adapters.contract import LogSourceState, LogTail

MAX_BYTES = 1024 * 1024
HEAD_BYTES = 256
_POSITION = re.compile(r"^v1:(\d+):(\d+):(\d{1,3}):([0-9a-f]{16}):(\d+)$")


@dataclass(frozen=True)
class _Position:
    device: int
    inode: int
    head_length: int
    head_hash: str
    offset: int


@dataclass(frozen=True)
class _Limits:
    path: Path
    select: Callable[[str], bool]
    max_lines: int
    max_bytes: int


@dataclass
class _Chunk:
    lines: list[bytes]
    offset: int
    gap: bool = False


def tail_file(
    path: Path,
    position: str | None,
    select: Callable[[str], bool],
    *,
    max_lines: int,
    max_bytes: int = MAX_BYTES,
) -> LogTail:
    """Complete lines appended since ``position``; a missing or unreadable file is a state, not an error."""
    try:
        with path.open("rb") as handle:
            return _tail(handle, position, _Limits(path, select, max_lines, max_bytes))
    except FileNotFoundError:
        return LogTail(source=LogSourceState.MISSING, lines=[], position=None)
    except OSError:
        return LogTail(source=LogSourceState.UNREADABLE, lines=[], position=None)


def _tail(handle: BinaryIO, position: str | None, limits: _Limits) -> LogTail:
    stat = os.fstat(handle.fileno())
    known = _parse(position)
    if known is None:
        offset = _baseline_offset(handle, stat.st_size, limits.max_bytes)
        return LogTail(
            source=LogSourceState.READABLE,
            lines=[],
            position=_format(handle, stat, offset),
            restarted=position is not None,
        )
    lines: list[bytes] = []
    restarted = gap = False
    start = known.offset
    if (stat.st_dev, stat.st_ino) != (known.device, known.inode):
        restarted = True
        drained = _drain_rotated(limits.path, known, limits.max_bytes)
        if drained is None:
            gap = True
        else:
            lines, gap = drained.lines, drained.gap
        start = 0
    elif stat.st_size < known.offset or _head(handle, known.head_length)[1] != known.head_hash:
        restarted = gap = True
        start = 0
    chunk = _read_complete(handle, start, stat.st_size, limits.max_bytes)
    lines.extend(chunk.lines)
    selected = [text for text in (_decode(raw) for raw in lines) if text and limits.select(text)]
    if len(selected) > limits.max_lines:
        selected, gap = selected[-limits.max_lines :], True
    return LogTail(
        source=LogSourceState.READABLE,
        lines=selected,
        position=_format(handle, stat, chunk.offset),
        restarted=restarted,
        gap=gap or chunk.gap,
    )


def _read_complete(handle: BinaryIO, start: int, size: int, max_bytes: int) -> _Chunk:
    gap = False
    if size - start > max_bytes:
        start, gap = size - max_bytes, True
    handle.seek(start)
    data = handle.read(size - start)
    if gap:
        first = data.find(b"\n")
        if first < 0:
            return _Chunk([], start + len(data), True)
        start, data = start + first + 1, data[first + 1 :]
    last = data.rfind(b"\n")
    if last < 0:
        # A full chunk without a newline is not a line the reader will ever complete.
        skipped = len(data) >= max_bytes
        return _Chunk([], start + len(data) if skipped else start, gap or skipped)
    return _Chunk(data[: last + 1].split(b"\n")[:-1], start + last + 1, gap)


def _drain_rotated(path: Path, known: _Position, max_bytes: int) -> _Chunk | None:
    """Complete lines of the file this position pointed at, now ``<name>.1``; None when it cannot be identified.

    An incomplete trailing remainder is dropped and reported through ``gap``.
    """
    try:
        with path.with_name(path.name + ".1").open("rb") as sibling:
            stat = os.fstat(sibling.fileno())
            if (stat.st_dev, stat.st_ino) != (known.device, known.inode) or stat.st_size < known.offset:
                return None
            chunk = _read_complete(sibling, known.offset, stat.st_size, max_bytes)
            # An unterminated remainder is never completed after rotation: report it as lost data.
            return _Chunk(chunk.lines, chunk.offset, chunk.gap or stat.st_size > chunk.offset)
    except OSError:
        return None


def _baseline_offset(handle: BinaryIO, size: int, max_bytes: int) -> int:
    """The end of the last complete line, so a first read replays no history."""
    start = max(0, size - max_bytes)
    handle.seek(start)
    data = handle.read(size - start)
    last = data.rfind(b"\n")
    if last >= 0:
        return start + last + 1
    return size if start > 0 else 0


def _head(handle: BinaryIO, length: int) -> tuple[int, str]:
    handle.seek(0)
    head = handle.read(length)
    return len(head), hashlib.sha256(head).hexdigest()[:16]


def _format(handle: BinaryIO, stat: os.stat_result, offset: int) -> str:
    length, digest = _head(handle, HEAD_BYTES)
    return f"v1:{stat.st_dev}:{stat.st_ino}:{length}:{digest}:{offset}"


def _parse(position: str | None) -> _Position | None:
    match = _POSITION.fullmatch(position) if position else None
    if match is None:
        return None
    device, inode, length, digest, offset = match.groups()
    return _Position(int(device), int(inode), int(length), digest, int(offset))


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").rstrip("\r")
