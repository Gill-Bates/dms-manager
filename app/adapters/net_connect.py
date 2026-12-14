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

import atexit
import errno
import http.client
import imaplib
import itertools
import logging
import os
import queue
import selectors
import smtplib
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.runtime.logging_throttle import EscalatingLog

# RFC 8305 section 5 recommends 250 ms as the connection attempt delay.
ATTEMPT_DELAY = 0.25
_IN_PROGRESS = frozenset({errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY})

_getaddrinfo = socket.getaddrinfo
_new_socket = socket.socket
RESOLUTION_QUEUE_SIZE = 16

logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)


def _describe(info: tuple) -> str:
    """Address and family of one resolver answer for the log, for example ``ipv6=fd00::2``."""
    return f"{'ipv6' if info[0] == socket.AF_INET6 else 'ipv4'}={info[4][0]}"


@dataclass
class _Trace:
    """What one ``create_connection`` call did, for the log only."""

    host: str | None
    port: int
    started: float
    attempts: int = 0
    losers: int = 0


@dataclass
class _Resolution:
    host: str | None
    port: int
    family: int
    kind: int
    protocol: int
    flags: int
    lookup: Callable[..., list[tuple]]
    answer: list[tuple] | None = None
    error: BaseException | None = None
    done: threading.Event = field(default_factory=threading.Event)

    @property
    def key(self) -> tuple[object, ...]:
        return (self.host, self.port, self.family, self.kind, self.protocol, self.flags)


class _Resolver:
    """Keep NSS resolution off the caller while bounding resolver workers and queued lookups."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[_Resolution | None] = queue.Queue(maxsize=RESOLUTION_QUEUE_SIZE)
        self._pending: dict[tuple[object, ...], _Resolution] = {}
        self._worker: threading.Thread | None = None
        self._closed = False

    def resolve(self, request: _Resolution, *, timeout: float | None) -> list[tuple]:
        with self._lock:
            self._reopen_after_close()
            pending = self._pending.get(request.key)
            if pending is None:
                try:
                    self._queue.put_nowait(request)
                except queue.Full as error:
                    raise TimeoutError(errno.EAGAIN, "name resolver queue is full") from error
                self._pending[request.key] = request
            else:
                request = pending
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._serve, name="nss-resolver", daemon=True)
                self._worker.start()
        if not request.done.wait(timeout):
            raise TimeoutError(errno.ETIMEDOUT, "name resolution timed out")
        if request.error is not None:
            raise request.error
        if request.answer is None:
            raise OSError(errno.EHOSTUNREACH, "name resolution returned no addresses")
        return request.answer

    def close(self, *, timeout: float = 0.1) -> bool:
        """Stop accepting work and wait at most ``timeout`` for the NSS call already in progress."""
        with self._lock:
            self._closed = True
            while True:
                try:
                    request = self._queue.get_nowait()
                except queue.Empty:
                    break
                if request is not None:
                    request.error = OSError(errno.ECANCELED, "name resolver is shutting down")
                    request.done.set()
                    self._pending.pop(request.key, None)
            for request in self._pending.values():
                if not request.done.is_set():
                    request.error = OSError(errno.ECANCELED, "name resolver is shutting down")
                    request.done.set()
            self._pending.clear()
            worker = self._worker
            if worker is not None and worker.is_alive():
                self._queue.put_nowait(None)
        if worker is None:
            return True
        worker.join(max(0.0, timeout))
        return not worker.is_alive()

    def _reopen_after_close(self) -> None:
        if not self._closed:
            return
        if self._worker is not None and self._worker.is_alive():
            raise TimeoutError(errno.EAGAIN, "name resolver is still shutting down")
        self._queue = queue.Queue(maxsize=RESOLUTION_QUEUE_SIZE)
        self._pending.clear()
        self._worker = None
        self._closed = False

    def _serve(self) -> None:
        while (request := self._queue.get()) is not None:
            try:
                answer = request.lookup(
                    request.host, request.port, request.family, request.kind, request.protocol, request.flags
                )
            except (OSError, ValueError, TypeError, OverflowError) as error:
                with self._lock:
                    if not request.done.is_set():
                        request.error = error
                        request.done.set()
                    self._pending.pop(request.key, None)
                continue
            with self._lock:
                if not request.done.is_set():
                    request.answer = answer
                    request.done.set()
                self._pending.pop(request.key, None)


_resolver = _Resolver()


def close_resolver(*, timeout: float = 0.1) -> bool:
    """Stop the shared NSS worker without waiting beyond ``timeout`` for a blocking lookup."""
    return _resolver.close(timeout=timeout)


atexit.register(close_resolver)


def _interleaved(infos: list[tuple]) -> list[tuple]:
    """RFC 8305 section 4: alternate address families, starting with the resolver's first choice."""
    families: dict[int, list[tuple]] = {}
    for info in infos:
        families.setdefault(info[0], []).append(info)
    rounds = itertools.zip_longest(*families.values())
    return [info for group in rounds for info in group if info is not None]


