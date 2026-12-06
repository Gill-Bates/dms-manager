#!/usr/bin/env python3
#
# app/adapters/v17/sources.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read-only sources of DmsAdapterV17 proven by the gate: the Rspamd controller (operation 7) and the shared log volume.

The controller password is a secret read from a file at every call (a Docker or Compose secret); it never
appears in the compose files, in logs, in results or in error messages. The log files are opened read-only;
read() returns the selected lines unchanged, bounded by max_lines, and counters are integers.
"""

from __future__ import annotations

import http.client
import json
import os
import re
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.adapters import net_connect
from app.adapters.base import TechnicalError
from app.adapters.contract import LogTail, SpamStatistics
from app.adapters.log_tail import tail_file
from app.adapters.stale_cache import CachedRspamd
from app.adapters.v17.logcursor import CursorState, CursorStore, IncrementalLogCounter
from app.adapters.v17.queue import QueueSource
from app.adapters.v17.service_probe import StartProfile
from app.adapters.v17.start_probe import RunningObservation
from app.startup import parse_port

PASSWORD_FILE_ENV = "DMS_MANAGER_RSPAMD_PASSWORD_FILE"  # noqa: S105 - the name of the variable, not a secret
RSPAMD_HOST_ENV = "DMS_MANAGER_RSPAMD_HOST"
RSPAMD_PORT_ENV = "DMS_MANAGER_RSPAMD_PORT"
LOG_DIR_ENV = "DMS_MANAGER_DMS_LOG_DIR"
CONTROLLER_PORT = 11334
CONTROLLER_TIMEOUT = 5.0
# Rspamd actions that end in a rejection or in the Junk folder; "no action" and "greylist" do not.
JUNK_ACTIONS = ("reject", "add header", "rewrite subject")
TAIL_BLOCK = 1024 * 1024

_CATEGORY_FILES = {"smtp": "mail.log", "imap": "mail.log", "security": "mail.log", "spam": "rspamd.log"}
_CATEGORY_PATTERNS = {
    "smtp": re.compile(r"postfix/(?:smtpd|smtp|lmtp)\["),
    "imap": re.compile(r"dovecot: imap-login:"),
    "security": re.compile(r"authentication failed|auth failed", re.IGNORECASE),
}


@dataclass(frozen=True)
class V17Sources:
    rspamd: RspamdController | CachedRspamd | None = None
    logs: MailLogs | None = None
    queue: QueueSource | None = None
    profile: StartProfile | None = None
    running: Callable[[], RunningObservation] | None = None


class RspamdController:
    """GET /stat of the controller inside the internal network, authenticated with the password file."""

    def __init__(self, host: str, password_file: Path, port: int = CONTROLLER_PORT) -> None:
        self._host = host
        self._password_file = password_file
        self._port = port

    @property
    def port(self) -> int:
        return self._port

    def statistics(self) -> SpamStatistics:
        try:
            password = self._password_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise TechnicalError("interface_unreachable", "controller password file unreadable") from None
        if not password:
            raise TechnicalError("interface_unreachable", "controller password file is empty")
        connection = net_connect.HTTPConnection(self._host, self._port, timeout=CONTROLLER_TIMEOUT)
        try:
            connection.request("GET", "/stat", headers={"Password": password})
            response = connection.getresponse()
            body = response.read(1024 * 1024)
        except TimeoutError:
            raise TechnicalError("timeout", "controller did not answer") from None
        except OSError, http.client.HTTPException:
            raise TechnicalError("interface_unreachable", "controller not reachable") from None
        finally:
            connection.close()
        if response.status != http.HTTPStatus.OK:
            raise TechnicalError("interface_unreachable", f"controller answered {response.status}")
        return _statistics(body)


def _statistics(body: bytes) -> SpamStatistics:
    try:
        data = json.loads(body)
        scanned = data["scanned"]
        actions = {str(name): count for name, count in data["actions"].items()}
    except ValueError, KeyError, TypeError, AttributeError:
        raise TechnicalError("unexpected_response", "controller statistics have an unexpected shape") from None
    if not all(_is_counter(count) for count in (scanned, *actions.values())):
        raise TechnicalError("unexpected_response", "controller statistics have an unexpected shape")
    return SpamStatistics(scanned=scanned, actions=actions)


def _is_counter(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def junk_count(statistics: SpamStatistics) -> int:
    return sum(statistics.actions.get(name, 0) for name in JUNK_ACTIONS)


class MailLogs:
    """The shared log volume, read-only; ``mail.log`` serves smtp, imap and security, ``rspamd.log`` serves spam."""

    def __init__(self, directory: Path, store: CursorStore | None = None) -> None:
        self._directory = directory
        self._counter = IncrementalLogCounter(directory / "mail.log", store or _MemoryCursorStore())

    def use_cursor_store(self, store: CursorStore) -> None:
        """Keep the reader position and the cumulative counts in the manager's own state."""
        self._counter = IncrementalLogCounter(self._directory / "mail.log", store)

    def read(self, category: str, max_lines: int) -> list[str]:
        name = _CATEGORY_FILES.get(category)
        if name is None:
            raise TechnicalError("unexpected_response", "unknown log category")
        pattern = _CATEGORY_PATTERNS.get(category)
        lines: deque[str] = deque(maxlen=max_lines)
        try:
            with (self._directory / name).open("r", encoding="utf-8", errors="replace") as handle:
                size = os.fstat(handle.fileno()).st_size
                handle.seek(max(0, size - TAIL_BLOCK * 8))
                for line in handle:
                    text = line.rstrip("\n")
                    if pattern is None or pattern.search(text):
                        lines.append(text)
        except OSError:
            raise TechnicalError("interface_unreachable", f"{name} is not readable") from None
        return list(lines)

    def tail(self, category: str, position: str | None, max_lines: int) -> LogTail:
        name = _CATEGORY_FILES.get(category)
        if name is None:
            raise TechnicalError("unexpected_response", "unknown log category")
        pattern = _CATEGORY_PATTERNS.get(category)
        return tail_file(
            self._directory / name,
            position,
            lambda text: pattern is None or pattern.search(text) is not None,
            max_lines=max_lines,
        )

    def readable(self) -> bool:
        """Whether mail.log can be opened now; after a DMS restart it may be root-only (gate case log-access)."""
        try:
            with (self._directory / "mail.log").open("rb"):
                return True
        except OSError:
            return False

    def counters(self) -> Mapping[str, int]:
        """Monotonic cumulative event counts since the first sampling; only appended lines are read."""
        counts = dict(self._counter.poll())
        return {**counts, "inbound": counts["connections"], "outbound": counts["submitted"]}


class _MemoryCursorStore:
    def __init__(self) -> None:
        self._states: dict[str, CursorState] = {}

    def load(self, source: str) -> CursorState | None:
        return self._states.get(source)

    def save(self, source: str, state: CursorState) -> None:
        self._states[source] = state


def rspamd_endpoint(environ: Mapping[str, str], default_host: str) -> tuple[str, int]:
    """The controller host and port; the host defaults to the DMS host."""
    port_text = environ.get(RSPAMD_PORT_ENV, "").strip()
    port = parse_port(RSPAMD_PORT_ENV, port_text) if port_text else CONTROLLER_PORT
    return environ.get(RSPAMD_HOST_ENV, "").strip() or default_host, port


def rspamd_from_environment(environ: Mapping[str, str], default_host: str) -> RspamdController | None:
    password_file = environ.get(PASSWORD_FILE_ENV, "").strip()
    if not password_file:
        return None
    host, port = rspamd_endpoint(environ, default_host)
    return RspamdController(host, Path(password_file), port)


def logs_from_environment(environ: Mapping[str, str]) -> MailLogs | None:
    directory = environ.get(LOG_DIR_ENV, "").strip()
    return MailLogs(Path(directory)) if directory else None
