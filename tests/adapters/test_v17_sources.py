#!/usr/bin/env python3
#
# tests/adapters/test_v17_sources.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Rspamd controller client and the log reader of DmsAdapterV17."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.adapters.base import TechnicalError
from app.adapters.v17.sources import (
    PASSWORD_FILE_ENV,
    RSPAMD_PORT_ENV,
    MailLogs,
    RspamdController,
    junk_count,
    rspamd_from_environment,
)
from app.startup import StartupError

STATS = {"scanned": 17, "actions": {"reject": 2, "add header": 1, "rewrite subject": 0, "no action": 14, "greylist": 0}}
SMTP_LINES = 2
SECRET = "controller-secret"  # noqa: S105 - a test value


class _Controller(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/stat" and self.headers.get("Password") == SECRET:
            body = json.dumps(STATS).encode()
            self.send_response(200)
        else:
            body = b"{}"
            self.send_response(401)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture
def controller(tmp_path: Path):
    server = HTTPServer(("127.0.0.1", 0), _Controller)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    password = tmp_path / "password"
    password.write_text(f"{SECRET}\n")
    yield RspamdController("127.0.0.1", password, server.server_port), password
    server.shutdown()
    thread.join()


def test_statistics_come_from_the_authenticated_controller_and_count_rejections_and_junk(controller) -> None:
    client, _ = controller
    stats = client.statistics()
    assert stats.scanned == STATS["scanned"]
    assert junk_count(stats) == sum(STATS["actions"][name] for name in ("reject", "add header", "rewrite subject"))


@pytest.mark.parametrize("count", [2.7, -1, "2", True, None], ids=["float", "negative", "string", "bool", "null"])
def test_an_action_counter_that_is_no_non_negative_integer_is_an_unexpected_response(
    controller, monkeypatch: pytest.MonkeyPatch, count: object
) -> None:
    client, _ = controller
    monkeypatch.setitem(STATS, "actions", {**STATS["actions"], "reject": count})
    with pytest.raises(TechnicalError) as rejected:
        client.statistics()
    assert rejected.value.code == "unexpected_response"


def test_a_wrong_password_and_a_missing_file_are_reported_without_the_secret(controller) -> None:
    client, password = controller
    password.write_text("wrong")
    with pytest.raises(TechnicalError) as rejected:
        client.statistics()
    assert "wrong" not in rejected.value.message
    password.unlink()
    with pytest.raises(TechnicalError, match="unreadable"):
        client.statistics()


def test_logs_are_split_by_category_and_counted(tmp_path: Path) -> None:
    (tmp_path / "mail.log").write_text(
        "postfix/smtpd[1]: AB12: client=x[1.2.3.4]\n"
        "postfix/smtpd[2]: CD34: client=y[5.6.7.8], sasl_method=PLAIN, sasl_username=a@example.test\n"
        "dovecot: imap-login: Login: user=<a@example.test>\n"
        "dovecot: imap-login: auth failed for a@example.test\n"
    )
    (tmp_path / "rspamd.log").write_text("rspamd line\n")
    logs = MailLogs(tmp_path)
    assert len(logs.read("smtp", 10)) == SMTP_LINES
    assert len(logs.read("imap", 10)) == SMTP_LINES
    assert logs.read("security", 10) == ["dovecot: imap-login: auth failed for a@example.test"]
    assert logs.read("spam", 10) == ["rspamd line"]
    assert logs.read("smtp", 1)[0].startswith("postfix/smtpd[2]")
    assert logs.counters()["inbound"] == 0  # the first call only sets the baseline
    with (tmp_path / "mail.log").open("a") as handle:
        handle.write("postfix/smtpd[1]: AB12: client=x[1.2.3.4]\n")
    assert (logs.counters()["inbound"], logs.counters()["outbound"]) == (1, 0)


def test_an_unreadable_log_is_unreachable_not_empty(tmp_path: Path) -> None:
    with pytest.raises(TechnicalError):
        MailLogs(tmp_path).read("smtp", 10)


def test_the_log_tail_follows_only_the_category_and_reports_a_missing_file(tmp_path: Path) -> None:
    log = tmp_path / "mail.log"
    log.write_text("x dovecot: imap-login: old\n")
    logs = MailLogs(tmp_path)
    baseline = logs.tail("imap", None, 10)
    assert baseline.lines == [] and baseline.position is not None
    with log.open("a") as handle:
        handle.write("x postfix/smtpd[1]: connect\nx dovecot: imap-login: new\n")
    assert logs.tail("imap", baseline.position, 10).lines == ["x dovecot: imap-login: new"]
    log.unlink()
    assert logs.tail("imap", baseline.position, 10).source.value == "missing"


@pytest.mark.parametrize(("value", "expected"), [(None, 11334), ("", 11334), ("  ", 11334), ("1", 1), ("65535", 65535)])
def test_the_rspamd_port_defaults_when_unset_and_accepts_the_range(
    tmp_path: Path, value: str | None, expected: int
) -> None:
    environ = {PASSWORD_FILE_ENV: str(tmp_path / "password")}
    if value is not None:
        environ[RSPAMD_PORT_ENV] = value

    client = rspamd_from_environment(environ, "rspamd.test")

    assert client is not None
    assert client.port == expected


@pytest.mark.parametrize("value", ["0", "65536", "abc", "-1", "11334x"])
def test_an_invalid_rspamd_port_stops_the_start(tmp_path: Path, value: str) -> None:
    environ = {PASSWORD_FILE_ENV: str(tmp_path / "password"), RSPAMD_PORT_ENV: value}

    with pytest.raises(StartupError, match=RSPAMD_PORT_ENV):
        rspamd_from_environment(environ, "rspamd.test")
