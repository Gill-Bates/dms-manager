#!/usr/bin/env python3
#
# tests/services/test_log_events.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The log parser and classification: kinds, titles, secondary lines, time handling and the one filter predicate."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.services.log_events import LogFilter, parse, prepare, skipped_marker

P = "2026-12-02T18:2{minute}:39.406383+00:00 9ca7caa6420a"
MAX_PREPARED = 4200
NOW = datetime(2026, 12, 2, 18, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("category", "line", "kind", "title", "detail"),
    [
        (
            "imap",
            (
                f"{P.format(minute=2)} dovecot: imap-login: Login aborted: Logged out (no auth attempts in 0 "
                "secs): user=<>, rip=192.0.2.1"
            ),
            "info",
            "Login aborted",
            "imap-login · No authentication attempted",
        ),
        (
            "imap",
            (
                f"{P.format(minute=2)} dovecot: imap-login: Disconnected: Connection closed (no auth attempts in "
                "0 secs): user=<>"
            ),
            "info",
            "Connection closed",
            "imap-login · No authentication attempted",
        ),
        (
            "imap",
            (
                f"{P.format(minute=3)} dovecot: imap-login: Login: user=<postmaster@cirrio.de>, method=PLAIN, "
                "rip=192.0.2.1"
            ),
            "success",
            "Login successful",
            "postmaster@cirrio.de · PLAIN",
        ),
        (
            "imap",
            (
                f"{P.format(minute=3)} dovecot: imap-login: Disconnected: Connection closed (auth failed, 1 "
                "attempts in 2 secs): user=<a@b.de>, rip=192.0.2.1"
            ),
            "warning",
            "Authentication failed",
            "imap-login · 1 failed attempt",
        ),
        (
            "smtp",
            (
                f"{P.format(minute=4)} postfix/lmtp[1907]: EE82A40529: to=<postmaster@cirrio.de>, "
                "relay=sv3.cirrio.de[/var/run/dovecot/lmtp], delay=2.3, dsn=2.0.0, status=sent (250 2.0.0 Saved)"
            ),
            "success",
            "Delivered",
            "postmaster@cirrio.de · sv3.cirrio.de[/var/run/dovecot/lmtp]",
        ),
        (
            "smtp",
            (
                f"{P.format(minute=4)} postfix/smtp[9]: AB12CD34EF: to=<a@b.de>, relay=x[192.0.2.9]:25, "
                "status=bounced (host said: 550 no)"
            ),
            "error",
            "Delivery failed",
            "a@b.de · host said: 550 no",
        ),
        (
            "smtp",
            (
                f"{P.format(minute=4)} postfix/smtp[9]: AB12CD34EF: to=<a@b.de>, relay=none, status=deferred "
                "(connect refused)"
            ),
            "warning",
            "Delivery deferred",
            "a@b.de · connect refused",
        ),
        (
            "smtp",
            f"{P.format(minute=5)} postfix/postscreen[1160]: PASS NEW [2a03:4000:15:d7:9887:b3ff:fed7:e836]:56628",
            "info",
            "Client passed screening",
            "2a03:4000:15:d7:9887:b3ff:fed7:e836",
        ),
        (
            "smtp",
            (
                f"{P.format(minute=5)} postfix/smtpd[1]: warning: unknown[192.0.2.7]: SASL LOGIN authentication "
                "failed: UGFzc3dvcmQ6"
            ),
            "warning",
            "Authentication failed",
            "postfix/smtpd · 192.0.2.7",
        ),
        (
            "smtp",
            f"{P.format(minute=5)} postfix/smtpd[1]: NOQUEUE: reject: RCPT from x[192.0.2.7]: 554 5.7.1 denied",
            "warning",
            "Message rejected",
            "192.0.2.7 · 554 5.7.1",
        ),
        (
            "smtp",
            (
                f"{P.format(minute=5)} postfix/qmgr[1121]: EE82A40529: from=<tobias@steiner.rs>, size=1505, "
                "nrcpt=1 (queue active)"
            ),
            "info",
            "Queued",
            "tobias@steiner.rs · postfix/qmgr",
        ),
        (
            "smtp",
            f"{P.format(minute=5)} postfix/anvil[1]: fatal: cannot open file",
            "error",
            "Error",
            "postfix/anvil · cannot open file",
        ),
    ],
)
def test_lines_are_classified_by_what_happened(category: str, line: str, kind: str, title: str, detail: str) -> None:
    event = parse(category, prepare(line))
    assert (event.kind, event.title, event.detail) == (kind, title, detail)
    assert event.raw == line and event.host == "9ca7caa6420a"


def test_a_stored_mail_names_the_mailbox_and_the_address_from_the_user_part() -> None:
    line = (
        f"{P.format(minute=6)} dovecot: lmtp(postmaster@cirrio.de)<1908><x>: "
        "sieve: msgid=<m>: stored mail into mailbox 'INBOX'"
    )
    event = parse("smtp", line)
    assert (event.kind, event.title, event.address) == ("success", "Stored in mailbox", "postmaster@cirrio.de")
    assert event.detail == "postmaster@cirrio.de · INBOX" and event.component == "dovecot lmtp"


