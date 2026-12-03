#!/usr/bin/env python3
#
# tests/services/test_tls_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""SocketTlsProbe: bounded address lookup, public-address rule, fallback across resolved addresses."""

from __future__ import annotations

import errno
import os
import socket
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from app.adapters import net_connect
from app.services import tls_probe
from app.services.tls_probe import (
    CertificateInfo,
    SocketTlsProbe,
    TlsMode,
    TlsProbeError,
    TlsTargetNotAllowedError,
    TlsTimeoutError,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

INFO = CertificateInfo(("mail.example.org",), datetime(2026, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
MAX_WAIT = 3
V4_PUBLIC = "93.184.216.34"
V6_PUBLIC = "2606:2800:220:1:248:1893:25c8:1946"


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


def _answers(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    monkeypatch.setattr(tls_probe, "_resolve", lambda *_args: set(addresses))


def _record_connects(monkeypatch: pytest.MonkeyPatch, failing: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def fetch(host: str, address: str, *_rest: object) -> CertificateInfo:
        calls.append((host, address))
        if address in failing:
            message = "refused"
            raise TlsProbeError(message)
        return INFO

    monkeypatch.setattr(SocketTlsProbe, "_fetch", staticmethod(fetch))
    return calls


@pytest.mark.parametrize("public_only", [True, False])
def test_a_blocking_address_lookup_is_bounded_by_the_deadline(
    monkeypatch: pytest.MonkeyPatch, public_only: bool
) -> None:
    release = threading.Event()
    monkeypatch.setattr(tls_probe.socket, "getaddrinfo", lambda *_args, **_kwargs: release.wait(10) and [])
    started = time.monotonic()
    try:
        with pytest.raises(TlsTimeoutError):
            SocketTlsProbe(public_only=public_only).fetch("mail.example.org", 465, TlsMode.IMPLICIT, 0.2)
        assert time.monotonic() - started < MAX_WAIT
    finally:
        release.set()


def test_an_exhausted_deadline_stops_before_any_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_args: object) -> set[str]:
        time.sleep(0.05)
        return {V4_PUBLIC}

    monkeypatch.setattr(tls_probe, "_resolve", slow)
    calls = _record_connects(monkeypatch)
    with pytest.raises(TlsTimeoutError):
        SocketTlsProbe().fetch("mail.example.org", 465, TlsMode.IMPLICIT, 0.01)
    assert calls == []


def test_an_internal_hostname_is_resolved_and_probed_by_address_with_its_name_kept_for_sni(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, "10.0.0.5")
    calls = _record_connects(monkeypatch)
    assert SocketTlsProbe().fetch("mailserver", 465, TlsMode.IMPLICIT, 5) == INFO
    assert calls == [("mailserver", "10.0.0.5")]


def test_public_mode_refuses_the_whole_request_when_any_answer_is_not_public(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_connects(monkeypatch)
    for answers in (("10.0.0.5",), (V4_PUBLIC, "127.0.0.1"), (V6_PUBLIC, "fd00::1")):
        _answers(monkeypatch, *answers)
        with pytest.raises(TlsTargetNotAllowedError):
            SocketTlsProbe(public_only=True).fetch("mail.example.org", 465, TlsMode.IMPLICIT, 5)
    assert calls == []


def test_public_mode_allows_a_configured_private_endpoint_and_public_dual_stack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _record_connects(monkeypatch)
    _answers(monkeypatch, "10.0.0.5")
    allowed = SocketTlsProbe(public_only=True, private_allowed=frozenset({("mail.example.org", 465)}))
    assert allowed.fetch("mail.example.org", 465, TlsMode.IMPLICIT, 5) == INFO
    _answers(monkeypatch, V4_PUBLIC, V6_PUBLIC)
    assert SocketTlsProbe(public_only=True).fetch("mail.example.org", 465, TlsMode.IMPLICIT, 5) == INFO
    assert calls[0] == ("mail.example.org", "10.0.0.5")


def test_the_next_resolved_address_is_tried_when_the_first_one_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, V4_PUBLIC, V6_PUBLIC)
    first, second = sorted((V4_PUBLIC, V6_PUBLIC))
    calls = _record_connects(monkeypatch, failing=frozenset({first}))
    assert SocketTlsProbe(public_only=True).fetch("mail.example.org", 465, TlsMode.IMPLICIT, 5) == INFO
    assert calls == [("mail.example.org", first), ("mail.example.org", second)]


def test_the_last_failure_is_reported_when_every_address_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, V4_PUBLIC, V6_PUBLIC)
    _record_connects(monkeypatch, failing=frozenset({V4_PUBLIC, V6_PUBLIC}))
    with pytest.raises(TlsProbeError):
        SocketTlsProbe().fetch("mail.example.org", 465, TlsMode.IMPLICIT, 5)


def test_a_black_holed_ipv6_address_does_not_cost_the_fetch_its_timeout(
    monkeypatch: pytest.MonkeyPatch, black_holed_ipv6: list[_Unanswered]
) -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    accepted = threading.Event()

    def hang_up() -> None:
        client, _ = server.accept()
        accepted.set()
        client.close()

    threading.Thread(target=hang_up, daemon=True).start()
    _answers(monkeypatch, "127.0.0.1")
    timeout = 10.0
    started = time.monotonic()
    try:
        with pytest.raises(TlsProbeError) as raised:
            SocketTlsProbe().fetch("mail.test", server.getsockname()[1], TlsMode.IMPLICIT, timeout)
    finally:
        server.close()
    assert time.monotonic() - started < timeout / 4
    assert not isinstance(raised.value, TlsTimeoutError)
    assert accepted.is_set()
    assert len(black_holed_ipv6) == 1
