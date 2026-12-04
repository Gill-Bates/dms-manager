#!/usr/bin/env python3
#
# app/services/tls_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Certificate probe for SMTP and IMAP endpoints (Requirement 16.5, 16.6).

The probe reads the presented certificate without trusting it: expiry and hostname are judged from its
content, the chain is not validated. One deadline bounds the address lookup, connect, banner, STARTTLS and
handshake together; every resolved address gets an equal share of the time left.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from cryptography import x509

from app.adapters import net_connect

SMTP_READY = 220
_SMTP_CODE_LENGTH = 3
_MAX_LINE = 4096
_MAX_PENDING_RESOLVES = 8
# A timed-out getaddrinfo keeps its thread until it returns; this caps how many such threads can pile up.
_RESOLVE_SLOTS = threading.BoundedSemaphore(_MAX_PENDING_RESOLVES)


class TlsMode(StrEnum):
    IMPLICIT = "implicit"
    SMTP_STARTTLS = "smtp-starttls"
    IMAP_STARTTLS = "imap-starttls"


@dataclass(frozen=True)
class CertificateInfo:
    names: tuple[str, ...]
    not_before: datetime
    not_after: datetime


class TlsProbeError(Exception):
    """The endpoint could not be probed (refused, no STARTTLS, protocol error)."""


class TlsTimeoutError(TlsProbeError):
    """The endpoint did not answer within the deadline."""


# The orderly end of a certificate read, so the server logs a finished session and not a lost connection.
_FAREWELL = {TlsMode.SMTP_STARTTLS: b"QUIT\r\n", TlsMode.IMPLICIT: b"a2 LOGOUT\r\n"}


class TlsProbe(Protocol):
    def fetch(self, host: str, port: int, mode: TlsMode, timeout: float) -> CertificateInfo:
        """Raises TlsTimeoutError after ``timeout`` seconds in total, TlsProbeError for other failures."""
        ...


class TlsTargetNotAllowedError(TlsProbeError):
    """The target is private, loopback, link-local, a metadata address or does not resolve."""


def _resolve(host: str, port: int, deadline: float) -> set[str]:
    """getaddrinfo cannot be interrupted: past the deadline its worker is abandoned, not stopped.

    Raises TlsProbeError at once while all lookup slots are held by unfinished lookups.
    """
    slots = _RESOLVE_SLOTS
    if not slots.acquire(blocking=False):
        message = "too many pending address lookups"
        raise TlsProbeError(message)

    def lookup() -> list:
        try:
            return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        finally:
            slots.release()

    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tls-resolve")
    try:
        future = pool.submit(lookup)
    except BaseException:
        slots.release()
        pool.shutdown(wait=False)
        raise
    try:
        return {item[4][0] for item in future.result(timeout=_remaining(deadline))}
    except FutureTimeoutError as error:
        raise TimeoutError from error
    except OSError as error:
        message = "target does not resolve"
        raise TlsTargetNotAllowedError(message) from error
    finally:
        if future.cancel():
            slots.release()
        pool.shutdown(wait=False)


def _target_addresses(host: str, port: int, deadline: float, *, public_only: bool, private_allowed: bool) -> list[str]:
    """The resolved addresses to try; in public mode any non-global address among the answers refuses the target."""
    answers = _resolve(host, port, deadline)
    if not answers:
        message = "target does not resolve"
        raise TlsTargetNotAllowedError(message)
    if (
        public_only
        and not private_allowed
        and not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in answers)
    ):
        message = "target is not a public address"
        raise TlsTargetNotAllowedError(message)
    return sorted(answers)


