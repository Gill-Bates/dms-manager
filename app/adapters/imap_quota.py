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
import ssl
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import OperationStatus, Role
from app.adapters.imap_login import CA_FILE_ENV, DEFAULT_PORT
from app.adapters.net_connect import create_connection
from app.adapters.tls_trust import trusted_anchor, verifying_context
from app.adapters.version_declaration import HOST_ENV
from app.runtime.logging_throttle import EscalatingLog
from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot
from app.startup import parse_port

MASTER_FILE_ENV = "DMS_MANAGER_QUOTA_MASTER_FILE"
PORT_ENV = "DMS_MANAGER_QUOTA_IMAP_PORT"
TLS_HOSTNAME_ENV = "DMS_MANAGER_QUOTA_TLS_HOSTNAME"
TLS_DIR_ENV = "DMS_MANAGER_DMS_TLS_DIR"
MANAGED_DIR_ENV = "DMS_MANAGER_DMS_MANAGED_DIR"
# The wizard installs the chain here (app.provisioning.tls.CERT_FILE) and writes the certificate host name here.
TRUST_ANCHOR_FILE = "fullchain.pem"
HOSTNAME_VALUE_FILE = "start/OVERRIDE_HOSTNAME"
DEFAULT_HOST = "mailserver"
IMAP_TIMEOUT_SECONDS = 10.0
CACHE_SECONDS = 60.0
REASON_LOADING = "Quota usage is being read in the background"
REASON_NOT_PROVISIONED = "master account not provisioned"
REASON_CREDENTIAL = "master account credential unreadable"
REASON_NO_MAILBOXES = "mailbox list unavailable"
REASON_UNREACHABLE = "imap unreachable"
REASON_TLS = "imap tls handshake or certificate verification failed"
REASON_TLS_IDENTITY = "imap certificate host name unknown"
REASON_LOGIN = "master login rejected"
REASON_READ_FAILED = "quota read failed"
# Per-row reasons for a mailbox that stays unknown after a finished attempt.
ROW_NOT_YET_KNOWN = "Mailbox not yet known to the mail server"
ROW_QUERY_FAILED = "Quota query failed"
ROW_ADDRESS_UNSAFE = "Address cannot be queried over IMAP"
ROW_CONNECTION_LOST = "Connection to the mail server was lost during the read"
ROW_NOT_UNDERSTOOD = "Quota response not understood"
# The only commands this client may send; nothing that opens a mailbox or reads mail data.
ALLOWED_COMMANDS = frozenset({"CAPABILITY", "LOGIN", "GETQUOTAROOT", "LOGOUT"})
_KIB = 1024
_MAX_AUTH_FAILURES_BEFORE_SUCCESS = 2
_SAFE_ADDRESS = re.compile(r"^[^\x00-\x20\x7f\"\\*%]+$")
_STORAGE = re.compile(rb"\bSTORAGE\s+(\d+)(?:\s+(\d+))?", re.IGNORECASE)
_RESOURCE_LIST = re.compile(rb"\((?:\s*[A-Za-z]+\s+\d+\s+\d+)*\s*\)\s*$")
log = logging.getLogger("dms-manager.quota")
flaky_log = EscalatingLog(log)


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

    def __init__(self, reason: str = ROW_QUERY_FAILED) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ImapQuotaConfig:
    master_file: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    tls_hostname: str = ""
    timeout: float = IMAP_TIMEOUT_SECONDS
    cache_seconds: float = CACHE_SECONDS
    tls_dir: Path | None = None
    managed_dir: Path | None = None
    explicit_ca_file: Path | None = None

    @property
    def ca_file(self) -> Path | None:
        """The certificate file the wizard installed in the TLS mount; a trust anchor only when self-signed."""
        return None if self.tls_dir is None else self.tls_dir / TRUST_ANCHOR_FILE

    def certificate_hostname(self) -> str:
        """The name the IMAP certificate must carry: an explicit override, else the host name the wizard entered.

        This is not the network target (`host`, the Docker DNS name): connecting and verifying are separate.
        """
        if self.tls_hostname:
            return self.tls_hostname
        if self.managed_dir is None:
            return ""
        try:
            raw = (self.managed_dir / HOSTNAME_VALUE_FILE).read_text(encoding="ascii")
        except OSError, ValueError:
            return ""
        value = raw.strip()
        return value if value and value.isascii() and not any(char.isspace() for char in value) else ""


