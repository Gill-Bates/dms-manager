#!/usr/bin/env python3
#
# app/adapters/imap_quota.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Quota usage per mailbox over IMAP with the Dovecot master account (Requirements 12.12, 17.6, 22.4).
The reader logs in as `<mailbox>*<master>` over implicit TLS and issues GETQUOTAROOT INBOX; it never
selects a mailbox and reads no mail data. IMAP forbids a second LOGIN on one session, so each mailbox
gets its own short connection, one after the other. The master credential is never logged.
"""

from __future__ import annotations

import contextlib
import imaplib
import json
import logging
import re
import socket
import ssl
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import OperationStatus, Role
from app.adapters.version_declaration import HOST_ENV
from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot

MASTER_FILE_ENV = "DMS_MANAGER_QUOTA_MASTER_FILE"
PORT_ENV = "DMS_MANAGER_QUOTA_IMAP_PORT"
TLS_HOSTNAME_ENV = "DMS_MANAGER_QUOTA_TLS_HOSTNAME"
CA_FILE_NAME = "imap-ca.pem"
DEFAULT_HOST = "mailserver"
DEFAULT_PORT = 993
IMAP_TIMEOUT_SECONDS = 10.0
CACHE_SECONDS = 60.0
REASON_LOADING = "Quota-Verbrauch wird im Hintergrund gelesen"
REASON_NOT_PROVISIONED = "master account not provisioned"
REASON_CREDENTIAL = "master account credential unreadable"
REASON_NO_MAILBOXES = "mailbox list unavailable"
REASON_UNREACHABLE = "imap unreachable"
REASON_TLS = "imap tls handshake or certificate verification failed"
REASON_LOGIN = "master login rejected"
# The only commands this client may send; nothing that opens a mailbox or reads mail data.
ALLOWED_COMMANDS = frozenset({"CAPABILITY", "LOGIN", "GETQUOTAROOT", "LOGOUT"})
_KIB = 1024
_MAX_AUTH_FAILURES_BEFORE_SUCCESS = 2
_SAFE_ADDRESS = re.compile(r"^[^\x00-\x20\x7f\"\\*%]+$")
_STORAGE = re.compile(rb"\bSTORAGE\s+(\d+)(?:\s+(\d+))?", re.IGNORECASE)
log = logging.getLogger("dms-manager.quota")


class ImapCommandNotAllowedError(RuntimeError):
    """A command outside ALLOWED_COMMANDS was requested; nothing was sent."""


class _ConnectionFailureError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _LoginRejectedError(Exception):
    """The server refused the master login for this mailbox."""


class _MailboxFailedError(Exception):
    """This mailbox could not be read; the others are still tried."""


@dataclass(frozen=True)
class ImapQuotaConfig:
    master_file: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    tls_hostname: str = DEFAULT_HOST
    timeout: float = IMAP_TIMEOUT_SECONDS
    cache_seconds: float = CACHE_SECONDS

    @property
    def ca_file(self) -> Path:
        """The public trust anchor next to the credential; absent when the certificate chains to a public CA."""
        return self.master_file.parent / CA_FILE_NAME


def config_from_environment(environ: Mapping[str, str]) -> ImapQuotaConfig | None:
    """None without DMS_MANAGER_QUOTA_MASTER_FILE: the feature is not configured at all."""
    master_file = environ.get(MASTER_FILE_ENV, "").strip()
    if not master_file:
        return None
    host = environ.get(HOST_ENV, "").strip() or DEFAULT_HOST
    try:
        port = int(environ.get(PORT_ENV, "").strip() or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    return ImapQuotaConfig(Path(master_file), host, port, environ.get(TLS_HOSTNAME_ENV, "").strip() or host)


class _GuardedImap(imaplib.IMAP4_SSL):
    """IMAP over implicit TLS with certificate checks against `tls_hostname` and a command allow-list."""

    def __init__(self, host: str, port: int, context: ssl.SSLContext, tls_hostname: str, timeout: float) -> None:
        self._tls_hostname = tls_hostname
        super().__init__(host, port, ssl_context=context, timeout=timeout)

    def open(self, host: str = "", port: int = DEFAULT_PORT, timeout: float | None = None) -> None:
        self.host = host
        self.port = port
        raw = socket.create_connection((host, port), timeout)
        try:
            self.sock = self.ssl_context.wrap_socket(raw, server_hostname=self._tls_hostname)
        except BaseException:
            raw.close()
            raise
        self._file = self.sock.makefile("rb")

    def _command(self, name: str, *args: object) -> str:
        if name.upper() not in ALLOWED_COMMANDS:
            message = f"IMAP command {name.upper()} is not allowed"
            raise ImapCommandNotAllowedError(message)
        return super()._command(name, *args)

    def master_login(self, mailbox: str, master: str, password: str) -> None:
        typ, data = self._simple_command("LOGIN", self._quote(f"{mailbox}*{master}"), self._quote(password))
        if typ != "OK":
            raise self.error(data[-1].decode("utf-8", "replace") if data and data[-1] else "login failed")
        self.state = "AUTH"


class ImapQuotaUsageReader:
    """QuotaUsageSource over the Dovecot master account; the result is cached to protect DMS."""

    def __init__(
        self,
        config: ImapQuotaConfig,
        list_addresses: Callable[[], Sequence[str] | None],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        background: bool = False,
    ) -> None:
        self._config = config
        self._list_addresses = list_addresses
        self._clock = clock
        self._background = background
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._running = False
        self._cached: QuotaUsageSnapshot | None = None

    def read(self) -> QuotaUsageSnapshot:
        """The cached snapshot; with ``background`` a stale one is refreshed off the caller's thread, never awaited."""
        if self._background:
            return self._read_cached()
        return self._read_now()

    def _read_cached(self) -> QuotaUsageSnapshot:
        with self._state_lock:
            cached = self._cached
            now = self._clock()
            start = not self._fresh(cached, now) and not self._running
            if start:
                self._running = True
        if start:
            threading.Thread(target=self._refresh_in_background, name="quota-refresh", daemon=True).start()
        return cached if cached is not None else _unavailable(now, REASON_LOADING)

    def _refresh_in_background(self) -> None:
        try:
            self._read_now()
        except Exception:
            log.warning("quota read failed in the background", exc_info=True)
        finally:
            with self._state_lock:
                self._running = False

    def _read_now(self) -> QuotaUsageSnapshot:
        with self._lock:
            now = self._clock()
            if self._fresh(self._cached, now):
                return self._cached
            credential = self._load_credential()
            if isinstance(credential, str):
                return _unavailable(now, credential)
            snapshot = self._collect(now, credential)
            self._cached = snapshot
            return snapshot

    def _fresh(self, snapshot: QuotaUsageSnapshot | None, now: datetime) -> bool:
        return snapshot is not None and now - snapshot.observed_at < timedelta(seconds=self._config.cache_seconds)

    def _load_credential(self) -> tuple[str, str] | str:
        try:
            raw = self._config.master_file.read_bytes()
        except FileNotFoundError:
            return REASON_NOT_PROVISIONED
        except OSError:
            return REASON_CREDENTIAL
        try:
            data = json.loads(raw)
            username, password = data["username"], data["password"]
        except ValueError, KeyError, TypeError:
            return REASON_CREDENTIAL
        if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
            return REASON_CREDENTIAL
        return username, password

    def _collect(self, now: datetime, credential: tuple[str, str]) -> QuotaUsageSnapshot:
        addresses = self._list_addresses()
        if addresses is None:
            return _unavailable(now, REASON_NO_MAILBOXES)
        try:
            context = self._tls_context()
        except OSError, ssl.SSLError:
            return _unavailable(now, REASON_TLS)
        results: list[MailboxQuotaUsage] = []
        succeeded = 0
        rejected = 0
        for position, address in enumerate(addresses):
            try:
                results.append(self._read_mailbox(context, credential, address))
                succeeded += 1
                rejected = 0
            except _LoginRejectedError:
                results.append(_unknown(address))
                rejected += 1
                if succeeded == 0 and rejected >= _MAX_AUTH_FAILURES_BEFORE_SUCCESS:
                    return _unavailable(now, REASON_LOGIN)
            except _MailboxFailedError:
                results.append(_unknown(address))
            except _ConnectionFailureError as error:
                if succeeded == 0:
                    return _unavailable(now, error.reason)
                results.extend(_unknown(rest) for rest in addresses[position:])
                break
        if succeeded == 0 and addresses and rejected == len(addresses):
            return _unavailable(now, REASON_LOGIN)
        return QuotaUsageSnapshot(now, tuple(results), available=True, reason=None)

    def _tls_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context(
            cafile=str(self._config.ca_file) if self._config.ca_file.is_file() else None
        )
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    def _read_mailbox(self, context: ssl.SSLContext, credential: tuple[str, str], address: str) -> MailboxQuotaUsage:
        if not _SAFE_ADDRESS.fullmatch(address):
            raise _MailboxFailedError
        client = self._connect(context)
        try:
            self._login(client, address, credential)
            try:
                typ, parts = client.getquotaroot("INBOX")
            except (imaplib.IMAP4.error, imaplib.IMAP4.abort, OSError) as error:
                raise _MailboxFailedError from error
            if typ != "OK":
                raise _MailboxFailedError
            return _usage(address, parts[1] if len(parts) > 1 else [])
        finally:
            _logout(client)

    def _connect(self, context: ssl.SSLContext) -> _GuardedImap:
        try:
            client = _GuardedImap(
                self._config.host, self._config.port, context, self._config.tls_hostname, self._config.timeout
            )
        except ssl.SSLError as error:
            log.warning("quota read: TLS to the IMAP endpoint failed (%s)", type(error).__name__)
            raise _ConnectionFailureError(REASON_TLS) from error
        except (OSError, imaplib.IMAP4.error, imaplib.IMAP4.abort) as error:
            log.warning("quota read: IMAP endpoint unreachable (%s)", type(error).__name__)
            raise _ConnectionFailureError(REASON_UNREACHABLE) from error
        if client.state != "NONAUTH":
            # A server that claims to be authenticated already must never receive the master password.
            _logout(client)
            raise _ConnectionFailureError(REASON_UNREACHABLE)
        return client

    def _login(self, client: _GuardedImap, address: str, credential: tuple[str, str]) -> None:
        try:
            client.master_login(address, *credential)
        except imaplib.IMAP4.error as error:
            raise _LoginRejectedError from error
        except (imaplib.IMAP4.abort, OSError) as error:
            raise _MailboxFailedError from error


