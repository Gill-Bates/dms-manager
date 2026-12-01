#!/usr/bin/env python3
#
# app/adapters/imap_login.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Password verification by IMAP LOGIN over implicit TLS (Requirements 17, 43.11).

The manager knows the plaintext of a new or changed mailbox password only while it is staged, so the
Apply verifies the credential by logging in with exactly that password. The password is sent only
after a successful, verified TLS handshake, never logged, and leaves this module only as a verdict.
"""

from __future__ import annotations

import contextlib
import imaplib
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.startup import StartupError

HOST_ENV = "DMS_MANAGER_DMS_HOST"
PORT_ENV = "DMS_MANAGER_IMAP_PORT"
TLS_HOSTNAME_ENV = "DMS_MANAGER_IMAP_TLS_HOSTNAME"
CA_FILE_ENV = "DMS_MANAGER_IMAP_CA_FILE"
DEFAULT_PORT = 993
MIN_PORT = 1
MAX_PORT = 65535
DEFAULT_TIMEOUT = 10.0
# DMS reloads its account file by polling, so a fresh account may be refused for a short while.
DEFAULT_SETTLE_SECONDS = 20.0
_SETTLE_STEP = 2.0
_REJECTED = "AUTHENTICATIONFAILED"
# Only these commands are ever sent; nothing opens a mailbox or reads mail data.
_ALLOWED = frozenset({"CAPABILITY", "LOGIN", "LOGOUT"})


class ImapCommandNotAllowedError(RuntimeError):
    def __init__(self, name: str) -> None:
        super().__init__(f"IMAP command {name} is not allowed")


@dataclass(frozen=True)
class ImapLoginConfig:
    host: str
    port: int = DEFAULT_PORT
    tls_hostname: str = ""
    ca_file: Path | None = None
    timeout: float = DEFAULT_TIMEOUT
    settle_seconds: float = DEFAULT_SETTLE_SECONDS


def config_from_environment(environ: Mapping[str, str]) -> ImapLoginConfig | None:
    """None without a DMS host: nothing to log in to."""
    host = environ.get(HOST_ENV, "").strip()
    if not host:
        return None
    port = _port(environ.get(PORT_ENV, ""))
    ca_file = environ.get(CA_FILE_ENV, "").strip()
    return ImapLoginConfig(
        host,
        port,
        environ.get(TLS_HOSTNAME_ENV, "").strip() or host,
        Path(ca_file) if ca_file else None,
    )


def _port(raw: str) -> int:
    text = raw.strip()
    if not text:
        return DEFAULT_PORT
    if text.isascii() and text.isdigit() and MIN_PORT <= int(text) <= MAX_PORT:
        return int(text)
    message = f"{PORT_ENV} must be a TCP port from {MIN_PORT} to {MAX_PORT}"
    raise StartupError(message)


class _GuardedImap(imaplib.IMAP4_SSL):
    def __init__(self, config: ImapLoginConfig, context: ssl.SSLContext) -> None:
        self._tls_hostname = config.tls_hostname or config.host
        super().__init__(config.host, config.port, ssl_context=context, timeout=config.timeout)

    def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
        sock = imaplib.IMAP4._create_socket(self, timeout)  # noqa: SLF001 - the stdlib hook for the TLS wrap
        return self.ssl_context.wrap_socket(sock, server_hostname=self._tls_hostname)

    def _command(self, name: str, *args: object) -> str:
        if name.upper() not in _ALLOWED:
            raise ImapCommandNotAllowedError(name.upper())
        return super()._command(name, *args)


class ImapLoginVerifier:
    """``login(address, password)``: True accepted, False rejected, None when no answer could be had."""

    def __init__(
        self,
        config: ImapLoginConfig,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._sleep = sleep
        self._clock = clock

    def login(self, address: str, password: str) -> bool | None:
        deadline = self._clock() + self._config.settle_seconds
        while True:
            answer = self._attempt(address, password)
            if answer is not False or self._clock() >= deadline:
                return answer
            self._sleep(_SETTLE_STEP)

    def _attempt(self, address: str, password: str) -> bool | None:
        try:
            ca_file = self._config.ca_file
            context = ssl.create_default_context(cafile=None if ca_file is None else str(ca_file))
            client = _GuardedImap(self._config, context)
        except OSError, ssl.SSLError, imaplib.IMAP4.error:
            return None
        try:
            client.login(address, password)
        except imaplib.IMAP4.error as error:
            return False if _REJECTED in str(error).upper() else None
        except OSError:
            return None
        else:
            return True
        finally:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                client.logout()
