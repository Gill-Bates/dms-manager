#!/usr/bin/env python3
#
# app/adapters/v17/queue.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read the Postfix queue counts from the showq socket; counts only, never a request.

The parser is the one proven by tools/integration-gate/queue/showq.py. The reader only connects and
receives: it has no send, write or process code. Every failure is ``QueueUnknownError`` with a fixed
reason token: an unreadable queue is Unknown, never 0, and no entry data (address, id, subject) is kept.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.adapters.contract import QueueReading, QueueReadingState, QueueUnknownReason

SOCKET_ENV = "DMS_MANAGER_SHOWQ_SOCKET"
HEADER_NAME, HEADER_VALUE = b"protocol", b"mail_queue_list_protocol"
QUEUE_NAME = b"queue_name"
QUEUE_NAMES = frozenset({b"incoming", b"active", b"deferred", b"hold", b"maildrop", b"corrupt"})
MAX_BYTES = 8 * 1024 * 1024
CHUNK = 65536
TIMEOUT_SECONDS = 5.0

_REASONS = {
    "missing": QueueUnknownReason.MISSING,
    "permission": QueueUnknownReason.PERMISSION,
    "refused": QueueUnknownReason.UNREACHABLE,
    "io": QueueUnknownReason.UNREACHABLE,
    "timeout": QueueUnknownReason.TIMEOUT,
    "truncated": QueueUnknownReason.TRUNCATED,
    "header": QueueUnknownReason.PROTOCOL,
    "trailing": QueueUnknownReason.PROTOCOL,
    "protocol": QueueUnknownReason.PROTOCOL,
    "too_large": QueueUnknownReason.PROTOCOL,
}


class QueueUnknownError(Exception):
    """The queue could not be read completely; ``reason`` is a fixed token, never message data."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class QueueCounts:
    """Messages per queue (one count per queued message, not per recipient)."""

    total: int
    deferred: int
    active: int
    hold: int


def parse_stream(data: bytes) -> QueueCounts:
    """Count a complete showq stream: a header record, one record per message, then an empty record.

    Only ``queue_name`` is kept; sender, recipients, reasons and ids are skipped unread.

    Raises:
        QueueUnknownError: the stream is truncated, has the wrong header, an unknown queue name,
            a repeated ``queue_name`` or trailing bytes.
    """
    parts = data.split(b"\0")
    # A complete stream ends with a NUL, so split leaves one empty tail element.
    if parts.pop() != b"":
        raise QueueUnknownError("truncated")
    counts: dict[bytes, int] = {}
    position, header_seen, in_record, queue_name = 0, False, False, None
    while position < len(parts):
        name = parts[position]
        if name == b"":
            position += 1
            if not in_record:
                if not header_seen:
                    raise QueueUnknownError("header")
                if position != len(parts):
                    raise QueueUnknownError("trailing")
                return _counts(counts)
            if header_seen:
                if queue_name is None:
                    raise QueueUnknownError("protocol")
                counts[queue_name] = counts.get(queue_name, 0) + 1
            header_seen, in_record, queue_name = True, False, None
            continue
        if position + 1 >= len(parts):
            raise QueueUnknownError("truncated")
        value = parts[position + 1]
        position += 2
        if not header_seen and not in_record and (name, value) != (HEADER_NAME, HEADER_VALUE):
            raise QueueUnknownError("header")
        in_record = True
        if name == QUEUE_NAME and header_seen:
            if queue_name is not None or value not in QUEUE_NAMES:
                raise QueueUnknownError("protocol")
            queue_name = value
    raise QueueUnknownError("truncated")


def _counts(counts: dict[bytes, int]) -> QueueCounts:
    return QueueCounts(
        total=sum(counts.values()),
        deferred=counts.get(b"deferred", 0),
        active=counts.get(b"active", 0),
        hold=counts.get(b"hold", 0),
    )


def _reason(error: OSError) -> str:
    if isinstance(error, FileNotFoundError):
        return "missing"
    if isinstance(error, PermissionError):
        return "permission"
    if isinstance(error, ConnectionRefusedError):
        return "refused"
    if isinstance(error, TimeoutError):
        return "timeout"
    return "io"


def read_counts(path: str, timeout: float = TIMEOUT_SECONDS) -> QueueCounts:
    """Connect to the showq socket, receive until EOF and count.

    Raises:
        QueueUnknownError: any access, protocol or size problem.
    """
    deadline = time.monotonic() + timeout
    received = bytearray()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(path)
            while True:
                client.settimeout(max(deadline - time.monotonic(), 0.01))
                chunk = client.recv(CHUNK)
                if not chunk:
                    break
                received += chunk
                if len(received) > MAX_BYTES:
                    raise QueueUnknownError("too_large")
                if time.monotonic() > deadline:
                    raise QueueUnknownError("timeout")
    except OSError as error:
        raise QueueUnknownError(_reason(error)) from None
    return parse_stream(bytes(received))


class QueueSource:
    """Read the mounted showq socket once per call without retaining state."""

    def __init__(
        self,
        socket_path: Path,
        *,
        timeout: float = TIMEOUT_SECONDS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._path = socket_path
        self._timeout = timeout
        self._clock = clock

    def reading(self) -> QueueReading:
        """A complete read is ``zero`` or ``known``; any failure is ``unknown`` with a reason and no counts."""
        try:
            counts = read_counts(str(self._path), self._timeout)
        except QueueUnknownError as error:
            return QueueReading(
                state=QueueReadingState.UNKNOWN,
                reason=_REASONS.get(error.reason, QueueUnknownReason.PROTOCOL),
                measured_at=None,
                total=None,
                deferred=None,
                active=None,
                hold=None,
            )
        state = QueueReadingState.ZERO if counts.total == 0 else QueueReadingState.KNOWN
        return QueueReading(
            state=state,
            reason=None,
            measured_at=self._clock(),
            total=counts.total,
            deferred=counts.deferred,
            active=counts.active,
            hold=counts.hold,
        )


def queue_from_environment(environ: Mapping[str, str]) -> QueueSource | None:
    """The queue source named by the operator; without it the read stays unsupported."""
    path = environ.get(SOCKET_ENV, "").strip()
    return QueueSource(Path(path)) if path else None
