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
from hypothesis import given, settings
from hypothesis import strategies as st

from app.adapters.v17 import start_probe
from app.adapters.v17.start_probe import RunningObservation, observe_message_size_limit, parse_ehlo_size

GREETING = b"220 mail.example.test ESMTP\r\n"
ADVERTISED_SIZE = 52428800
REPLY = b"250-mail.example.test\r\n250-PIPELINING\r\n250-SIZE 52428800\r\n250 8BITMIME\r\n"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (GREETING + REPLY, 52428800),
        (b"220-postscreen\r\n" + GREETING + REPLY + b"221 Bye\r\n", 52428800),
        (GREETING + b"250 SIZE 0\r\n", 0),
        (GREETING + b"250-SIZE 0\r\n250 mail.example.test221 Bye\r\n", 0),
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
        (b"220-postscreen\r\n", None),
        (GREETING + b"250-a\r\n250 8BITMIME\r\n", None),
        (GREETING + b"250-SIZELIMIT 5\r\n250 OK\r\n", None),
        (GREETING + b"250-SIZE +5\r\n250 OK\r\n", None),
        (GREETING + b"250-SIZE \xd9\xa3\r\n250 OK\r\n", None),
        (GREETING, None),
    ],
)
def test_parse_ehlo_size(data: bytes, expected: int | None) -> None:
    assert parse_ehlo_size(data) == expected


def test_parse_ehlo_size_accepts_exactly_the_byte_limit_and_rejects_one_more() -> None:
    padding = start_probe.EHLO_LIMIT - len(GREETING + REPLY)
    assert parse_ehlo_size(GREETING + REPLY + b"x" * padding) == ADVERTISED_SIZE
    assert parse_ehlo_size(GREETING + REPLY + b"x" * (padding + 1)) is None


EXAMPLES = settings(max_examples=200, deadline=None)
_SIZE_NUMBERS = st.one_of(
    st.integers(min_value=0, max_value=2**40).map(str),
    st.sampled_from(["", "x", "010", "00", "-1", "+5", "5 6", "1e3", "\u0663"]),
)
_PLAIN_LINES = st.sampled_from(["mail.example.test", "PIPELINING", "8BITMIME", "STARTTLS", "SIZELIMIT 5"])
_REPLY_LINE = st.one_of(_PLAIN_LINES, _SIZE_NUMBERS.map(lambda number: f"SIZE {number}"), st.just("SIZE"))


def _canonical(number: str) -> bool:
    return number.isascii() and number.isdigit() and (number == "0" or not number.startswith("0"))


@st.composite
def conversations(draw: st.DrawFn) -> tuple[bytes, int | None]:
    """A greeting plus EHLO reply built from independent choices, with the number the evidence supports."""
    texts = draw(st.lists(_REPLY_LINE, max_size=5))
    greeting = draw(st.sampled_from(["final", "refused", "unfinished"]))
    ending = draw(st.sampled_from(["complete", "unfinished", "error", "cut"]))
    # A line "cut" mid-way ends the stream; a trailer glued to it would complete that line, not follow it.
    trailer = draw(st.sampled_from([b"", b"221 Bye\r\n"])) if ending != "cut" else b""
    padding = draw(st.sampled_from([0, 0, 0, 1, 2000, 5000]))

    data = b"".join(b"220-banner\r\n" for _ in range(draw(st.integers(0, 2))))
    data += {"final": b"220 host ESMTP\r\n", "refused": b"421 busy\r\n", "unfinished": b""}[greeting]
    for index, text in enumerate(texts):
        last = index == len(texts) - 1
        separator = " " if last and ending in {"complete", "cut"} else "-"
        data += f"250{separator}{text}".encode()
        data += b"" if last and ending == "cut" else b"\r\n"
    data += b"500 no\r\n" if ending == "error" else b""
    data += trailer + b"x" * padding

    sizes = [text for text in texts if text == "SIZE" or text.startswith("SIZE ")]
    supported = greeting == "final" and ending == "complete" and bool(texts) and len(data) <= start_probe.EHLO_LIMIT
    if supported and len(sizes) == 1 and _canonical(sizes[0][5:]):
        return data, int(sizes[0][5:])
    return data, None


@EXAMPLES
@given(case=conversations())
def test_property_5_size_comes_only_from_unambiguous_evidence(case: tuple[bytes, int | None]) -> None:
    data, expected = case
    assert parse_ehlo_size(data) == expected


@EXAMPLES
@given(data=st.binary(max_size=64))
def test_property_5_arbitrary_bytes_never_raise_and_give_a_non_negative_size_or_none(data: bytes) -> None:
    size = parse_ehlo_size(data)
    assert size is None or size >= 0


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


@pytest.mark.parametrize(
    "reply",
    [b"", b"250-" + b"x" * (2 * start_probe.EHLO_LIMIT) + b"\r\n250 SIZE 5\r\n"],
    ids=["aborted", "oversized"],
)
def test_reader_with_an_aborted_or_oversized_reply_is_unknown(monkeypatch: pytest.MonkeyPatch, reply: bytes) -> None:
    observation, _received = _observe(monkeypatch, GREETING, reply)
    assert (observation.state, observation.value) == ("unknown", None)


def test_reader_without_a_final_greeting_is_unknown_and_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    observation, received = _observe(monkeypatch, b"220-postscreen\r\n", REPLY, timeout=0.3)
    assert (observation.state, observation.value) == ("unknown", None)
    assert not any(received)
