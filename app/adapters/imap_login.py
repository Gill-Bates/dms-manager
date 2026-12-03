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

from cryptography import x509

from app.adapters.net_connect import IMAP4TLS
from app.startup import parse_port

HOST_ENV = "DMS_MANAGER_DMS_HOST"
PORT_ENV = "DMS_MANAGER_IMAP_PORT"
TLS_HOSTNAME_ENV = "DMS_MANAGER_IMAP_TLS_HOSTNAME"
CA_FILE_ENV = "DMS_MANAGER_IMAP_CA_FILE"
TLS_DIR_ENV = "DMS_MANAGER_DMS_TLS_DIR"
MANAGED_DIR_ENV = "DMS_MANAGER_DMS_MANAGED_DIR"
CERTIFICATE_FILE = "fullchain.pem"
HOSTNAME_VALUE_FILE = "start/OVERRIDE_HOSTNAME"
DEFAULT_PORT = 993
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
    tls_dir: Path | None = None
    managed_dir: Path | None = None

    def trust(self) -> tuple[Path | None, str] | None:
        """Trust anchor and certificate name to verify against, or None when the managed certificate cannot be used.

        An explicit CA file wins. Otherwise a self-signed certificate installed by the wizard is trusted as the
        only anchor and checked against the name it carries; any other chain keeps the system CAs.
        """
        if self.ca_file is not None:
            return self.ca_file, self.tls_hostname or self.host
        installed = None if self.tls_dir is None else self.tls_dir / CERTIFICATE_FILE
        if installed is None or not _is_self_signed(installed):
            return None, self.tls_hostname or self.host
        name = self.tls_hostname or self._wizard_hostname()
        return (installed, name) if name else None

    def _wizard_hostname(self) -> str:
        if self.managed_dir is None:
            return ""
        try:
            value = (self.managed_dir / HOSTNAME_VALUE_FILE).read_text(encoding="ascii").strip()
        except OSError, ValueError:
            return ""
        return value if value.isascii() and not any(char.isspace() for char in value) else ""


def _is_self_signed(path: Path) -> bool:
    try:
        leaf = x509.load_pem_x509_certificate(path.read_bytes())
    except OSError, ValueError:
        return False
    return leaf.issuer == leaf.subject


def config_from_environment(environ: Mapping[str, str]) -> ImapLoginConfig | None:
    """None without a DMS host: nothing to log in to."""
    host = environ.get(HOST_ENV, "").strip()
    if not host:
        return None
    port_text = environ.get(PORT_ENV, "").strip()
    port = parse_port(PORT_ENV, port_text) if port_text else DEFAULT_PORT
    ca_file = environ.get(CA_FILE_ENV, "").strip()
    return ImapLoginConfig(
        host,
        port,
        environ.get(TLS_HOSTNAME_ENV, "").strip(),
        Path(ca_file) if ca_file else None,
        tls_dir=_optional_path(environ.get(TLS_DIR_ENV, "")),
        managed_dir=_optional_path(environ.get(MANAGED_DIR_ENV, "")),
    )


def _optional_path(raw: str) -> Path | None:
    text = raw.strip()
    return Path(text) if text else None


class _GuardedImap(IMAP4TLS):
    def __init__(self, config: ImapLoginConfig, context: ssl.SSLContext, tls_hostname: str) -> None:
        super().__init__(
            config.host, config.port, tls_hostname=tls_hostname, ssl_context=context, timeout=config.timeout
        )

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
            trust = self._config.trust()
            if trust is None:
                return None
            ca_file, tls_hostname = trust
            context = ssl.create_default_context(cafile=None if ca_file is None else str(ca_file))
            client = _GuardedImap(self._config, context, tls_hostname)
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