def test_a_probe_without_authentication_is_never_a_warning() -> None:
    probe = f"{P.format(minute=2)} dovecot: imap-login: Login aborted: Logged out (no auth attempts in 0 secs): user=<>"
    assert parse("imap", probe).kind == "info"


def test_timestamps_are_converted_to_utc_with_a_machine_readable_form() -> None:
    event = parse("imap", "2026-12-02T20:24:04.406383+02:00 h dovecot: imap-login: Login: user=<a@b.de>, method=PLAIN")
    assert event.clock == "18:24:04" and event.iso == "2026-12-02T18:24:04.406Z"


def test_rspamd_lines_are_read_as_utc_and_rated_by_action() -> None:
    reject = (
        "2026-12-02 18:24:04 #12(rspamd_proc) <abc>; task; "
        "rspamd_task_write_log: from: <a@b.de>, (default: F (reject): [15.2/15.0] [A])"
    )
    event = parse("spam", reject)
    assert (event.kind, event.title, event.detail) == ("warning", "Spam rejected", "a@b.de · score 15.2")
    assert event.iso == "2026-12-02T18:24:04.000Z" and event.component == "rspamd task"
    clean = reject.replace("F (reject)", "F (no action)")
    assert parse("spam", clean).kind == "info"


def test_an_unknown_format_stays_the_raw_line() -> None:
    event = parse("smtp", "something nobody planned for")
    assert (event.kind, event.title, event.at, event.iso, event.detail) == ("info", event.raw, None, "", "")


def test_secrets_are_masked_before_parsing_and_long_lines_are_bounded() -> None:
    masked = prepare(f"{P.format(minute=1)} postfix/smtpd[1]: AUTH PLAIN dGVzdAB0ZXN0AHNlY3JldA== password=hunter2")
    assert "dGVzdAB0ZXN0AHNlY3JldA==" not in masked and "hunter2" not in masked
    assert prepare("x" * 9000).endswith(" …") and len(prepare("x" * 9000)) < MAX_PREPARED


def test_filter_matches_kind_text_and_time_range() -> None:
    old = parse("imap", "2026-12-02T16:20:39+00:00 h dovecot: imap-login: Login: user=<a@b.de>, method=PLAIN")
    recent = parse("imap", f"{P.format(minute=9)} dovecot: imap-login: Login: user=<c@d.de>, method=PLAIN")
    unknown = parse("imap", "plain text")
    assert LogFilter.of(kind="success").matches(old, NOW) and not LogFilter.of(kind="error").matches(old, NOW)
    assert LogFilter.of(q="C@D.DE").matches(recent, NOW) and not LogFilter.of(q="c@d.de").matches(old, NOW)
    window = LogFilter.of(range_="15m")
    assert window.matches(recent, NOW) and not window.matches(old, NOW) and not window.matches(unknown, NOW)
    assert LogFilter.of(kind="bogus", range_="forever") == LogFilter()


@pytest.mark.parametrize(
    ("text", "line", "found"),
    [
        ("LOGIN: user", "dovecot: Login: user=<a@b.de>", True),
        ("n: us", "dovecot: Login: user=<a@b.de>", True),
        (".*", "dovecot: Login: user=<a@b.de>", False),
        ("a.b", "x a.b y", True),
        ("a.b", "x axb y", False),
        ("[a-z]+", "abc", False),
        ("(", "call(x)", True),
        ("100%", "load 100% ok", True),
        ("100%", "load 1000 ok", False),
        ("a_c", "a_c", True),
        ("a_c", "abc", False),
        ("it's", "say it's \"x\"", True),
        ("\\d", "digit 1 and \\d", True),
        ("ÄÖ", "größe äö", True),
        ("two  spaces", "has two  spaces", True),
        ("two  spaces", "has two spaces", False),
        ("x" * 200, "y" + "x" * 200 + "y", True),
    ],
)
def test_the_search_is_a_literal_case_insensitive_substring(text: str, line: str, found: bool) -> None:
    event = parse("smtp", line)
    assert LogFilter.of(q=text).matches(event, NOW) is found


def test_surrounding_whitespace_is_not_part_of_the_search() -> None:
    event = parse("smtp", "connect from host")
    assert LogFilter.of(q="  connect ").q == "connect" and LogFilter.of(q="  connect ").matches(event, NOW)
    assert LogFilter.of(q="   ") == LogFilter()


def test_the_search_sees_only_the_masked_text() -> None:
    event = parse("smtp", prepare("auth failed password=hunter2 AUTH PLAIN dGVzdAB0ZXN0AHNlY3JldA=="))
    assert not LogFilter.of(q="hunter2").matches(event, NOW)
    assert not LogFilter.of(q="dGVzdAB0ZXN0AHNlY3JldA").matches(event, NOW)
    assert LogFilter.of(q="auth failed").matches(event, NOW)


def test_the_skipped_marker_passes_every_filter() -> None:
    marker = skipped_marker("imap", 1, NOW)
    assert marker.marker and LogFilter.of(q="nothing", kind="error", range_="15m").matches(marker, NOW)
    assert marker.at is not None and NOW - marker.at < timedelta(seconds=1)
