#!/usr/bin/env python3
#
# tools/integration-gate/runner/mail_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail protocol probes and managed file writes shared by the gate cases."""

import contextlib
import imaplib
import os
import re
import secrets
import smtplib
import ssl
import tempfile
import time
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path

from passlib.hash import sha512_crypt

from runner.core import CaseFailedError, Context

SMTP_PORT, SUBMISSION_PORT, SUBMISSIONS_PORT = 25, 587, 465
IMAP_PORT, IMAPS_PORT = 143, 993
RSPAMD_PORT = 11334
ACCOUNTS, VIRTUAL, REGEXP, QUOTAS = (
    "postfix-accounts.cf",
    "postfix-virtual.cf",
    "postfix-regexp.cf",
    "dovecot-quotas.cf",
)


HELO_NAME = "runner.example.test"
SMTP_OK, SMTP_AUTH_FAILED = 250, 535
# Name in the snakeoil certificate of the pinned DMS image; it does not carry the DMS hostname.
CERT_NAME = "localhost"
HASH_ROUNDS, SALT_SIZE = 210_000, 16
_STEP_TIMEOUT = 20.0
_POLL_INTERVAL = 1.0
# Time kept back so a missing effect is reported with its name, not as a bare case timeout.
REPORT_MARGIN = 5.0
_PROBE_ERRORS = (OSError, smtplib.SMTPException, imaplib.IMAP4.error)


class NoEffectError(CaseFailedError):
    def __init__(self, waited: float, what: str, last: str) -> None:
        super().__init__(f"no effect after {waited} s: {what}; last: {last}")


def _timeout(ctx: Context) -> float:
    return min(ctx.remaining(), _STEP_TIMEOUT)


class _PinnedContext(ssl.SSLContext):
    # Verification stays on; only the expected name differs from the connect address.
    def wrap_socket(self, sock, *args, **kwargs):
        kwargs["server_hostname"] = CERT_NAME
        return super().wrap_socket(sock, *args, **kwargs)


def tls_context(ctx: Context) -> ssl.SSLContext:
    """Trust exactly the certificate DMS presented first in this run (trust on first use)."""
    if "tls" not in ctx.state:
        pem = ssl.get_server_certificate((ctx.dms_host, IMAPS_PORT), timeout=_timeout(ctx))
        context = _PinnedContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=pem)
        ctx.state["tls"] = context
    return ctx.state["tls"]


def new_password(ctx: Context) -> str:
    password = secrets.token_urlsafe(18)
    ctx.secrets.add(password)
    return password


def password_hash(password: str) -> str:
    """Dovecot passdb value: SHA512-CRYPT with a random salt and fixed work factor."""
    hasher = sha512_crypt.using(rounds=HASH_ROUNDS, salt_size=SALT_SIZE)
    return "{SHA512-CRYPT}" + hasher.hash(password)


def read_lines(ctx: Context, name: str) -> list[str]:
    return (ctx.managed_dir / name).read_text(encoding="utf-8").splitlines()


