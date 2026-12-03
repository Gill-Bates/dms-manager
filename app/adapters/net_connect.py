#!/usr/bin/env python3
#
# app/adapters/net_connect.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Happy Eyeballs TCP connect (RFC 8305) for the synchronous probes and clients.

``socket.create_connection`` tries one address after the other and pays the full timeout for every
black-holed address. ``create_connection`` here starts the next address after a short delay while
earlier attempts keep running, so one dead address family costs only that delay.
"""

from __future__ import annotations

import errno
import http.client
import imaplib
import itertools
import os
import selectors
import smtplib
import socket
import time

# RFC 8305 section 5 recommends 250 ms as the connection attempt delay.
ATTEMPT_DELAY = 0.25
_IN_PROGRESS = frozenset({errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY})

_getaddrinfo = socket.getaddrinfo
_new_socket = socket.socket


def _interleaved(infos: list[tuple]) -> list[tuple]:
    """RFC 8305 section 4: alternate address families, starting with the resolver's first choice."""
    families: dict[int, list[tuple]] = {}
    for info in infos:
        families.setdefault(info[0], []).append(info)
    rounds = itertools.zip_longest(*families.values())
    return [info for group in rounds for info in group if info is not None]


def create_connection(
    address: tuple[str | None, int],
    timeout: float | None = None,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    """Drop-in for ``socket.create_connection``; ``timeout`` bounds the whole connect, not each address.

    Raises:
        TimeoutError: no address connected before the deadline.
        OSError: every address failed; the error of the last failed attempt.
    """
    host, port = address
    deadline = None if timeout is None else time.monotonic() + timeout
    candidates = _interleaved(_getaddrinfo(host, port, 0, socket.SOCK_STREAM))
    if not candidates:
        message = "getaddrinfo returned an empty list"
        raise OSError(message)
    pending: dict[socket.socket, None] = {}
    last_error: OSError | None = None
    next_start = time.monotonic()
    winner = None
    with selectors.DefaultSelector() as selector:
        try:
            while winner is None:
                now = time.monotonic()
                if candidates and (not pending or now >= next_start):
                    next_start = now + ATTEMPT_DELAY
                    try:
                        winner = _start(candidates.pop(0), source_address, selector, pending)
                    except OSError as error:
                        last_error = error
                        next_start = now
                    continue
                if not pending:
                    raise last_error if last_error is not None else OSError(errno.EHOSTUNREACH, "no address")
                if deadline is not None and now >= deadline:
                    raise TimeoutError(errno.ETIMEDOUT, "timed out")
                waits = [t - now for t in (deadline, next_start if candidates else None) if t is not None]
                for key, _ in selector.select(max(0.0, min(waits)) if waits else None):
                    sock = key.fileobj
                    selector.unregister(sock)
                    del pending[sock]
                    code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if code == 0:
                        winner = sock
                        break
                    sock.close()
                    last_error = OSError(code, os.strerror(code))
                    next_start = time.monotonic()
        finally:
            for loser in pending:
                if loser is not winner:
                    loser.close()
    winner.setblocking(True)
    winner.settimeout(timeout)
    return winner


def _start(
    info: tuple,
    source_address: tuple[str, int] | None,
    selector: selectors.BaseSelector,
    pending: dict[socket.socket, None],
) -> socket.socket | None:
    """Begin one non-blocking connect; the socket when it connected at once, None while it is pending."""
    family, kind, proto, _, sockaddr = info
    sock = _new_socket(family, kind, proto)
    try:
        if source_address is not None:
            sock.bind(source_address)
        sock.setblocking(False)
        code = sock.connect_ex(sockaddr)
    except OSError:
        sock.close()
        raise
    if code == 0:
        return sock
    if code not in _IN_PROGRESS:
        sock.close()
        raise OSError(code, os.strerror(code))
    selector.register(sock, selectors.EVENT_WRITE)
    pending[sock] = None
    return None


class SMTP(smtplib.SMTP):
    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        if timeout is not None and not timeout:
            message = "Non-blocking socket (timeout=0) is not supported"
            raise ValueError(message)
        return create_connection((host, port), timeout, self.source_address)


class IMAP4(imaplib.IMAP4):
    def _create_socket(self, timeout: float | None) -> socket.socket:
        return create_connection((self.host or None, self.port), timeout)


class IMAP4TLS(imaplib.IMAP4_SSL):
    """IMAP over implicit TLS; ``tls_hostname`` overrides the name checked against the certificate."""

    def __init__(self, host: str, port: int, *, tls_hostname: str = "", **kwargs: object) -> None:
        self._tls_hostname = tls_hostname or host
        super().__init__(host, port, **kwargs)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        sock = create_connection((self.host or None, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self._tls_hostname)


class HTTPConnection(http.client.HTTPConnection):
    _create_connection = staticmethod(create_connection)
