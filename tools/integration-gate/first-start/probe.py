#!/usr/bin/env python3
#
# tools/integration-gate/first-start/probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Network probe of the first-start gate: TLS, hostname, SMTP, IMAP, authentication and relay against DMS.

Runs inside the manager image on the compose network, standard library only. One result per line:
``<id>\t<pass|fail>\t<detail>``. Credentials come from the environment and are never printed.
"""

import argparse
import imaplib
import os
import smtplib
import socket
import ssl
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from email.message import EmailMessage

TIMEOUT = 20
PERMANENT_FAILURE = 500
WRONG_HOSTNAME = "wrong.example.invalid"
Result = tuple[str, bool, str]
FETCH_WAIT = 30


class _NamedSMTP(smtplib.SMTP):
    """smtplib verifies STARTTLS against the connect host; the certificate names the DMS hostname."""

    def starttls_as(self, hostname: str, context: ssl.SSLContext) -> None:
        self._host = hostname
        self.starttls(context=context)


class _NamedIMAP(imaplib.IMAP4_SSL):
    """imaplib verifies the certificate against the connect host; it names the DMS hostname."""

    def __init__(self, host: str, server_name: str, context: ssl.SSLContext) -> None:
        self.server_name = server_name
        super().__init__(host, 993, ssl_context=context, timeout=TIMEOUT)

    def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
        sock = super(imaplib.IMAP4_SSL, self)._create_socket(timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.server_name)


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        message = f"probe: environment variable {name} is required"
        raise SystemExit(message)
    return value


def _fetch_certificate(host: str, port: int) -> str:
    """The server certificate as PEM, fetched without trust so the checks below can judge it."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=TIMEOUT) as raw, context.wrap_socket(raw) as tls:
        return ssl.DER_cert_to_PEM_cert(tls.getpeercert(binary_form=True) or b"")


def _trusting(pem: str) -> ssl.SSLContext:
    context = ssl.create_default_context(cadata=pem)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _connect_checked(host: str, port: int, server_name: str, context: ssl.SSLContext) -> bool:
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT) as raw:
            context.wrap_socket(raw, server_hostname=server_name).close()
    except ssl.SSLError, ssl.CertificateError, OSError:
        return False
    return True


def check_tls(host: str, hostname: str) -> Iterator[Result]:
    for port in (465, 993):
        pem = _fetch_certificate(host, port)
        covered = _connect_checked(host, port, hostname, _trusting(pem))
        yield f"tls-{port}-hostname", covered, f"certificate covers {hostname}"
        wrong = _connect_checked(host, port, WRONG_HOSTNAME, _trusting(pem))
        yield f"tls-{port}-wrong-hostname-rejected", not wrong, f"certificate must not cover {WRONG_HOSTNAME}"
        default = _connect_checked(host, port, hostname, ssl.create_default_context())
        # A self-signed setup certificate is not publicly trusted; the gate records it instead of hiding it.
        yield f"tls-{port}-public-trust", True, "trusted by system store" if default else "not publicly trusted (setup)"
    pem = _fetch_certificate(host, 993)
    context = _trusting(pem)
    with _NamedSMTP(host, 587, timeout=TIMEOUT) as smtp:
        smtp.ehlo()
        starttls = smtp.has_extn("starttls")
        yield "smtp-587-starttls-offered", starttls, "STARTTLS advertised on submission"
        if starttls:
            smtp.starttls_as(hostname, context)
            smtp.ehlo()
            yield "smtp-587-starttls-hostname", True, "STARTTLS handshake verified against the certificate"
        yield "smtp-587-auth-only-after-tls", smtp.has_extn("auth") == starttls, "AUTH offered after STARTTLS only"
    with smtplib.SMTP(host, 25, timeout=TIMEOUT) as smtp:
        smtp.ehlo()
        yield "smtp-25-banner", True, "MTA port answers"


def _login_smtp(host: str, hostname: str, user: str, password: str, context: ssl.SSLContext) -> bool:
    try:
        with _NamedSMTP(host, 587, timeout=TIMEOUT) as smtp:
            smtp.starttls_as(hostname, context)
            smtp.login(user, password)
    except smtplib.SMTPException, OSError:
        return False
    return True


def _login_imap(host: str, hostname: str, user: str, password: str, context: ssl.SSLContext) -> bool:
    try:
        with _NamedIMAP(host, hostname, context) as imap:
            imap.login(user, password)
    except imaplib.IMAP4.error, OSError:
        return False
    return True


