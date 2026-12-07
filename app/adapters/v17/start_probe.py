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

import logging
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.adapters import net_connect
from app.adapters.version_declaration import HELO_NAME
from app.runtime.logging_throttle import EscalatingLog
from app.schemas.domain import SettingScalar

# Gate SS-02 (17.0.0): port 25 and port 587 both answer `250-SIZE <n>`; port 25 is the observation port.
EHLO_PORT = 25
EHLO_TIMEOUT = 15.0  # postscreen delays the greeting of a new client
EHLO_LIMIT = 4096
# One conversation serves every consumer of port 25 within this window; a failure is shared for less than the
# shortest failed-probe retry (2 s), so a retry is never held back.
REUSE_SECONDS = 5.0
FAILURE_SHARE_SECONDS = 1.0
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


logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)


def _converse(host: str, port: int, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    with net_connect.create_connection((host, port), timeout) as raw:
        data = _receive(raw, b"", deadline, _greeting_done)
        if not _greeting_done(data):
            return data
        raw.sendall(b"EHLO " + HELO_NAME.encode("ascii") + b"\r\n")
        boundary = len(data)
        data += _receive(raw, b"", deadline, _reply_done)[: EHLO_LIMIT - boundary]
        net_connect.end_conversation(raw, b"QUIT\r\n")
        return data


def ehlo_verdict(data: bytes) -> str | None:
    """None when the conversation shows a final 220 greeting and a complete 250 EHLO reply, else why not."""
    if _reply_texts(data) is not None:
        return None
    final = next((line for line in _lines(data) if not line.startswith(b"220-")), None)
    if final is None:
        return "No final greeting"
    if not final.startswith(b"220 "):
        return f"Greeting {final[:3].decode('ascii', 'replace')}"
    return "EHLO not answered with 250"


class EhloConversation:
    """The port 25 greeting and EHLO reply, read once for every consumer within a short window.

    The start probe and the SMTP liveness check need the same conversation. A failure is shared only for a
    moment, so it never delays the retry of a failed probe; callers are served one at a time.
    """

    def __init__(
        self,
        host: str,
        *,
        port: int = EHLO_PORT,
        timeout: float = EHLO_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
        converse: Callable[[str, int, float], bytes] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._clock = clock
        self._converse = _converse if converse is None else converse
        self._lock = threading.Lock()
        self._result: tuple[bytes, datetime, datetime] | None = None
        self._error: OSError | ValueError | None = None
        self._at = 0.0

    def read(self) -> bytes:
        """The conversation bytes; raises the OSError or ValueError of the connection that produced them."""
        return self.read_timed()[0]

    def read_timed(self) -> tuple[bytes, datetime, datetime]:
        """The conversation bytes with the wall-clock start and end of the conversation that produced them."""
        with self._lock:
            age = self._clock() - self._at
            if self._result is not None and age <= REUSE_SECONDS:
                logger.debug("ehlo conversation reused host=%s port=%s age_ms=%d", self.host, self.port, age * 1000)
                return self._result
            if self._error is not None and age <= FAILURE_SHARE_SECONDS:
                logger.debug("ehlo conversation failure shared host=%s port=%s", self.host, self.port)
                raise self._error
            self._result, self._error = None, None
            began = datetime.now(UTC)
            try:
                data = self._converse(self.host, self.port, self.timeout)
            except (OSError, ValueError) as error:
                self._error = error
                raise
            finally:
                self._at = self._clock()
            self._result = (data, began, datetime.now(UTC))
            return self._result


def observe_message_size_limit(
    host: str,
    *,
    port: int = EHLO_PORT,
    timeout: float = EHLO_TIMEOUT,
    clock: Clock = lambda: datetime.now(UTC),
    conversation: EhloConversation | None = None,
) -> RunningObservation:
    """Measure the running message size limit; a failed or ambiguous measurement is Unknown, never a guess."""
    started_at = clock()
    observed_at: datetime | None = None
    began = time.monotonic()
    key = f"start-probe:{host}:{port}"
    logger.debug("start probe start protocol=smtp host=%s port=%s timeout_s=%.1f", host, port, timeout)
    try:
        if conversation is None:
            data = _converse(host, port, timeout)
        else:
            # A reused conversation may predate this call; only its own span can prove the reading's time.
            data, started_at, observed_at = conversation.read_timed()
        value = parse_ehlo_size(data)
    except OSError, ValueError:
        value = None
    duration_ms = (time.monotonic() - began) * 1000
    if value is None:
        flaky_log.failure(
            key, "start probe failed protocol=smtp host=%s port=%s duration_ms=%d", host, port, duration_ms
        )
    elif not flaky_log.success(key, "start probe protocol=smtp host=%s port=%s", host, port):
        logger.debug(
            "start probe done protocol=smtp host=%s port=%s size_known=yes duration_ms=%d", host, port, duration_ms
        )
    return RunningObservation(
        key=MESSAGE_SIZE_KEY,
        state="unknown" if value is None else "known",
        value=value,
        started_at=started_at,
        observed_at=observed_at or clock(),
        source=SOURCE,
    )