def _usage(address: str, quota_lines: Sequence[bytes | None]) -> MailboxQuotaUsage:
    for line in quota_lines:
        if not line:
            continue
        match = _STORAGE.search(line)
        if match is None:
            continue
        used = int(match.group(1)) * _KIB
        limit = int(match.group(2) or 0) * _KIB
        if limit == 0:
            return MailboxQuotaUsage(address, used, None, "unlimited")
        return MailboxQuotaUsage(address, used, limit, "ok")
    return MailboxQuotaUsage(address, None, None, "unlimited")


def _unknown(address: str) -> MailboxQuotaUsage:
    return MailboxQuotaUsage(address, None, None, "unknown")


def _unavailable(observed_at: datetime, reason: str) -> QuotaUsageSnapshot:
    return QuotaUsageSnapshot(observed_at, (), available=False, reason=reason)


def _logout(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except imaplib.IMAP4.error, imaplib.IMAP4.abort, OSError:
        with contextlib.suppress(OSError):
            client.shutdown()


def mailbox_lister(adapter: DmsAdapter) -> Callable[[], list[str] | None]:
    """The mailbox addresses the adapter lists; None when the listing fails."""

    def list_addresses() -> list[str] | None:
        result = adapter.run_operation(OperationCall(operation="list-mailboxes", role=Role.READ_ONLY))
        if result.status is not OperationStatus.SUCCEEDED:
            return None
        return [box.address for box in result.data]

    return list_addresses