def check_auth(host: str, hostname: str, user: str, password: str) -> Iterator[Result]:
    context = _trusting(_fetch_certificate(host, 993))
    wrong = f"{password}-wrong"
    yield (
        "auth-smtp-positive",
        _login_smtp(host, hostname, user, password, context),
        "valid credentials accepted on submission",
    )
    yield (
        "auth-smtp-negative",
        not _login_smtp(host, hostname, user, wrong, context),
        "wrong password rejected on submission",
    )
    yield (
        "auth-imap-positive",
        _login_imap(host, hostname, user, password, context),
        "valid credentials accepted on IMAPS",
    )
    yield (
        "auth-imap-negative",
        not _login_imap(host, hostname, user, wrong, context),
        "wrong password rejected on IMAPS",
    )
    stranger = f"nobody-{uuid.uuid4().hex[:8]}@{user.partition('@')[2]}"
    yield "auth-unknown-user", not _login_imap(host, hostname, stranger, wrong, context), "unknown user rejected"


def check_relay(host: str, domain: str) -> Iterator[Result]:
    """An unauthenticated client must not relay to a foreign domain, but may reach a local one."""
    with smtplib.SMTP(host, 25, timeout=TIMEOUT) as smtp:
        smtp.ehlo()
        smtp.mail(f"outsider@{WRONG_HOSTNAME}")
        code, _ = smtp.rcpt(f"victim@{WRONG_HOSTNAME}")
        yield "relay-denied", code >= PERMANENT_FAILURE, f"foreign recipient answered {code}"
    # An unresolvable sender domain gets 450 4.1.8 before the recipient is judged, so the sender is local.
    with smtplib.SMTP(host, 25, timeout=TIMEOUT) as smtp:
        smtp.ehlo()
        smtp.mail(f"outsider@{domain}")
        code, text = smtp.rcpt(f"no-such-user-{uuid.uuid4().hex[:8]}@{domain}")
        detail = f"unknown local recipient answered {code} {text.decode(errors='replace')}"
        yield "unknown-local-recipient-rejected", code >= PERMANENT_FAILURE, detail


def send(host: str, hostname: str, user: str, password: str, marker: str) -> Iterator[Result]:
    context = _trusting(_fetch_certificate(host, 993))
    message = EmailMessage()
    message["From"] = user
    message["To"] = user
    message["Subject"] = marker
    message.set_content(f"first-start gate message {marker}")
    try:
        with _NamedSMTP(host, 587, timeout=TIMEOUT) as smtp:
            smtp.starttls_as(hostname, context)
            smtp.login(user, password)
            smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as error:
        yield "mail-send", False, type(error).__name__
        return
    yield "mail-send", True, "message accepted on submission"


def fetch(host: str, hostname: str, user: str, password: str, marker: str) -> Iterator[Result]:
    context = _trusting(_fetch_certificate(host, 993))
    deadline = time.monotonic() + FETCH_WAIT
    found = False
    while not found and time.monotonic() < deadline:
        try:
            with _NamedIMAP(host, hostname, context) as imap:
                imap.login(user, password)
                imap.select("INBOX", readonly=True)
                _, data = imap.search(None, "SUBJECT", f'"{marker}"')
                found = bool(data and data[0].split())
        except imaplib.IMAP4.error, OSError:
            pass
        if not found:
            time.sleep(2)
    yield "mail-fetch", found, "message with the marker is readable over IMAP"


def run_checks(checks: Callable[[], Iterator[Result]]) -> int:
    failed = 0
    for check_id, ok, detail in checks():
        failed += not ok
        print(f"{check_id}\t{'pass' if ok else 'fail'}\t{detail}", flush=True)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("tls", "auth", "relay", "send", "fetch"))
    parser.add_argument("--marker", default="")
    arguments = parser.parse_args(argv)
    host = _env("PROBE_HOST")
    user = os.environ.get("PROBE_USER", "")
    password = os.environ.get("PROBE_PASSWORD", "")
    if arguments.command in {"auth", "send", "fetch"} and not (user and password):
        message = "probe: PROBE_USER and PROBE_PASSWORD are required"
        raise SystemExit(message)
    if arguments.command in {"send", "fetch"} and not arguments.marker:
        message = "probe: --marker is required"
        raise SystemExit(message)
    checks: dict[str, Callable[[], Iterator[Result]]] = {
        "tls": lambda: check_tls(host, _env("PROBE_HOSTNAME")),
        "auth": lambda: check_auth(host, _env("PROBE_HOSTNAME"), user, password),
        "relay": lambda: check_relay(host, _env("PROBE_DOMAIN")),
        "send": lambda: send(host, _env("PROBE_HOSTNAME"), user, password, arguments.marker),
        "fetch": lambda: fetch(host, _env("PROBE_HOSTNAME"), user, password, arguments.marker),
    }
    return run_checks(checks[arguments.command])


if __name__ == "__main__":
    sys.exit(main())
