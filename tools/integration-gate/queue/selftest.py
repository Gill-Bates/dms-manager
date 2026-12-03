#!/usr/bin/env python3
#
# tools/integration-gate/queue/selftest.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Offline checks of the showq reader against a fake showq server; no DMS, no Docker.

Each check asserts an exact expected result, so a reader that turns an error into 0 or accepts a
broken stream fails. ``negative control`` runs the same assertion on a deliberately broken reader.
"""

import ast
import contextlib
import dataclasses
import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import showq
from showq import QueueCounts, QueueUnknownError

HEADER = b"protocol\0mail_queue_list_protocol\0\0"
END = b"\0"
SHORT_TIMEOUT = 0.5
ALLOWED_IMPORTS = {"json", "socket", "sys", "time", "dataclasses"}
FORBIDDEN_ATTRIBUTES = {"send", "sendall", "sendto", "write", "system", "popen", "run", "Popen", "unlink", "remove"}


def entry(queue: bytes, recipients: int = 1) -> bytes:
    body = b"queue_name\0" + queue + b"\0queue_id\0ABC123\0time\0 1\0size\0 10\0sender\0a@x.test\0"
    # Recipient and reason repeat per recipient inside the one record.
    body += b"recipient\0b@y.test\0reason\0Host not found\0" * recipients
    return body + b"\0"


class FakeServer:
    """One AF_UNIX server that sends ``payload`` once and records what the client sent."""

    def __init__(self, directory: Path, payload: bytes, *, hang_after: int | None = None) -> None:
        self.path = str(directory / "showq")
        self.received = bytearray()
        self._payload, self._hang_after = payload, hang_after
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(self.path)
        self._server.listen(1)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        try:
            connection, _ = self._server.accept()
        except OSError:
            return
        with connection, contextlib.suppress(OSError):
            if self._hang_after is not None:
                connection.sendall(self._payload[: self._hang_after])
                time.sleep(SHORT_TIMEOUT * 4)
                return
            connection.sendall(self._payload)
            connection.shutdown(socket.SHUT_WR)
            connection.settimeout(1.0)
            self.received += connection.recv(4096)

    def close(self) -> None:
        self._server.close()
        self._thread.join(timeout=3)


def read_against(payload: bytes, **options) -> tuple[dict[str, object], bytes]:
    with tempfile.TemporaryDirectory() as directory:
        server = FakeServer(Path(directory), payload, **options)
        try:
            state = showq.read_state(server.path, SHORT_TIMEOUT)
        finally:
            server.close()
        return state, bytes(server.received)


def broken_reader_state(path: str, timeout: float) -> dict[str, object]:
    """A reader with the defect the harness exists to catch: an error becomes 0."""
    try:
        return {"state": "ok", **dataclasses.asdict(showq.read_counts(path, timeout))}
    except QueueUnknownError:
        return {"state": "ok", "total": 0, "deferred": 0, "active": 0, "hold": 0}


def is_unknown(state: dict[str, object], reason: str) -> bool:
    return state == {"state": "unknown", "reason": reason}


def check_cases() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []

    def record(name: str, passed: bool, detail: str = "") -> None:
        results.append((name, bool(passed), detail))

    state, received = read_against(HEADER + END)
    record("complete empty stream is ok 0", state == {"state": "ok", "total": 0, "deferred": 0, "active": 0, "hold": 0})
    record("empty 0 differs from unknown", state["state"] == "ok" and "reason" not in state)
    record("reader sends no bytes", received == b"", f"{len(received)} bytes")

    full = HEADER + entry(b"deferred", 3) + entry(b"deferred") + entry(b"active") + entry(b"hold") + entry(b"incoming")
    state, _ = read_against(full + END)
    record(
        "counts per message, not per recipient",
        state == {"state": "ok", "total": 5, "deferred": 2, "active": 1, "hold": 1},
        json.dumps(state),
    )

    broken = {
        "no terminator": (HEADER + entry(b"deferred"), "truncated"),
        "cut mid-entry": ((HEADER + entry(b"deferred"))[:-9], "truncated"),
        "cut on a name boundary": (HEADER + b"queue_name\0deferred\0", "truncated"),
        "header only": (HEADER, "truncated"),
        "empty stream": (b"", "truncated"),
        "wrong header": (b"protocol\0other\0\0" + END, "header"),
        "no header": (entry(b"deferred") + END, "header"),
        "unknown queue name": (HEADER + entry(b"bogus") + END, "protocol"),
        "entry without queue name": (HEADER + b"queue_id\0A\0\0" + END, "protocol"),
        "repeated queue name": (HEADER + b"queue_name\0hold\0queue_name\0hold\0\0" + END, "protocol"),
        "trailing bytes": (HEADER + END + b"x\0", "trailing"),
    }
    for name, (payload, reason) in broken.items():
        state, _ = read_against(payload)
        record(f"{name} is unknown/{reason}", is_unknown(state, reason), json.dumps(state))

    state, _ = read_against(HEADER + entry(b"deferred"), hang_after=len(HEADER) + 5)
    record("stalled stream is unknown/timeout", is_unknown(state, "timeout"), json.dumps(state))
    state, _ = read_against(b"x" * (showq.MAX_BYTES + showq.CHUNK))
    record("oversized stream is unknown/too_large", is_unknown(state, "too_large"), json.dumps(state))

    with tempfile.TemporaryDirectory() as directory:
        record(
            "missing socket is unknown/missing", is_unknown(showq.read_state(str(Path(directory) / "showq")), "missing")
        )
        dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        dead.bind(str(Path(directory) / "dead"))
        dead.close()
        record(
            "stale socket is unknown/refused", is_unknown(showq.read_state(str(Path(directory) / "dead")), "refused")
        )

    state, _ = read_against(b"x" * 10)
    with tempfile.TemporaryDirectory() as directory:
        server = FakeServer(Path(directory), b"x" * 10)
        try:
            control = broken_reader_state(server.path, SHORT_TIMEOUT)
        finally:
            server.close()
    record("negative control: real reader says unknown", is_unknown(state, "truncated"))
    record(
        "negative control: broken reader invents 0",
        control == {"state": "ok", "total": 0, "deferred": 0, "active": 0, "hold": 0},
    )

    violations = source_violations()
    record("source has no send or write path", not violations, ", ".join(violations))
    record(
        "QueueCounts is counts only", set(QueueCounts.__dataclass_fields__) == {"total", "deferred", "active", "hold"}
    )
    return results


def source_violations() -> list[str]:
    tree = ast.parse(Path(showq.__file__).read_text(encoding="utf-8"))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [f"import {alias.name}" for alias in node.names if alias.name.split(".")[0] not in ALLOWED_IMPORTS]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] not in ALLOWED_IMPORTS:
            found.append(f"from {node.module}")
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ATTRIBUTES:
            found.append(f"attribute {node.attr}")
        elif (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"open", "exec", "eval"}
        ):
            found.append(f"call {node.func.id}")
    return found


def run_selftest() -> list[tuple[str, bool, str]]:
    return check_cases()


def main() -> int:
    results = run_selftest()
    print(json.dumps([{"name": n, "passed": ok, "detail": d} for n, ok, d in results], indent=2))
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