def write_lines(ctx: Context, name: str, lines: list[str]) -> float:
    """Replace a managed file atomically (LF, 0644) and return the monotonic replace time."""
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(dir=ctx.managed_dir, prefix=".gate-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("".join(f"{line}\n" for line in lines))
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        Path(tmp_path).replace(ctx.managed_dir / name)
        tmp_path = None
        return time.monotonic()
    finally:
        if tmp_path is not None:
            with contextlib.suppress(FileNotFoundError):
                Path(tmp_path).unlink()


def set_entry(ctx: Context, name: str, key: str, line: str | None, separator: str) -> float:
    """Add, replace, or with ``line=None`` remove the entry of ``key`` in a managed file."""
    lines = [old for old in read_lines(ctx, name) if old.split(separator, 1)[0] != key]
    if line is not None:
        lines.append(line)
    return write_lines(ctx, name, lines)


def set_account(ctx: Context, address: str, password: str) -> float:
    line = f"{address}|{password_hash(password)}"
    return set_entry(ctx, ACCOUNTS, address, line, "|")


def wait_for(ctx: Context, what: str, probe: Callable[[], bool], *, since: float | None = None) -> float:
    """Poll until ``probe`` is true and return the seconds elapsed since ``since``.

    Raises:
        CaseFailedError: the effect did not appear within the case's time limit.
    """
    started = time.monotonic() if since is None else since
    last = "probe returned false"
    while True:
        try:
            if probe():
                return round(time.monotonic() - started, 1)
        except _PROBE_ERRORS as error:
            last = f"{type(error).__name__}: {error}"
        if ctx.remaining() <= REPORT_MARGIN:
            waited = round(time.monotonic() - started)
            raise NoEffectError(waited, what, last)
        time.sleep(_POLL_INTERVAL)


@contextlib.contextmanager
def imap_connection(ctx: Context):
    client = imaplib.IMAP4(ctx.dms_host, IMAP_PORT, timeout=_timeout(ctx))
    try:
        client.starttls(ssl_context=tls_context(ctx))
        yield client
    finally:
        with contextlib.suppress(OSError, imaplib.IMAP4.error):
            client.logout()


def imap_accepts(ctx: Context, user: str, password: str) -> bool:
    """True or False for accepted or rejected credentials; anything else raises."""
    with imap_connection(ctx) as client:
        try:
            client.login(user, password)
        except imaplib.IMAP4.error as error:
            if "AUTHENTICATIONFAILED" in str(error):
                return False
            raise
        return True


def smtp_accepts(ctx: Context, user: str, password: str) -> bool:
    """SMTP AUTH on the submission port, with the same contract as ``imap_accepts``."""
    with smtplib.SMTP(ctx.dms_host, SUBMISSION_PORT, local_hostname=HELO_NAME, timeout=_timeout(ctx)) as client:
        client.starttls(context=tls_context(ctx))
        try:
            client.login(user, password)
        except smtplib.SMTPAuthenticationError as error:
            if error.smtp_code == SMTP_AUTH_FAILED:
                return False
            raise
        return True


def recipient_reply(ctx: Context, recipient: str) -> int:
    """SMTP reply code of RCPT TO on port 25 with the null sender; no message is sent."""
    with smtplib.SMTP(ctx.dms_host, SMTP_PORT, local_hostname=HELO_NAME, timeout=_timeout(ctx)) as client:
        client.ehlo()
        client.mail("")
        return client.rcpt(recipient)[0]


def send_probe(ctx: Context, recipient: str) -> str:
    """Deliver a probe message over port 25 and return its unique subject.

    Raises:
        smtplib.SMTPException: DMS did not accept the message.
    """
    token = f"gate-{secrets.token_hex(8)}"
    message = EmailMessage()
    message["From"] = f"probe@{HELO_NAME}"
    message["To"] = recipient
    message["Subject"] = token
    message.set_content("integration gate delivery probe\n")
    with smtplib.SMTP(ctx.dms_host, SMTP_PORT, local_hostname=HELO_NAME, timeout=_timeout(ctx)) as client:
        client.send_message(message, from_addr="", to_addrs=[recipient])
    return token


def has_message(ctx: Context, user: str, password: str, subject: str) -> bool:
    with imap_connection(ctx) as client:
        client.login(user, password)
        client.select("INBOX", readonly=True)
        status, data = client.search(None, "HEADER", "Subject", f'"{subject}"')
        return status == "OK" and bool(data[0].split())


def storage_quota(ctx: Context, user: str, password: str) -> tuple[int, int] | None:
    """STORAGE usage and limit in KiB from GETQUOTAROOT, or None if DMS reports no limit."""
    with imap_connection(ctx) as client:
        client.login(user, password)
        _status, data = client.getquotaroot("INBOX")
    found = re.search(rb"STORAGE (\d+) (\d+)", b" ".join(x for part in data for x in part if x))
    return (int(found[1]), int(found[2])) if found else None


def storage_limit(ctx: Context, user: str, password: str) -> int | None:
    """STORAGE limit in KiB, or None if DMS reports no limit."""
    quota = storage_quota(ctx, user, password)
    return None if quota is None else quota[1]
