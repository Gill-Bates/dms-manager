#!/usr/bin/env python3
#
# app/adapters/v17/service_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Protocol-level liveness checks of the DMS 17 mail services and the service profile they depend on.

An open TCP port proves nothing here: a check is active only after a valid protocol answer (SMTP 220
greeting and EHLO 250, IMAPS welcome line over TLS, Rspamd ping). Only a refused connection is proof of
an outage; a timeout, a reset, a TLS error or an unexpected answer stays unknown. No check sends a credential.
"""

from __future__ import annotations

import contextlib
import functools
import http
import http.client
import imaplib
import logging
import os
import smtplib
import ssl
import stat
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.adapters import net_connect
from app.adapters.v17.definitions import PROGRAM_CHECK_PREFIX, SERVICE_ENV, SERVICE_PROGRAM
from app.adapters.v17.start_probe import EhloConversation, ehlo_verdict
from app.adapters.v17.start_set import START_VALUE_DIR
from app.adapters.version_declaration import HELO_NAME
from app.executor_link import ExecutorError
from app.runtime.logging_throttle import EscalatingLog

SMTP_PORT = 25
EHLO_OK = 250
SUBMISSION_PORT = 587
IMAPS_PORT = 993
SMTP_TIMEOUT = 15.0  # postscreen delays the greeting
SERVICE_TIMEOUT = 5.0
# Off by default, so a refused connection is a normal answer for these.
OPTIONAL_LISTENERS = {"pop3": 995, "managesieve": 4190}
PROFILE_VALUE_LIMIT = 16
ACTIVE = "active"
INACTIVE = "inactive"
UNKNOWN = "unknown"
_RSPAMD_VARIABLE = SERVICE_ENV["rspamd"]
# Supervisord state to the check state and detail; STARTING, STOPPING and UNKNOWN are not a settled answer.
_PROGRAM_STATES = {
    "RUNNING": (ACTIVE, "Supervisord: RUNNING"),
    "STOPPED": (INACTIVE, "Supervisord: STOPPED"),
    "EXITED": (INACTIVE, "Supervisord: EXITED"),
    "FATAL": (INACTIVE, "Supervisord: FATAL (failed)"),
    "BACKOFF": (INACTIVE, "Supervisord: BACKOFF (failed)"),
}


@dataclass(frozen=True)
class ServiceCheck:
    """One finished check: its state, the UTC time it finished and a short English detail."""

    state: str
    checked_at: datetime
    detail: str


type Clock = Callable[[], datetime]


logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)


def _logged[**P](probe: Callable[P, tuple[str, str]]) -> Callable[P, tuple[str, str]]:
    """Log every service probe: start, outcome and duration; a probe that does not answer is flaky."""
    name = probe.__name__

    @functools.wraps(probe)
    def run(*args: P.args, **kwargs: P.kwargs) -> tuple[str, str]:
        host = args[0] if args else kwargs.get("host")
        port = kwargs.get("port", args[1] if len(args) > 1 else "default")
        started = time.monotonic()
        logger.debug("service probe start probe=%s host=%s port=%s", name, host, port)
        state, detail = probe(*args, **kwargs)
        duration_ms = (time.monotonic() - started) * 1000
        key = f"service-probe:{name}:{host}:{port}"
        if state == ACTIVE:
            if not flaky_log.success(key, "service probe %s host=%s port=%s", name, host, port):
                logger.debug(
                    "service probe done probe=%s host=%s port=%s state=%s duration_ms=%d",
                    name,
                    host,
                    port,
                    state,
                    duration_ms,
                )
        else:
            flaky_log.failure(
                key,
                "service probe failed probe=%s host=%s port=%s state=%s detail=%s duration_ms=%d",
                name,
                host,
                port,
                state,
                detail,
                duration_ms,
            )
        return state, detail

    return run


def _now() -> datetime:
    return datetime.now(UTC)


def _unknown(error: BaseException, timeout: float) -> tuple[str, str]:
    if isinstance(error, TimeoutError) or isinstance(error.__context__, TimeoutError):
        return UNKNOWN, f"No answer within {timeout:g} s"
    return UNKNOWN, f"No usable answer ({type(error).__name__})"


def _starttls_failure(client: smtplib.SMTP) -> str | None:
    """Why the STARTTLS handshake did not complete, or None when it did."""
    if not client.has_extn("starttls"):
        return "STARTTLS not advertised"
    client.starttls(context=_liveness_context())
    return None if client.ehlo()[0] == EHLO_OK else "EHLO after STARTTLS failed"


def _smtp_like(host: str, port: int, *, timeout: float, require_starttls: bool) -> tuple[str, str]:
    try:
        with net_connect.SMTP(host, port, local_hostname=HELO_NAME, timeout=timeout) as client:
            code, _ = client.ehlo()
            failure = f"EHLO answered {code}" if code != EHLO_OK else None
            if failure is None and require_starttls:
                failure = _starttls_failure(client)
    except ConnectionRefusedError:
        return INACTIVE, "Connection refused"
    except smtplib.SMTPConnectError as error:
        return UNKNOWN, f"Greeting {error.smtp_code}"
    except (OSError, smtplib.SMTPException) as error:
        return _unknown(error, timeout)
    if failure is not None:
        return UNKNOWN, failure
    return ACTIVE, "220 greeting, EHLO 250 and STARTTLS handshake" if require_starttls else "220 greeting and EHLO 250"


def _smtp_shared(conversation: EhloConversation) -> tuple[str, str]:
    """The port 25 verdict from the conversation the start probe reads too, so one connection serves both."""
    try:
        data = conversation.read()
    except ConnectionRefusedError:
        return INACTIVE, "Connection refused"
    except (OSError, ValueError) as error:
        return _unknown(error, conversation.timeout)
    failure = ehlo_verdict(data)
    return (ACTIVE, "220 greeting and EHLO 250") if failure is None else (UNKNOWN, failure)


@_logged
def check_smtp(
    host: str,
    *,
    port: int = SMTP_PORT,
    timeout: float = SMTP_TIMEOUT,
    conversation: EhloConversation | None = None,
) -> tuple[str, str]:
    if conversation is not None:
        return _smtp_shared(conversation)
    return _smtp_like(host, port, timeout=timeout, require_starttls=False)


@_logged
def check_submission(host: str, *, port: int = SUBMISSION_PORT, timeout: float = SERVICE_TIMEOUT) -> tuple[str, str]:
    return _smtp_like(host, port, timeout=timeout, require_starttls=True)


def _liveness_context() -> ssl.SSLContext:
    # Liveness only: never a credential, so skipping trust is safe; certificate trust is checked by the TLS probe.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


@_logged
def check_imaps(host: str, *, port: int = IMAPS_PORT, timeout: float = SERVICE_TIMEOUT) -> tuple[str, str]:
    try:
        client = net_connect.IMAP4TLS(host, port, ssl_context=_liveness_context(), timeout=timeout)
    except ConnectionRefusedError:
        return INACTIVE, "Connection refused"
    except (OSError, imaplib.IMAP4.error) as error:
        return _unknown(error, timeout)
    try:
        welcome = bytes(client.welcome)
    finally:
        with contextlib.suppress(OSError, imaplib.IMAP4.error):
            client.logout()
    if welcome.startswith(b"* OK"):
        return ACTIVE, "TLS session and IMAP welcome"
    return UNKNOWN, "Unexpected IMAP welcome"


@_logged
def check_listener(host: str, port: int, *, timeout: float = SERVICE_TIMEOUT) -> tuple[str, str]:
    """A TCP connection only: it proves a listener, not a login."""
    try:
        with net_connect.create_connection((host, port), timeout=timeout):
            return ACTIVE, f"Port {port} accepts connections; login not tested"
    except ConnectionRefusedError:
        return INACTIVE, "Connection refused"
    except OSError as error:
        return _unknown(error, timeout)


@_logged
def check_rspamd_ping(host: str, port: int, *, timeout: float = SERVICE_TIMEOUT) -> tuple[str, str]:
    connection = net_connect.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("GET", "/ping")
        response = connection.getresponse()
        body = response.read(64)
    except ConnectionRefusedError:
        return INACTIVE, "Connection refused"
    except (OSError, http.client.HTTPException) as error:
        return _unknown(error, timeout)
    finally:
        connection.close()
    if response.status == http.HTTPStatus.OK and body.startswith(b"pong"):
        return ACTIVE, "Ping answered"
    return UNKNOWN, f"Unexpected ping answer {response.status}"


def has_failure(checks: Mapping[str, ServiceCheck]) -> bool:
    """Whether a network check is not active or a Supervisord answer is unsettled; a stopped program is no failure."""
    return any(
        check.state == UNKNOWN
        if name.startswith(PROGRAM_CHECK_PREFIX) or name in OPTIONAL_LISTENERS
        else check.state != ACTIVE
        for name, check in checks.items()
    )


class StartProfile:
    """Service switches in the start value files; the runtime handlers rewrite ENABLE_CLAMAV and ENABLE_POSTGREY.

    The manager only reads them, and None means unreadable. A switch is configuration, not the state of a service.
    """

    def __init__(self, managed_dir: Path) -> None:
        self._directory = managed_dir / START_VALUE_DIR

    def enabled(self, variable: str) -> bool | None:
        try:
            descriptor = os.open(self._directory / variable, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return None
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            raw = os.read(descriptor, PROFILE_VALUE_LIMIT + 1)
        except OSError:
            return None
        finally:
            os.close(descriptor)
        if len(raw) > PROFILE_VALUE_LIMIT:
            return None
        return {b"1": True, b"0": False}.get(raw.strip())


class MailServiceProbe:
    """Runs the network checks of the enabled services concurrently.

    Rspamd is checked when the profile enables it and unknown when its switch is unreadable.
    """

    def __init__(
        self,
        host: str,
        profile: StartProfile,
        *,
        rspamd: tuple[str, int],
        clock: Clock = _now,
        conversation: EhloConversation | None = None,
    ) -> None:
        self._conversation = conversation
        self._host = host
        self._profile = profile
        self._rspamd = rspamd
        self._clock = clock

    def __call__(self) -> Mapping[str, ServiceCheck]:
        checks: dict[str, Callable[[], tuple[str, str]]] = {
            "smtp": lambda: check_smtp(self._host, conversation=self._conversation),
            "submission": lambda: check_submission(self._host),
        }
        checks["imap"] = lambda: check_imaps(self._host)
        for name, port in OPTIONAL_LISTENERS.items():
            checks[name] = lambda port=port: check_listener(self._host, port)
        rspamd_enabled = self._profile.enabled(_RSPAMD_VARIABLE)
        if rspamd_enabled is True:
            rspamd_host, rspamd_port = self._rspamd
            checks["rspamd"] = lambda: check_rspamd_ping(rspamd_host, rspamd_port)
        elif rspamd_enabled is None:
            checks["rspamd"] = lambda: (UNKNOWN, "The Rspamd switch in the start profile cannot be read")
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {name: pool.submit(self._run, check) for name, check in checks.items()}
            return {name: future.result() for name, future in futures.items()}

    def _run(self, check: Callable[[], tuple[str, str]]) -> ServiceCheck:
        state, detail = check()
        return ServiceCheck(state, self._clock(), detail)


class ProgramProbe:
    """The Supervisord state of every mapped program through `read`; keys carry PROGRAM_CHECK_PREFIX."""

    def __init__(self, read: Callable[[], Mapping[str, str]], clock: Clock = _now) -> None:
        self._read = read
        self._clock = clock

    def __call__(self) -> Mapping[str, ServiceCheck]:
        """An unreadable or incomplete answer is unknown, never a guessed state."""
        try:
            states = self._read()
        except ExecutorError as error:
            logger.warning("Supervisord states not readable: %s", error)
            states = {}
        now = self._clock()
        checks: dict[str, ServiceCheck] = {}
        for program in sorted(set(SERVICE_PROGRAM.values())):
            reported = states.get(program)
            fallback = (UNKNOWN, "No Supervisord answer" if reported is None else f"Supervisord: {reported}")
            state, detail = _PROGRAM_STATES.get(reported or "", fallback)
            checks[PROGRAM_CHECK_PREFIX + program] = ServiceCheck(state, now, detail)
        return checks


def combined(*probes: Callable[[], Mapping[str, ServiceCheck]]) -> Callable[[], Mapping[str, ServiceCheck]]:
    """One probe round from several probes; a probe that raises fails the round."""

    def run() -> Mapping[str, ServiceCheck]:
        checks: dict[str, ServiceCheck] = {}
        for probe in probes:
            checks.update(probe())
        return checks

    return run
