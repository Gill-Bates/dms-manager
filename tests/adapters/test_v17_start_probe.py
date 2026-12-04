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


def _serve(server: socket.socket, script: list[bytes], received: list[bytes]) -> threading.Thread:
    def run() -> None:
        with server:
            for chunk in script:
                server.sendall(chunk)
                if chunk is script[-1]:
                    break
                received.append(server.recv(256))
            server.settimeout(1)
            with contextlib.suppress(OSError):
                received.append(server.recv(256))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _observe(
    monkeypatch: pytest.MonkeyPatch, script: list[bytes], **kwargs: float
) -> tuple[RunningObservation, list[bytes]]:
    client, server = socket.socketpair()
    monkeypatch.setattr(start_probe.net_connect, "create_connection", lambda *_args, **_kwargs: client)
    received: list[bytes] = []
    thread = _serve(server, script, received)
    observation = observe_message_size_limit("mail.example.test", **kwargs)
    thread.join(5)
    return observation, received


def test_reader_sends_ehlo_then_quit_and_reports_the_size(monkeypatch: pytest.MonkeyPatch) -> None:
    observation, received = _observe(monkeypatch, [b"220-postscreen\r\n", GREETING, REPLY])
    assert (observation.state, observation.value, observation.source) == ("known", 52428800, "ehlo_size")
    assert observation.key == "mail.message_size_limit"
    assert observation.started_at <= observation.observed_at
    assert b"".join(received) == b"EHLO dms-manager.invalid\r\nQUIT\r\n"


def test_reader_without_a_final_greeting_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    observation, received = _observe(monkeypatch, [b"220-postscreen\r\n"], timeout=0.3)
    assert (observation.state, observation.value) == ("unknown", None)
    assert received == [b""] or all(not chunk for chunk in received)