def config_from_environment(environ: Mapping[str, str]) -> ImapQuotaConfig | None:
    """None without DMS_MANAGER_QUOTA_MASTER_FILE: the feature is not configured at all."""
    master_file = environ.get(MASTER_FILE_ENV, "").strip()
    if not master_file:
        return None
    host = environ.get(HOST_ENV, "").strip() or DEFAULT_HOST
    port_text = environ.get(PORT_ENV, "").strip()
    port = parse_port(PORT_ENV, port_text) if port_text else DEFAULT_PORT
    return ImapQuotaConfig(
        Path(master_file),
        host,
        port,
        environ.get(TLS_HOSTNAME_ENV, "").strip(),
        tls_dir=_optional_path(environ.get(TLS_DIR_ENV, "")),
        managed_dir=_optional_path(environ.get(MANAGED_DIR_ENV, "")),
        explicit_ca_file=_optional_path(environ.get(CA_FILE_ENV, "")),
    )


def _optional_path(raw: str) -> Path | None:
    text = raw.strip()
    return Path(text) if text else None


class _GuardedImap(imaplib.IMAP4_SSL):
    """IMAP over implicit TLS with certificate checks against `tls_hostname` and a command allow-list."""

    def __init__(self, host: str, port: int, context: ssl.SSLContext, tls_hostname: str, timeout: float) -> None:
        self._tls_hostname = tls_hostname
        super().__init__(host, port, ssl_context=context, timeout=timeout)

    def open(self, host: str = "", port: int = DEFAULT_PORT, timeout: float | None = None) -> None:
        self.host = host
        self.port = port
        raw = create_connection((host, port), timeout)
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
        changed: Callable[[], None] = lambda: None,
    ) -> None:
        self._config = config
        self._list_addresses = list_addresses
        self._clock = clock
        self._background = background
        self._changed = changed
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._running = False
        self._cached: QuotaUsageSnapshot | None = None
        # The rows of the first read as they come in; shown only while there is no earlier result.
        self._partial: QuotaUsageSnapshot | None = None
        self._refresh_failed = False

    def read(self) -> QuotaUsageSnapshot:
        """The cached snapshot; with ``background`` a stale one is refreshed off the caller's thread, never awaited."""
        if self._background:
            return self._read_cached()
        return self._read_now()

    def _read_cached(self) -> QuotaUsageSnapshot:
        with self._state_lock:
            cached = self._cached
            partial = self._partial
            now = self._clock()
            start = not self._fresh(cached, now) and not self._running
            failed = self._refresh_failed
            if start:
                self._running = True
        if start:
            threading.Thread(target=self._refresh_in_background, name="quota-refresh", daemon=True).start()
        if cached is None:
            return partial or replace(_unavailable(now, REASON_LOADING), pending=True)
        if failed and cached.available and not self._fresh(cached, now):
            # The values stay readable but are no longer a current measurement.
            return replace(cached, stale_since=cached.observed_at)
        return cached

    def _refresh_in_background(self) -> None:
        before = _visible(self._cached)
        try:
            self._read_now()
        except Exception:
            log.warning("quota read failed in the background", exc_info=True)
            with self._state_lock:
                self._refresh_failed = True
                if self._cached is None:
                    # A first read that failed is a final result, never an endless "being read".
                    self._cached = _unavailable(self._clock(), REASON_READ_FAILED)
        finally:
            with self._state_lock:
                self._running = False
                self._partial = None
        if _visible(self._cached) != before:
            # Only what the dashboard shows counts, never the bare observation time.
            try:
                self._changed()
            except Exception:
                log.warning("quota change hint failed", exc_info=True)

    def _read_now(self) -> QuotaUsageSnapshot:
        with self._lock:
            now = self._clock()
            if self._fresh(self._cached, now):
                return self._cached
            credential = self._load_credential()
            if isinstance(credential, str):
                self._cached = _unavailable(now, credential)
                self._refresh_failed = False
                return self._cached
            started = time.monotonic()
            log.debug("quota read start host=%s port=%d", self._config.host, self._config.port)
            snapshot = self._collect(now, credential)
            log.debug(
                "quota read done host=%s port=%d available=%s mailboxes=%d reason=%s duration_ms=%d",
                self._config.host,
                self._config.port,
                snapshot.available,
                len(snapshot.mailboxes),
                snapshot.reason or "none",
                (time.monotonic() - started) * 1000,
            )
            with self._state_lock:
                self._cached = snapshot
                self._partial = None
            self._refresh_failed = False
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
        prepared = self._prepare_tls(now)
        if isinstance(prepared, QuotaUsageSnapshot):
            return prepared
        context, hostname = prepared
        self._publish_progress(now, [], addresses)
        results: list[MailboxQuotaUsage] = []
        succeeded = 0
        rejected = 0
        for position, address in enumerate(addresses):
            try:
                results.append(self._read_mailbox(context, credential, address, hostname))
                succeeded += 1
                rejected = 0
            except _LoginRejectedError:
                results.append(_unknown(address, ROW_NOT_YET_KNOWN))
                rejected += 1
                if succeeded == 0 and rejected >= _MAX_AUTH_FAILURES_BEFORE_SUCCESS:
                    return _unavailable(now, REASON_LOGIN)
            except _MailboxFailedError as error:
                results.append(_unknown(address, error.reason))
            except _ConnectionFailureError as error:
                if succeeded == 0:
                    return _unavailable(now, error.reason)
                results.extend(_unknown(rest, ROW_CONNECTION_LOST) for rest in addresses[position:])
                break
            self._publish_progress(now, results, addresses)
        if succeeded == 0 and addresses and rejected == len(addresses):
            return _unavailable(now, REASON_LOGIN)
        return QuotaUsageSnapshot(now, tuple(results), available=True, reason=None)

    def _publish_progress(self, now: datetime, read: Sequence[MailboxQuotaUsage], addresses: Sequence[str]) -> None:
        """Rows read so far plus every other mailbox as pending, only while no earlier result exists."""
        with self._state_lock:
            if self._cached is not None:
                return
            rest = (MailboxQuotaUsage(address, None, None, "pending") for address in addresses[len(read) :])
            self._partial = QuotaUsageSnapshot(now, (*read, *rest), available=True, reason=None, pending=True)

    def _prepare_tls(self, now: datetime) -> tuple[ssl.SSLContext, str] | QuotaUsageSnapshot:
        """The verifying context and the certificate host name, or the snapshot that says why neither is usable."""
        hostname = self._config.certificate_hostname()
        if not hostname:
            return _unavailable(now, REASON_TLS_IDENTITY)
        try:
            return self._tls_context(), hostname
        except OSError, ssl.SSLError:
            return _unavailable(now, REASON_TLS)

    def _tls_context(self) -> ssl.SSLContext:
        """Certificate and host name checks stay on; an explicit or self-signed anchor replaces the system CAs."""
        context = verifying_context(trusted_anchor(self._config.explicit_ca_file, self._config.ca_file))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    def _read_mailbox(
        self, context: ssl.SSLContext, credential: tuple[str, str], address: str, hostname: str
    ) -> MailboxQuotaUsage:
        if not _SAFE_ADDRESS.fullmatch(address):
            raise _MailboxFailedError(ROW_ADDRESS_UNSAFE)
        client = self._connect(context, hostname)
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

    def _connect_failed(self, what: str, error: BaseException) -> None:
        flaky_log.failure(f"quota-connect:{self._config.host}", "quota read: %s (%s)", what, type(error).__name__)

    def _connect(self, context: ssl.SSLContext, hostname: str) -> _GuardedImap:
        try:
            client = _GuardedImap(self._config.host, self._config.port, context, hostname, self._config.timeout)
        except ssl.SSLError as error:
            self._connect_failed("TLS to the IMAP endpoint failed", error)
            raise _ConnectionFailureError(REASON_TLS) from error
        except (OSError, imaplib.IMAP4.error, imaplib.IMAP4.abort) as error:
            self._connect_failed("IMAP endpoint unreachable", error)
            raise _ConnectionFailureError(REASON_UNREACHABLE) from error
        flaky_log.success(f"quota-connect:{self._config.host}", "quota read: IMAP endpoint reachable")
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


def _visible(snapshot: QuotaUsageSnapshot | None) -> tuple[object, ...] | None:
    """The part of a snapshot a reader of the dashboard can see."""
    return None if snapshot is None else (snapshot.available, snapshot.reason, snapshot.mailboxes)


def _usage(address: str, quota_lines: Sequence[bytes | None]) -> MailboxQuotaUsage:
    for line in quota_lines:
        if not line:
            continue
        # A QUOTA line that is no resource list says nothing about the limit; it must not read as "no limit".
        if _RESOURCE_LIST.search(line) is None:
            return _unknown(address, ROW_NOT_UNDERSTOOD)
        match = _STORAGE.search(line)
        if match is None:
            continue
        used = int(match.group(1)) * _KIB
        limit = int(match.group(2) or 0) * _KIB
        if limit == 0:
            return MailboxQuotaUsage(address, used, None, "unlimited")
        return MailboxQuotaUsage(address, used, limit, "ok")
    return MailboxQuotaUsage(address, None, None, "unlimited")


def _unknown(address: str, reason: str) -> MailboxQuotaUsage:
    return MailboxQuotaUsage(address, None, None, "unknown", reason)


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
