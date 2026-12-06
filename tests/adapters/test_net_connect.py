#!/usr/bin/env python3
#
# tests/adapters/test_net_connect.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Happy Eyeballs connect: a black-holed address family costs the attempt delay, not the timeout."""

from __future__ import annotations

import errno
import os
import socket
import socketserver
import ssl
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from app.adapters import net_connect, version_declaration
from app.adapters.imap_login import ImapLoginConfig, ImapLoginVerifier
from app.adapters.imap_quota import _GuardedImap
from app.adapters.v17 import service_probe
from app.adapters.version_declaration import NetworkBehaviourProbe

TIMEOUT = 5.0
SHORT_DEADLINE = 0.6
SLACK = 2.0
TWO_CONNECTIONS = 2
RESOLUTION_DEADLINE = 0.05
RESOLUTION_SLACK = 0.5
QUEUE_OVERFLOW_SLACK = 0.1
_BLACK_HOLE = ("2001:db8::1", 1, 0, 0)


@pytest.fixture(autouse=True)
def _fresh_log_state() -> None:
    net_connect.flaky_log.clear()


class _Unanswered:
    """A connect that never completes: the read end of a pipe never becomes writable."""

    def __init__(self) -> None:
        self._read, self._write = os.pipe()
        self.closed = False

    def setblocking(self, _flag: bool) -> None:
        pass

    def connect_ex(self, _address: object) -> int:
        return errno.EINPROGRESS

    def fileno(self) -> int:
        return self._read

    def close(self) -> None:
        if not self.closed:
            os.close(self._read)
            os.close(self._write)
        self.closed = True


@pytest.fixture
def black_holed_ipv6(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[_Unanswered]]:
    """Every name resolves to a dead IPv6 address first and to 127.0.0.1 with the requested port second."""
    losers: list[_Unanswered] = []

    def resolve(_host: str | None, port: int, *_args: object) -> list[tuple]:
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", _BLACK_HOLE),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    def new_socket(family: int, kind: int, proto: int) -> object:
        if family == socket.AF_INET6:
            losers.append(_Unanswered())
            return losers[-1]
        return socket.socket(family, kind, proto)

    monkeypatch.setattr(net_connect, "_getaddrinfo", resolve)
    monkeypatch.setattr(net_connect, "_new_socket", new_socket)
    yield losers
    for loser in losers:
        assert loser.closed


class _Greeting(socketserver.StreamRequestHandler):
    greeting = b"220 dms.test ESMTP\r\n"
    imap = False

    def handle(self) -> None:
        self.wfile.write(self.greeting)
        for line in self.rfile:
            command = line.strip().upper()
            if self.imap:
                tag, _, verb = line.decode().strip().partition(" ")
                if verb.upper() == "CAPABILITY":
                    self.wfile.write(f"* CAPABILITY IMAP4rev1\r\n{tag} OK done\r\n".encode())
                elif verb.upper() == "LOGOUT":
                    self.wfile.write(f"* BYE\r\n{tag} OK bye\r\n".encode())
                    return
            elif command.startswith(b"EHLO"):
                self.wfile.write(b"250-dms.test\r\n250 8BITMIME\r\n")
            elif command == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return


class _Imap(_Greeting):
    greeting = b"* OK IMAP4rev1 ready\r\n"
    imap = True


@contextmanager
def _serve(handler: type[socketserver.StreamRequestHandler]) -> Iterator[int]:
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_black_holed_first_address_costs_the_attempt_delay_not_the_timeout(
    black_holed_ipv6: list[_Unanswered],
) -> None:
    with _serve(_Greeting) as port:
        started = time.monotonic()
        with net_connect.create_connection(("dms", port), TIMEOUT) as sock:
            elapsed = time.monotonic() - started
            assert sock.getpeername() == ("127.0.0.1", port)
            assert sock.gettimeout() == TIMEOUT
    assert net_connect.ATTEMPT_DELAY <= elapsed < TIMEOUT / 4
    assert len(black_holed_ipv6) == 1