def _resolve(host: str | None, port: int, remaining: float | None, started: float) -> list[tuple]:
    try:
        addresses = _resolver.resolve(
            _Resolution(host, port, 0, socket.SOCK_STREAM, 0, 0, _getaddrinfo), timeout=remaining
        )
    except OSError as error:
        flaky_log.failure(
            f"resolve:{host}:{port}",
            "net_connect resolve failed host=%s port=%s error=%s duration_ms=%d",
            host,
            port,
            type(error).__name__,
            (time.monotonic() - started) * 1000,
        )
        raise
    flaky_log.success(f"resolve:{host}:{port}", "net_connect resolve host=%s port=%s", host, port)
    return addresses


def _log_resolved(host: str | None, port: int, answers: list[tuple], order: list[tuple], started: float) -> None:
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "net_connect resolved host=%s port=%s answers=%s order=%s duration_ms=%d",
            host,
            port,
            ",".join(_describe(info) for info in answers),
            ",".join(_describe(info) for info in order),
            (time.monotonic() - started) * 1000,
        )


def _log_connected(trace: _Trace, winner: socket.socket) -> None:
    if logger.isEnabledFor(logging.DEBUG):
        try:
            peer = winner.getpeername()[0]
        except OSError:
            peer = "unknown"
        logger.debug(
            "net_connect connected host=%s port=%s peer=%s attempts=%d losers_closed=%d duration_ms=%d",
            trace.host,
            trace.port,
            peer,
            trace.attempts,
            trace.losers,
            (time.monotonic() - trace.started) * 1000,
        )


def _race(
    candidates: list[tuple],
    deadline: float | None,
    source_address: tuple[str, int] | None,
    trace: _Trace,
) -> socket.socket:
    """Start the candidates one after another with RFC 8305 delay; the first connected socket wins."""
    pending: dict[socket.socket, None] = {}
    last_error: OSError | None = None
    next_start = time.monotonic()
    winner = None
    with selectors.DefaultSelector() as selector:
        try:
            while winner is None:
                now = time.monotonic()
                if deadline is not None and now >= deadline and (candidates or pending):
                    _log_exhausted(trace, TimeoutError("timed out"))
                    raise TimeoutError(errno.ETIMEDOUT, "timed out")
                if candidates and (not pending or now >= next_start):
                    next_start = now + ATTEMPT_DELAY
                    info = candidates.pop(0)
                    trace.attempts += 1
                    try:
                        winner = _start(info, source_address, selector, pending)
                    except OSError as error:
                        last_error = error
                        next_start = now
                        _log_attempt_failed(trace, info, error)
                    continue
                if not pending:
                    _log_exhausted(trace, last_error)
                    raise last_error if last_error is not None else OSError(errno.EHOSTUNREACH, "no address")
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
                    _log_attempt_failed(trace, None, last_error)
        finally:
            losers = [loser for loser in pending if loser is not winner]
            for loser in losers:
                loser.close()
            trace.losers = len(losers)
    return winner


