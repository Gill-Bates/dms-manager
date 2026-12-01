#!/usr/bin/env python3
#
# tools/integration-gate/queue/showq.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read the Postfix queue counts from the showq socket; counts only, never a request.

This standard-library reader remains a standalone reference for the manager adapter.
The reader only connects and receives: it has no send, write or process code, which is the code
side of "queue manipulation is excluded" (the selftest asserts this on the source).
Every failure is ``QueueUnknownError``: an unreadable queue is Unknown, never 0.
"""

import json
import socket
import sys
import time
from dataclasses import asdict, dataclass

DEFAULT_SOCKET = "/q/showq"
HEADER_NAME, HEADER_VALUE = b"protocol", b"mail_queue_list_protocol"
QUEUE_NAME = b"queue_name"
QUEUE_NAMES = frozenset({b"incoming", b"active", b"deferred", b"hold", b"maildrop", b"corrupt"})
MAX_BYTES = 8 * 1024 * 1024
CHUNK = 65536
TIMEOUT_SECONDS = 5.0
EXIT_UNKNOWN = 3
MIN_ARGS, PATH_ARG, INTERVAL_ARG = 2, 2, 3  # argv: program, mode, path, interval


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
    """Count a complete showq stream.

    A stream is a header record, one record per queued message, then an empty record. Only
    ``queue_name`` is kept; sender, recipients, reasons and ids are skipped unread.

    Raises:
        QueueUnknownError: the stream is truncated, has the wrong header, an unknown queue
            name, a repeated ``queue_name`` or trailing bytes.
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


def read_counts(path: str = DEFAULT_SOCKET, timeout: float = TIMEOUT_SECONDS) -> QueueCounts:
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


def read_state(path: str = DEFAULT_SOCKET, timeout: float = TIMEOUT_SECONDS) -> dict[str, object]:
    """The fixed result record: counts, or ``unknown`` with a reason token and no counts."""
    try:
        return {"state": "ok", **asdict(read_counts(path, timeout))}
    except QueueUnknownError as error:
        return {"state": "unknown", "reason": error.reason}


def main(argv: list[str]) -> int:
    if len(argv) < MIN_ARGS or argv[1] not in ("once", "watch"):
        print("Usage: showq.py once|watch [socket-path] [interval-seconds]", file=sys.stderr)
        return 2
    path = argv[PATH_ARG] if len(argv) > PATH_ARG else DEFAULT_SOCKET
    if argv[1] == "once":
        state = read_state(path)
        print(json.dumps(state), flush=True)
        return 0 if state["state"] == "ok" else EXIT_UNKNOWN
    interval = float(argv[INTERVAL_ARG]) if len(argv) > INTERVAL_ARG else 1.0
    while True:
        print(json.dumps(read_state(path)), flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