def test_the_other_family_is_tried_second_even_behind_several_dead_addresses(
    monkeypatch: pytest.MonkeyPatch, black_holed_ipv6: list[_Unanswered]
) -> None:
    def resolve(_host: str | None, port: int, *_args: object) -> list[tuple]:
        dead = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", _BLACK_HOLE)
        return [dead, dead, dead, (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(net_connect, "_getaddrinfo", resolve)
    with _serve(_Greeting) as port, net_connect.create_connection(("dms", port), TIMEOUT):
        pass
    assert len(black_holed_ipv6) == 1


def test_only_dead_addresses_end_at_the_overall_deadline(
    monkeypatch: pytest.MonkeyPatch, black_holed_ipv6: list[_Unanswered]
) -> None:
    def resolve(*_args: object) -> list[tuple]:
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", _BLACK_HOLE)] * 3

    monkeypatch.setattr(net_connect, "_getaddrinfo", resolve)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        net_connect.create_connection(("dms", 1), SHORT_DEADLINE)
    elapsed = time.monotonic() - started
    assert SHORT_DEADLINE <= elapsed < SHORT_DEADLINE + SLACK
    assert len(black_holed_ipv6) == len(resolve())


def test_name_resolution_is_included_in_the_connection_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    resolving = threading.Event()
    release = threading.Event()
    original = socket.getaddrinfo

    def slow_resolution(*args: object) -> list[tuple]:
        resolving.set()
        release.wait(2)
        return original(*args)

    monkeypatch.setattr(net_connect, "_getaddrinfo", slow_resolution)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            net_connect.create_connection(("127.0.0.1", 1), timeout=RESOLUTION_DEADLINE)
        assert resolving.wait(1)
        assert time.monotonic() - started < RESOLUTION_SLACK
        assert net_connect.close_resolver(timeout=0.01) is False
    finally:
        release.set()
        assert net_connect.close_resolver(timeout=1)


def test_a_hung_resolution_uses_one_worker_and_a_bounded_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    resolving = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def slow_resolution(host: str, port: int, *_args: object) -> list[tuple]:
        calls.append(host)
        if host == "host-0":
            resolving.set()
            release.wait(2)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(net_connect, "_getaddrinfo", slow_resolution)
    try:
        with pytest.raises(TimeoutError):
            net_connect.create_connection(("host-0", 1), timeout=0.02)
        assert resolving.wait(1)
        for index in range(1, net_connect.RESOLUTION_QUEUE_SIZE + 1):
            with pytest.raises(TimeoutError):
                net_connect.create_connection((f"host-{index}", 1), timeout=0.001)
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="queue is full"):
            net_connect.create_connection(("overflow", 1), timeout=1)
        assert time.monotonic() - started < QUEUE_OVERFLOW_SLACK
        assert calls == ["host-0"]
    finally:
        release.set()
        assert net_connect.close_resolver(timeout=1)


def test_a_refusal_leaves_a_pending_attempt_running_until_the_deadline(
    black_holed_ipv6: list[_Unanswered],
) -> None:
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        net_connect.create_connection(("dms", _closed_port()), SHORT_DEADLINE)
    assert time.monotonic() - started < SHORT_DEADLINE + SLACK
    assert black_holed_ipv6


def test_a_refused_only_address_raises_connection_refused() -> None:
    started = time.monotonic()
    with pytest.raises(ConnectionRefusedError):
        net_connect.create_connection(("127.0.0.1", _closed_port()), TIMEOUT)
    assert time.monotonic() - started < TIMEOUT / 4


def test_the_version_probe_skips_a_black_holed_address(
    monkeypatch: pytest.MonkeyPatch, black_holed_ipv6: list[_Unanswered]
) -> None:
    with _serve(_Imap) as imap_port, _serve(_Greeting) as smtp_port:
        monkeypatch.setattr(version_declaration, "IMAP_PORT", imap_port)
        monkeypatch.setattr(version_declaration, "SMTP_PORT", smtp_port)
        started = time.monotonic()
        readings = NetworkBehaviourProbe("dms", timeout=TIMEOUT)()
        elapsed = time.monotonic() - started
    assert "IMAP4rev1" in readings.imap_capabilities
    assert "8bitmime" in readings.smtp_features
    assert elapsed < TIMEOUT / 4
    assert len(black_holed_ipv6) == TWO_CONNECTIONS


def test_the_service_probe_skips_a_black_holed_address(black_holed_ipv6: list[_Unanswered]) -> None:
    with _serve(_Greeting) as port:
        started = time.monotonic()
        assert service_probe.check_smtp("dms", port=port, timeout=TIMEOUT) == ("active", "220 greeting and EHLO 250")
        assert service_probe.check_imaps("dms", port=port, timeout=TIMEOUT)[0] == "unknown"
        elapsed = time.monotonic() - started
    assert elapsed < TIMEOUT / 2
    assert len(black_holed_ipv6) == TWO_CONNECTIONS


def test_the_imap_login_skips_a_black_holed_address(black_holed_ipv6: list[_Unanswered]) -> None:
    connected = threading.Event()

    class _PlainImap(_Imap):
        def handle(self) -> None:
            connected.set()
            super().handle()

    with _serve(_PlainImap) as port:
        verifier = ImapLoginVerifier(ImapLoginConfig("dms", port, timeout=TIMEOUT, settle_seconds=0))
        started = time.monotonic()
        assert verifier.login("user@example.test", "secret") is None
        elapsed = time.monotonic() - started
    assert connected.is_set()
    assert elapsed < TIMEOUT / 4
    assert len(black_holed_ipv6) == 1


def test_the_quota_reader_skips_a_black_holed_address(black_holed_ipv6: list[_Unanswered]) -> None:
    connected = threading.Event()

    class _Plain(_Imap):
        def handle(self) -> None:
            connected.set()

    with _serve(_Plain) as port:
        started = time.monotonic()
        with pytest.raises(ssl.SSLError):
            _GuardedImap("dms", port, ssl.create_default_context(), "dms.test", TIMEOUT)
        elapsed = time.monotonic() - started
    assert connected.is_set()
    assert elapsed < TIMEOUT / 4
    assert len(black_holed_ipv6) == 1


def test_the_probe_and_the_connect_log_their_steps_without_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with _serve(_Imap) as imap_port, _serve(_Greeting) as smtp_port:
        monkeypatch.setattr(version_declaration, "IMAP_PORT", imap_port)
        monkeypatch.setattr(version_declaration, "SMTP_PORT", smtp_port)
        with caplog.at_level("DEBUG", logger="app.adapters"):
            NetworkBehaviourProbe("localhost", timeout=TIMEOUT)()
    text = caplog.text
    assert "version probe start protocol=imap host=localhost" in text
    assert "net_connect resolved host=localhost" in text
    assert "net_connect connected host=localhost" in text
    assert "version probe ok protocol=smtp" in text
    assert "connect_ms=" in text
    assert "WARNING" not in text


def test_a_refused_connect_is_debug_first_and_one_warning_on_the_third_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    port = _closed_port()
    with caplog.at_level("DEBUG", logger="app.adapters.net_connect"):
        for _ in range(3):
            with pytest.raises(ConnectionRefusedError):
                net_connect.create_connection(("127.0.0.1", port), TIMEOUT)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "net_connect failed host=127.0.0.1" in warnings[0]
    assert "repeated=3" in warnings[0]


def test_end_conversation_sends_the_goodbye_and_survives_a_silent_peer() -> None:
    client, server = socket.socketpair()
    with client, server:
        server.sendall(b"221 bye\r\n")
        net_connect.end_conversation(client, b"QUIT\r\n", wait=0.2)
        assert server.recv(16) == b"QUIT\r\n"
        net_connect.end_conversation(client, b"QUIT\r\n", wait=0.05)


def test_race_opens_no_socket_once_the_clock_passed_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple] = []
    monkeypatch.setattr(net_connect.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(net_connect, "_start", lambda info, *_args: started.append(info))
    trace = net_connect._Trace("host", 1, 0.0)  # noqa: SLF001
    with pytest.raises(TimeoutError):
        net_connect._race([("a",), ("b",)], 1.0, None, trace)  # noqa: SLF001
    assert started == []