def create_connection(
    address: tuple[str | None, int],
    timeout: float | None = None,
    source_address: tuple[str, int] | None = None,
) -> socket.socket:
    """Replacement for the project's ``socket.create_connection`` calls; ``timeout`` bounds resolution and all attempts.

    Only ``address``, ``timeout`` and ``source_address`` are supported; there is no ``all_errors``, and an omitted
    ``timeout`` means no deadline rather than the global default timeout.

    Raises:
        TimeoutError: no address connected before the deadline.
        OSError: every address failed; the error of the last failed attempt.
    """
    host, port = address
    started = time.monotonic()
    deadline = None if timeout is None else started + timeout
    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
    addresses = _resolve(host, port, remaining, started)
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError(errno.ETIMEDOUT, "timed out")
    candidates = _interleaved(addresses)
    _log_resolved(host, port, addresses, candidates, started)
    if not candidates:
        message = "getaddrinfo returned an empty list"
        raise OSError(message)
    trace = _Trace(host, port, started)
    winner = _race(candidates, deadline, source_address, trace)
    _log_connected(trace, winner)
    flaky_log.success(f"connect:{host}:{port}", "net_connect connected host=%s port=%s", host, port)
    winner.setblocking(True)
    winner.settimeout(timeout)
    return winner


def end_conversation(sock: socket.socket, farewell: bytes, *, wait: float = 1.0) -> None:
    """Send the protocol goodbye and read its short answer, so the server logs an orderly end, not a lost connection."""
    try:
        sock.settimeout(wait)
        sock.sendall(farewell)
        answered = len(sock.recv(256))
    except OSError as error:
        logger.debug("net_connect goodbye not answered error=%s", type(error).__name__)
        return
    logger.debug("net_connect goodbye answered bytes=%d", answered)


def _log_attempt_failed(trace: _Trace, info: tuple | None, error: OSError) -> None:
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "net_connect attempt failed host=%s port=%s address=%s error=%s",
            trace.host,
            trace.port,
            "unknown" if info is None else _describe(info),
            error,
        )


def _log_exhausted(trace: _Trace, error: BaseException | None) -> None:
    flaky_log.failure(
        f"connect:{trace.host}:{trace.port}",
        "net_connect failed host=%s port=%s attempts=%d error=%s duration_ms=%d",
        trace.host,
        trace.port,
        trace.attempts,
        "none" if error is None else type(error).__name__,
        (time.monotonic() - trace.started) * 1000,
    )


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
    connect_seconds = 0.0

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        if timeout is not None and not timeout:
            message = "Non-blocking socket (timeout=0) is not supported"
            raise ValueError(message)
        started = time.monotonic()
        sock = create_connection((host, port), timeout, self.source_address)
        self.connect_seconds = time.monotonic() - started
        return sock


class IMAP4(imaplib.IMAP4):
    connect_seconds = 0.0

    def _create_socket(self, timeout: float | None) -> socket.socket:
        started = time.monotonic()
        sock = create_connection((self.host or None, self.port), timeout)
        self.connect_seconds = time.monotonic() - started
        return sock


class IMAP4TLS(imaplib.IMAP4_SSL):
    """IMAP over implicit TLS; ``tls_hostname`` overrides the name checked against the certificate."""

    def __init__(self, host: str, port: int, *, tls_hostname: str = "", **kwargs: object) -> None:
        self._tls_hostname = tls_hostname or host
        super().__init__(host, port, **kwargs)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        sock = create_connection((self.host or None, self.port), timeout)
        try:
            return self.ssl_context.wrap_socket(sock, server_hostname=self._tls_hostname)
        except BaseException:
            sock.close()
            raise


class HTTPConnection(http.client.HTTPConnection):
    _create_connection = staticmethod(create_connection)
