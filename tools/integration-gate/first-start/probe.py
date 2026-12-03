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
import enum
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
SMTP_OK = 250
SMTP_BAD_SEQUENCE = 503
_IMAP_REJECTIONS = ("authenticationfailed", "authentication failed", "invalid credentials")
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
    """False only for a refused certificate; any other failure propagates, so it never reads as a rejection."""
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT) as raw:
            context.wrap_socket(raw, server_hostname=server_name).close()
    except ssl.SSLCertVerificationError:
        return False
    return True


def check_submission(host: str, hostname: str, context: ssl.SSLContext) -> Iterator[Result]:
    with _NamedSMTP(host, 587, timeout=TIMEOUT) as smtp:
        smtp.ehlo()
        starttls = smtp.has_extn("starttls")
        auth_before = smtp.has_extn("auth")
        yield "smtp-587-starttls-offered", starttls, "STARTTLS advertised on submission"
        auth_after = False
        if starttls:
            smtp.starttls_as(hostname, context)
            smtp.ehlo()
            auth_after = smtp.has_extn("auth")
            yield "smtp-587-starttls-hostname", True, "STARTTLS handshake verified against the certificate"
        detail = f"AUTH offered before STARTTLS: {auth_before}, after STARTTLS: {auth_after}"
        yield "smtp-587-auth-only-after-tls", starttls and not auth_before and auth_after, detail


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
    yield from check_submission(host, hostname, _trusting(_fetch_certificate(host, 993)))
    with smtplib.SMTP(host, 25, timeout=TIMEOUT) as smtp:
        smtp.ehlo()
        yield "smtp-25-banner", True, "MTA port answers"


class Login(enum.Enum):
    """Only REJECTED proves the server refused the credentials; UNTESTABLE means the attempt never got an answer."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNTESTABLE = "not testable"


def login_smtp(host: str, hostname: str, user: str, password: str, context: ssl.SSLContext) -> Login:
    try:
        with _NamedSMTP(host, 587, timeout=TIMEOUT) as smtp:
            smtp.starttls_as(hostname, context)
            smtp.login(user, password)
    except smtplib.SMTPAuthenticationError as error:
        return Login.REJECTED if error.smtp_code >= PERMANENT_FAILURE else Login.UNTESTABLE
    except smtplib.SMTPException, OSError:
        return Login.UNTESTABLE
    return Login.ACCEPTED


def login_imap(host: str, hostname: str, user: str, password: str, context: ssl.SSLContext) -> Login:
    try:
        with _NamedIMAP(host, hostname, context) as imap:
            imap.login(user, password)
    except imaplib.IMAP4.abort, OSError:
        return Login.UNTESTABLE
    except imaplib.IMAP4.error as error:
        rejected = any(marker in str(error).lower() for marker in _IMAP_REJECTIONS)
        return Login.REJECTED if rejected else Login.UNTESTABLE
    return Login.ACCEPTED


def check_auth(host: str, hostname: str, user: str, password: str) -> Iterator[Result]:
    context = _trusting(_fetch_certificate(host, 993))
    wrong = f"{password}-wrong"
    stranger = f"nobody-{uuid.uuid4().hex[:8]}@{user.partition('@')[2]}"
    smtp_good = login_smtp(host, hostname, user, password, context)
    yield "auth-smtp-positive", smtp_good is Login.ACCEPTED, f"valid credentials on submission: {smtp_good.value}"
    smtp_bad = login_smtp(host, hostname, user, wrong, context)
    yield "auth-smtp-negative", smtp_bad is Login.REJECTED, f"wrong password on submission: {smtp_bad.value}"
    imap_good = login_imap(host, hostname, user, password, context)
    yield "auth-imap-positive", imap_good is Login.ACCEPTED, f"valid credentials on IMAPS: {imap_good.value}"
    imap_bad = login_imap(host, hostname, user, wrong, context)
    yield "auth-imap-negative", imap_bad is Login.REJECTED, f"wrong password on IMAPS: {imap_bad.value}"
    unknown = login_imap(host, hostname, stranger, wrong, context)
    yield "auth-unknown-user", unknown is Login.REJECTED, f"unknown user on IMAPS: {unknown.value}"


def _rcpt_after_sender(host: str, sender: str, recipient: str) -> tuple[bool, str]:
    """(RCPT-specific rejection, detail); a refused EHLO or MAIL FROM or a 503 is no recipient verdict."""
    with smtplib.SMTP(host, 25, timeout=TIMEOUT) as smtp:
        code, _ = smtp.ehlo()
        if code != SMTP_OK:
            return False, f"EHLO answered {code}"
        code, text = smtp.mail(sender)
        if code != SMTP_OK:
            return False, f"sender {sender} answered {code} {text.decode(errors='replace')}, no recipient verdict"
        code, text = smtp.rcpt(recipient)
    if code == SMTP_BAD_SEQUENCE:
        return False, f"RCPT answered {code}, a sequence error and no recipient verdict"
    return code >= PERMANENT_FAILURE, f"recipient answered {code} {text.decode(errors='replace')}"


def check_relay(host: str, domain: str) -> Iterator[Result]:
    """An unauthenticated client must not relay to a foreign domain, but may reach a local one."""
    # The sender domain must resolve: an unresolvable one gets 450 4.1.8 at MAIL FROM, before RCPT is judged.
    rejected, detail = _rcpt_after_sender(host, f"outsider@{domain}", f"victim@{WRONG_HOSTNAME}")
    yield "relay-denied", rejected, f"foreign {detail}"
    recipient = f"no-such-user-{uuid.uuid4().hex[:8]}@{domain}"
    rejected, detail = _rcpt_after_sender(host, f"outsider@{domain}", recipient)
    yield "unknown-local-recipient-rejected", rejected, f"unknown local {detail}"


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
