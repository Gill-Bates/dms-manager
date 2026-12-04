#!/usr/bin/env python3
#
# app/adapters/v17/start_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Reads the running `mail.message_size_limit` of DMS 17 from the `SIZE` extension of the SMTP EHLO answer.
The value counts only when the whole conversation is unambiguous (see `parse_ehlo_size`); anything else is
an Unknown observation. No login, no STARTTLS and no mail transaction: the connection ends with QUIT.
"""

from __future__ import annotations

import contextlib
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.adapters import net_connect
from app.adapters.version_declaration import HELO_NAME
from app.schemas.domain import SettingScalar

# Gate SS-02 (17.0.0): port 25 and port 587 both answer `250-SIZE <n>`; port 25 is the observation port.
EHLO_PORT = 25
EHLO_TIMEOUT = 15.0  # postscreen delays the greeting of a new client
EHLO_LIMIT = 4096
MESSAGE_SIZE_KEY = "mail.message_size_limit"
SOURCE = "ehlo_size"
_SIZE_VALUE = re.compile(r"(?:0|[1-9][0-9]*)")
type Clock = Callable[[], datetime]


@dataclass(frozen=True)
class RunningObservation:
    key: str
    state: Literal["known", "unknown", "not_observable"]
    value: SettingScalar | None
    started_at: datetime
    observed_at: datetime
    source: str


def _lines(data: bytes) -> list[bytes]:
    """The complete lines of ``data`` without their terminator; a trailing partial line is dropped."""
    return [line.removesuffix(b"\r") for line in data.split(b"\n")[:-1]]


def _greeting_done(data: bytes) -> bool:
    return any(not line.startswith(b"220-") for line in _lines(data))


def _reply_done(data: bytes) -> bool:
    return any(not line.startswith(b"250-") for line in _lines(data))


def parse_ehlo_size(data: bytes) -> int | None:
    """The `SIZE` number of an SMTP conversation (final 220 greeting, then a complete 250 reply), else None.
    Exactly one `SIZE <decimal without sign or leading zero>` line must exist. A bare `SIZE` (RFC 1870: no fixed
    limit), several SIZE lines, a cut or oversized answer or an unfinished greeting give no number.
    """
    reply = _reply_texts(data) if len(data) <= EHLO_LIMIT else None
    sizes = [text for text in reply or () if text == "SIZE" or text.startswith("SIZE ")]
    if len(sizes) != 1:
        return None
    number = sizes[0][5:]
    return int(number) if _SIZE_VALUE.fullmatch(number) else None


def _reply_texts(data: bytes) -> list[str] | None:
    """The texts of the complete 250 reply that follows the final 220 greeting, else None."""
    lines = _lines(data)
    final_greeting = next((index for index, line in enumerate(lines) if not line.startswith(b"220-")), None)
    if final_greeting is None or not lines[final_greeting].startswith(b"220 "):
        return None
    reply: list[str] = []
    for raw in lines[final_greeting + 1 :]:
        try:
            line = raw.decode("ascii")
        except UnicodeDecodeError:
            return None
        if line[:4] not in {"250-", "250 "}:
            return None
        reply.append(line[4:])
        if line[3] == " ":
            return reply
    return None


def _receive(raw: socket.socket, data: bytes, deadline: float, done: Callable[[bytes], bool]) -> bytes:
    """Append what arrives until ``done`` holds, EOF, the byte limit or the total deadline; TCP may fragment."""
    while not done(data) and len(data) < EHLO_LIMIT:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        raw.settimeout(remaining)
        chunk = raw.recv(EHLO_LIMIT - len(data))
        if not chunk:
            break
        data += chunk
    return data


def _converse(host: str, port: int, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    with net_connect.create_connection((host, port), timeout) as raw:
        data = _receive(raw, b"", deadline, _greeting_done)
        if not _greeting_done(data):
            return data
        raw.sendall(b"EHLO " + HELO_NAME.encode("ascii") + b"\r\n")
        boundary = len(data)
        data += _receive(raw, b"", deadline, _reply_done)[: EHLO_LIMIT - boundary]
        with contextlib.suppress(OSError):
            raw.sendall(b"QUIT\r\n")
        return data


def observe_message_size_limit(
    host: str,
    *,
    port: int = EHLO_PORT,
    timeout: float = EHLO_TIMEOUT,
    clock: Clock = lambda: datetime.now(UTC),
) -> RunningObservation:
    """Measure the running message size limit; a failed or ambiguous measurement is Unknown, never a guess."""
    started_at = clock()
    try:
        value = parse_ehlo_size(_converse(host, port, timeout))
    except OSError, ValueError:
        value = None
    return RunningObservation(
        key=MESSAGE_SIZE_KEY,
        state="unknown" if value is None else "known",
        value=value,
        started_at=started_at,
        observed_at=clock(),
        source=SOURCE,
    )
