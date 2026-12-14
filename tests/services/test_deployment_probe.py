#!/usr/bin/env python3
#
# tests/services/test_deployment_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The deployment probe measures sockets, certificates and logins; what it cannot measure stays unknown."""

from __future__ import annotations

import errno
import os
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app.adapters import net_connect
from app.services.deployment_probe import ProbeEndpoints, SocketDeploymentProbe
from app.services.onboarding_verification import ProbeTarget
from app.services.tls_probe import CertificateInfo, TlsMode, TlsProbeError, TlsTimeoutError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from app.adapters.imap_login import ImapLoginConfig

HOSTNAME = "mail.example.org"
ADDRESS = "postmaster@example.org"
CREDENTIAL = "Correct horse battery 7"
PROBE_TIMEOUT = 2.0
POSTSCREEN_GREET_WAIT = 10.0
NOW = datetime(2026, 11, 30, tzinfo=UTC)
CERT = CertificateInfo((HOSTNAME,), NOW - timedelta(days=1), NOW + timedelta(days=30))


class FakeTls:
    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.calls: list[tuple[int, TlsMode]] = []

    def fetch(self, host: str, port: int, mode: TlsMode, timeout: float) -> CertificateInfo:
        self.calls.append((port, mode))
        assert host and timeout
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer  # type: ignore[return-value]


class FakeLogin:
    def __init__(self, good: bool | None, wrong: bool | None = False) -> None:
        self.good, self.wrong = good, wrong
        self.configs: list[ImapLoginConfig] = []
        self.sent: list[str] = []

    def factory(self, config: ImapLoginConfig) -> Callable[[str, str], bool | None]:
        self.configs.append(config)

        def login(address: str, password: str) -> bool | None:
            assert address == ADDRESS
            self.sent.append(password)
            return self.good if password == CREDENTIAL else self.wrong

        return login


def serve_greeting(banner: bytes) -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)

    def serve() -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            client.sendall(banner)
            client.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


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
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 1, 0, 0)),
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


@pytest.fixture
def greeting_server() -> Iterator[int]:
    yield from serve_greeting(f"220 {HOSTNAME.upper()} ESMTP Postfix\r\n".encode())


@pytest.fixture
def postscreen_server() -> Iterator[int]:
    yield from serve_greeting(f"220-{HOSTNAME} ESMTP\r\n".encode())


def serve_chunks(chunks: list[bytes], *, pause: float = 0.05, hold: float = 0.0) -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)

    def serve() -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            for chunk in chunks:
                client.sendall(chunk)
                time.sleep(pause)
            time.sleep(hold)
            client.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def greeting_of(chunks: list[bytes], *, hold: float = 0.0) -> tuple[str | None, bool | None]:
    server = serve_chunks(chunks, hold=hold)
    try:
        endpoints = ProbeEndpoints("127.0.0.1", smtp_port=next(server), timeout=0.6)
        seen = SocketDeploymentProbe(endpoints, FakeTls(CERT), FakeLogin(good=True))(
            ProbeTarget(HOSTNAME, ADDRESS, None)
        )
    finally:
        server.close()
    return seen.variables["OVERRIDE_HOSTNAME"], seen.smtp


def test_a_greeting_split_across_segments_is_evaluated_as_a_whole() -> None:
    assert greeting_of([b"220 mail.acme-", b"corp.de ESMTP\r", b"\n"]) == ("mail.acme-corp.de", True)


def test_a_multiline_greeting_is_evaluated_by_its_final_line() -> None:
    assert greeting_of([b"220-first.example ESMTP\r\n220-more\r\n", b"220 final.example ESMTP\r\n"]) == (
        "final.example",
        True,
    )


def test_a_greeting_without_line_end_is_not_verified() -> None:
    assert greeting_of([b"220 mail.acme-corp.de ESMTP"], hold=1.0) == (None, None)


def test_a_greeting_delayed_by_postscreen_is_awaited_beyond_the_probe_timeout() -> None:
    server = serve_chunks([b"", b"220 mail.acme-corp.de ESMTP\r\n"], pause=0.8)
    try:
        endpoints = ProbeEndpoints("127.0.0.1", smtp_port=next(server), timeout=0.3, smtp_tls_timeout=5.0)
        seen = SocketDeploymentProbe(endpoints, FakeTls(CERT), FakeLogin(good=True))(
            ProbeTarget(HOSTNAME, ADDRESS, None)
        )
    finally:
        server.close()
    assert (seen.variables["OVERRIDE_HOSTNAME"], seen.smtp) == ("mail.acme-corp.de", True)


def test_a_greeting_beyond_the_size_limit_is_not_verified() -> None:
    assert greeting_of([b"220 " + b"a" * 600]) == (None, None)


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def probe(port: int, tls: FakeTls, login: FakeLogin) -> SocketDeploymentProbe:
    return SocketDeploymentProbe(
        ProbeEndpoints("127.0.0.1", smtp_port=port, imap_port=993, timeout=PROBE_TIMEOUT), tls, login.factory
    )


def test_a_running_server_is_measured_from_its_greeting_certificate_and_logins(greeting_server: int) -> None:
    login = FakeLogin(good=True, wrong=False)
    seen = probe(greeting_server, FakeTls(CERT), login)(ProbeTarget(HOSTNAME, ADDRESS, CREDENTIAL))
    assert (seen.running, seen.smtp, seen.imap) == (True, True, True)
    assert seen.variables == {"OVERRIDE_HOSTNAME": HOSTNAME}
    assert (seen.login_accepted, seen.wrong_login_rejected, seen.postmaster_exists) == (True, True, True)
    assert seen.smtp_certificate == CERT
    assert login.configs[0].tls_hostname == HOSTNAME
    assert login.configs[0].settle_seconds == 0


