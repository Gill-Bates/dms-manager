#!/usr/bin/env python3
#
# tools/provisioning-integration/probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""IMAP and SMTP AUTH probe against a provisioned DMS; exits 0 only if every check passes."""

from __future__ import annotations

import argparse
import imaplib
import json
import smtplib
import socket
import ssl
import sys
import time
from pathlib import Path

IMAPS_PORT = 993
SMTPS_PORT = 465
TIMEOUT = 20
START_WAIT_SECONDS = 180


def _wait_for_ports(host: str) -> bool:
    """Dovecot starts after the SMTP health signal; wait until both TLS ports accept connections."""
    deadline = time.monotonic() + START_WAIT_SECONDS
    for port in (IMAPS_PORT, SMTPS_PORT):
        while True:
            try:
                socket.create_connection((host, port), 5).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    return False
                time.sleep(2)
    return True


def _context(cert: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=cert)
    return context


def _imap(host: str, hostname: str, context: ssl.SSLContext) -> imaplib.IMAP4_SSL:
    class Client(imaplib.IMAP4_SSL):
        def _create_socket(self, timeout: float | None) -> ssl.SSLSocket:
            sock = socket.create_connection((host, IMAPS_PORT), timeout)
            return context.wrap_socket(sock, server_hostname=hostname)

    return Client(host, IMAPS_PORT, ssl_context=context, timeout=TIMEOUT)


def _smtp(host: str, hostname: str, context: ssl.SSLContext) -> smtplib.SMTP_SSL:
    class Client(smtplib.SMTP_SSL):
        def _get_socket(self, host: str, port: int, timeout: float) -> ssl.SSLSocket:
            sock = socket.create_connection((host, port), timeout)
            return context.wrap_socket(sock, server_hostname=hostname)

    return Client(host, SMTPS_PORT, context=context, timeout=TIMEOUT)


def imap_login(host: str, hostname: str, context: ssl.SSLContext, user: str, secret: str) -> bool:
    client = _imap(host, hostname, context)
    try:
        client.login(user, secret)
    except imaplib.IMAP4.error:
        return False
    finally:
        client.shutdown()
    return True


def smtp_login(host: str, hostname: str, context: ssl.SSLContext, user: str, secret: str) -> bool:
    with _smtp(host, hostname, context) as client:
        try:
            client.login(user, secret)
        except smtplib.SMTPAuthenticationError:
            return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="address of the DMS container")
    parser.add_argument("--hostname", required=True, help="DMS_HOSTNAME the certificate must cover")
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--credentials", type=Path, required=True)
    arguments = parser.parse_args()
    stored = json.loads(arguments.credentials.read_text())
    user, secret = stored["username"], stored["password"]
    if not _wait_for_ports(arguments.host):
        print("FAIL: the TLS ports did not open")
        return 1
    context = _context(arguments.cert)
    wrong = secret + "-wrong"
    checks = {
        "IMAP login with the generated password": imap_login(arguments.host, arguments.hostname, context, user, secret),
        "IMAP login with a wrong password is rejected": not imap_login(
            arguments.host, arguments.hostname, context, user, wrong
        ),
        "SMTP AUTH with the generated password": smtp_login(arguments.host, arguments.hostname, context, user, secret),
        "SMTP AUTH with a wrong password is rejected": not smtp_login(
            arguments.host, arguments.hostname, context, user, wrong
        ),
    }
    for name, passed in checks.items():
        print(f"{'PASS' if passed else 'FAIL'}: {name}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