class SocketTlsProbe:
    def __init__(self, *, public_only: bool = False, private_allowed: frozenset[tuple[str, int]] = frozenset()) -> None:
        """`private_allowed` lists the exact (host, port) pairs of configured endpoints that may be non-public."""
        self._public_only = public_only
        self._private_allowed = private_allowed

    def fetch(self, host: str, port: int, mode: TlsMode, timeout: float) -> CertificateInfo:
        deadline = time.monotonic() + timeout
        try:
            addresses = _target_addresses(
                host,
                port,
                deadline,
                public_only=self._public_only,
                private_allowed=(host, port) in self._private_allowed,
            )
            last: Exception = TlsProbeError("no address to try")
            for index, address in enumerate(addresses):
                attempt = time.monotonic() + _remaining(deadline) / (len(addresses) - index)
                try:
                    return self._fetch(host, address, port, mode, attempt)
                except (OSError, ssl.SSLError, ValueError, TlsProbeError) as error:
                    last = error
            raise last
        except TimeoutError as error:
            raise TlsTimeoutError(host) from error
        except (OSError, ssl.SSLError, ValueError) as error:
            raise TlsProbeError(type(error).__name__) from error

    @staticmethod
    def _fetch(host: str, address: str, port: int, mode: TlsMode, deadline: float) -> CertificateInfo:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # Expired or mismatching certificates must still be readable to be reported.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with net_connect.create_connection((address, port), _remaining(deadline)) as raw:
            if mode is not TlsMode.IMPLICIT:
                _start_tls(raw, mode, deadline)
            raw.settimeout(_remaining(deadline))
            with context.wrap_socket(raw, server_hostname=host) as wrapped:
                der = wrapped.getpeercert(binary_form=True)
                farewell = _FAREWELL.get(mode)
                if farewell is not None:
                    net_connect.end_conversation(wrapped, farewell)
        if not der:
            message = "no certificate presented"
            raise TlsProbeError(message)
        return parse_certificate(der)


def parse_certificate(der: bytes) -> CertificateInfo:
    certificate = x509.load_der_x509_certificate(der)
    try:
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = tuple(san.get_values_for_type(x509.DNSName))
    except x509.ExtensionNotFound:
        names = ()
    if not names:
        common = certificate.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
        names = tuple(str(attribute.value) for attribute in common)
    return CertificateInfo(names, certificate.not_valid_before_utc, certificate.not_valid_after_utc)


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _read_line(raw: socket.socket, deadline: float) -> bytes:
    line = bytearray()
    while not line.endswith(b"\n"):
        raw.settimeout(_remaining(deadline))
        byte = raw.recv(1)
        if not byte:
            message = "connection closed"
            raise TlsProbeError(message)
        line += byte
        if len(line) > _MAX_LINE:
            message = "line too long"
            raise TlsProbeError(message)
    return bytes(line)


def _smtp_reply(raw: socket.socket, deadline: float) -> int:
    while True:
        line = _read_line(raw, deadline)
        if len(line) <= _SMTP_CODE_LENGTH or not line[:_SMTP_CODE_LENGTH].isdigit():
            message = "unexpected SMTP reply"
            raise TlsProbeError(message)
        if line[_SMTP_CODE_LENGTH : _SMTP_CODE_LENGTH + 1] != b"-":
            return int(line[:_SMTP_CODE_LENGTH])


def _start_tls(raw: socket.socket, mode: TlsMode, deadline: float) -> None:
    if mode is TlsMode.SMTP_STARTTLS:
        if _smtp_reply(raw, deadline) != SMTP_READY:
            message = "SMTP greeting refused"
            raise TlsProbeError(message)
        raw.sendall(b"EHLO diagnostics.invalid\r\n")
        _smtp_reply(raw, deadline)
        raw.sendall(b"STARTTLS\r\n")
        if _smtp_reply(raw, deadline) != SMTP_READY:
            message = "STARTTLS refused"
            raise TlsProbeError(message)
        return
    if not _read_line(raw, deadline).startswith(b"* OK"):
        message = "IMAP greeting refused"
        raise TlsProbeError(message)
    raw.sendall(b"a1 STARTTLS\r\n")
    reply = _read_line(raw, deadline)
    while not reply.startswith(b"a1 "):
        reply = _read_line(raw, deadline)
    if not reply.startswith(b"a1 OK"):
        message = "STARTTLS refused"
        raise TlsProbeError(message)