def test_a_postscreen_first_contact_greeting_proves_smtp_but_names_no_host(postscreen_server: int) -> None:
    seen = probe(postscreen_server, FakeTls(CERT), FakeLogin(good=True))(ProbeTarget(HOSTNAME, ADDRESS, None))
    assert seen.smtp is True
    assert seen.variables == {"OVERRIDE_HOSTNAME": None}


def test_the_smtp_certificate_wait_outlasts_the_postscreen_greet_wait(greeting_server: int) -> None:
    class Timeouts(FakeTls):
        def fetch(self, host: str, port: int, mode: TlsMode, timeout: float) -> CertificateInfo:
            self.timeouts = [*getattr(self, "timeouts", []), (port, timeout)]
            return super().fetch(host, port, mode, timeout)

    tls = Timeouts(CERT)
    probe(greeting_server, tls, FakeLogin(good=True))(ProbeTarget(HOSTNAME, ADDRESS, None))
    waits = dict(tls.timeouts)
    assert waits[greeting_server] >= POSTSCREEN_GREET_WAIT
    assert waits[993] == PROBE_TIMEOUT


def test_an_accepted_wrong_password_is_reported_as_not_rejected(greeting_server: int) -> None:
    seen = probe(greeting_server, FakeTls(CERT), FakeLogin(good=True, wrong=True))(
        ProbeTarget(HOSTNAME, ADDRESS, CREDENTIAL)
    )
    assert seen.wrong_login_rejected is False


def test_a_refused_login_is_a_measured_failure_and_the_wrong_password_is_not_tried(greeting_server: int) -> None:
    login = FakeLogin(good=False)
    seen = probe(greeting_server, FakeTls(CERT), login)(ProbeTarget(HOSTNAME, ADDRESS, CREDENTIAL))
    assert seen.login_accepted is False
    assert seen.wrong_login_rejected is None
    assert login.sent == [CREDENTIAL]


def test_without_the_wizard_password_the_login_stays_unknown(greeting_server: int) -> None:
    login = FakeLogin(good=True)
    seen = probe(greeting_server, FakeTls(CERT), login)(ProbeTarget(HOSTNAME, ADDRESS, None))
    assert (seen.login_accepted, seen.wrong_login_rejected) == (None, None)
    assert login.sent == []


def test_a_server_that_refuses_connections_is_measured_as_not_running() -> None:
    seen = probe(unused_port(), FakeTls(TlsProbeError("refused")), FakeLogin(good=True))(
        ProbeTarget(HOSTNAME, ADDRESS, CREDENTIAL)
    )
    assert (seen.running, seen.smtp, seen.imap) == (False, False, False)
    assert seen.login_accepted is None
    assert seen.variables == {"OVERRIDE_HOSTNAME": None}


def test_a_timeout_stays_unknown() -> None:
    seen = probe(unused_port(), FakeTls(TlsTimeoutError("slow")), FakeLogin(good=True))(
        ProbeTarget(HOSTNAME, ADDRESS, CREDENTIAL)
    )
    assert seen.imap is None
    assert seen.running is None


def test_the_self_signed_certificate_of_the_wizard_is_the_login_trust_anchor(
    greeting_server: int, tmp_path: Path
) -> None:
    login = FakeLogin(good=True)
    endpoints = ProbeEndpoints("127.0.0.1", smtp_port=greeting_server, timeout=2.0, tls_dir=tmp_path)
    SocketDeploymentProbe(endpoints, FakeTls(CERT), login.factory)(
        ProbeTarget(HOSTNAME, ADDRESS, CREDENTIAL, self_signed=True)
    )
    assert login.configs[0].ca_file == tmp_path / "fullchain.pem"


def test_a_black_holed_ipv6_address_does_not_cost_the_greeting_its_timeout(
    black_holed_ipv6: list[_Unanswered], greeting_server: int
) -> None:
    timeout = 10.0
    endpoints = ProbeEndpoints("mail.test", smtp_port=greeting_server, timeout=timeout)
    started = time.monotonic()
    seen = SocketDeploymentProbe(endpoints, FakeTls(CERT), FakeLogin(good=True))(ProbeTarget(HOSTNAME, ADDRESS, None))
    assert time.monotonic() - started < timeout / 4
    assert (seen.variables["OVERRIDE_HOSTNAME"], seen.smtp) == (HOSTNAME, True)
    assert len(black_holed_ipv6) == 1


def test_the_greeting_read_ends_with_quit_and_not_with_a_lost_connection() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    received: list[bytes] = []

    def serve() -> None:
        client, _ = server.accept()
        with client:
            client.sendall(f"220 {HOSTNAME} ESMTP\r\n".encode())
            received.append(client.recv(64))
            client.sendall(b"221 bye\r\n")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        endpoints = ProbeEndpoints("127.0.0.1", smtp_port=server.getsockname()[1], timeout=PROBE_TIMEOUT)
        seen = SocketDeploymentProbe(endpoints, FakeTls(CERT), FakeLogin(good=True))(
            ProbeTarget(HOSTNAME, ADDRESS, None)
        )
        assert (seen.variables["OVERRIDE_HOSTNAME"], seen.smtp) == (HOSTNAME.lower(), True)
    finally:
        thread.join(5)
        server.close()
    assert received == [b"QUIT\r\n"]
