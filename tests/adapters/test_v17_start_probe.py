#!/usr/bin/env python3
#
# tests/adapters/test_v17_start_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""EHLO SIZE reader of DmsAdapterV17: parser basics and the conversation over a local socket pair."""

from __future__ import annotations

import contextlib
import socket
import threading

import pytest

from app.adapters.v17 import start_probe
from app.adapters.v17.start_probe import RunningObservation, observe_message_size_limit, parse_ehlo_size

GREETING = b"220 mail.example.test ESMTP\r\n"
REPLY = b"250-mail.example.test\r\n250-PIPELINING\r\n250-SIZE 52428800\r\n250 8BITMIME\r\n"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (GREETING + REPLY, 52428800),
        (b"220-postscreen\r\n" + GREETING + REPLY + b"221 Bye\r\n", 52428800),
        (GREETING + b"250 SIZE 0\r\n", 0),
        (GREETING + b"250-a\r\n250 SIZE\r\n", None),
        (GREETING + b"250-SIZE 1\r\n250 SIZE 1\r\n", None),
        (GREETING + b"250-SIZE 010\r\n250 OK\r\n", None),
        (GREETING + b"250-SIZE x\r\n250 OK\r\n", None),
        (GREETING + b"250-SIZE 5\r\n", None),
        (GREETING + b"250-a\r\n250 SIZE 5", None),
        (b"220-postscreen\r\n250 SIZE 5\r\n", None),
        (GREETING + b"250-SIZE 5\r\n500 no\r\n", None),
        (GREETING + REPLY + b"x" * start_probe.EHLO_LIMIT, None),
        (b"", None),
    ],
)
def test_parse_ehlo_size(data: bytes, expected: int | None) -> None:
    assert parse_ehlo_size(data) == expected


def _serve(server: socket.socket, greeting: bytes, reply: bytes, received: list[bytes]) -> threading.Thread:
    """Send the greeting at once, answer the first client line with ``reply`` and record what the client sends."""

    def run() -> None:
        with server:
            server.settimeout(2)
            with contextlib.suppress(OSError):
                server.sendall(greeting)
                received.append(server.recv(256))
                server.sendall(reply)
                received.append(server.recv(256))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _observe(
    monkeypatch: pytest.MonkeyPatch, greeting: bytes, reply: bytes, **kwargs: float
) -> tuple[RunningObservation, list[bytes]]:
    client, server = socket.socketpair()
    monkeypatch.setattr(start_probe.net_connect, "create_connection", lambda *_args, **_kwargs: client)
    received: list[bytes] = []
    thread = _serve(server, greeting, reply, received)
    observation = observe_message_size_limit("mail.example.test", **kwargs)
    thread.join(5)
    return observation, received


def test_reader_sends_ehlo_then_quit_and_reports_the_size(monkeypatch: pytest.MonkeyPatch) -> None:
    observation, received = _observe(monkeypatch, b"220-postscreen\r\n" + GREETING, REPLY)
    assert (observation.state, observation.value, observation.source) == ("known", 52428800, "ehlo_size")
    assert observation.key == "mail.message_size_limit"
    assert observation.started_at <= observation.observed_at
    assert received == [b"EHLO dms-manager.invalid\r\n", b"QUIT\r\n"]


def test_reader_without_a_final_greeting_is_unknown_and_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    observation, received = _observe(monkeypatch, b"220-postscreen\r\n", REPLY, timeout=0.3)
    assert (observation.state, observation.value) == ("unknown", None)
    assert not any(received)
