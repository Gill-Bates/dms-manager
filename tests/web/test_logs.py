#!/usr/bin/env python3
#
# tests/web/test_logs.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Logs view: structured newest-first events, server-side filters, masking, RBAC and the tail fragment."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from html import escape
from http import HTTPStatus

import pytest

from app.adapters.contract import Role
from app.adapters.v17.adapter import LOG_ACCESS_REASON
from app.services.dms_views import CapabilityStatus, DmsUnavailableError, NotSupportedError, ResourceUnreadableError
from app.services.log_events import skipped_marker
from app.services.log_tail import TailState
from app.web.support import TEMPLATES
from tests.api.support import ApiWorld, SignedInBrowser, build_world
from tests.web.test_views import NOT_CONNECTED_CASES, _without_connection

STAMP = "2026-12-02T18:{minute:02d}:00.000000+00:00 9ca7caa6420a dovecot: imap-login:"
HTMX = {"HX-Request": "true", "HX-Target": "view-body"}
PAYLOAD = "c2VjcmV0LXBheWxvYWQ="
LOGIN_PAYLOAD = "bG9naW4tcGF5bG9hZC0yMw=="


class Browser(SignedInBrowser):
    """The signed-in browser of the log tests."""


@pytest.fixture
def world() -> ApiWorld:
    return build_world(users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR})


def imap_lines() -> list[str]:
    first = f"{STAMP.format(minute=1)} Login: user=<postmaster@example.org>, method=PLAIN, rip=192.0.2.1"
    failed = (
        f"{STAMP.format(minute=2)} Disconnected: Connection closed (auth failed, 1 attempts in 2 secs): "
        "user=<a@example.org>, rip=192.0.2.2"
    )
    probe = f"{STAMP.format(minute=3)} Login aborted: Logged out (no auth attempts in 0 secs): user=<>, rip=192.0.2.3"
    return [first, failed, probe]


def cursor_of(html: str) -> str:
    found = re.search(r'data-cursor="([0-9a-f]{8}-\d+)"', html)
    assert found is not None
    return found.group(1)


def tail(browser: Browser, cursor: str, **query: str) -> str:
    parameters = "&".join(f"{name}={value}" for name, value in {"category": "imap", "after": cursor, **query}.items())
    answer = browser.get(f"/ui/logs/tail?{parameters}")
    assert answer.status_code == HTTPStatus.OK
    return answer.text


def test_events_are_structured_and_newest_first(world: ApiWorld) -> None:
    world.adapter.state.logs["imap"] = imap_lines()
    text = Browser(world).get("/ui/logs?category=imap").text
    assert text.index("Login aborted") < text.index("Authentication failed") < text.index("Login successful")
    assert "imap-login · No authentication attempted" in text
    assert "postmaster@example.org · PLAIN" in text
    assert ">No.<" not in text
    assert 'datetime="2026-12-02T18:03:00.000Z"' in text
    assert '<dd><span data-ip-enrichment="metadata">192.0.2.1</span></dd>' in text
    assert f'<pre class="log-lines">{escape(imap_lines()[2])}</pre>' in text
    assert escape(imap_lines()[2]) in text


def rows_of(html: str) -> list[str]:
    return re.findall(r'<li class="log-row[^"]*" data-log-key=.*?</li>', html, re.DOTALL)


def summary_of(row: str) -> str:
    found = re.search(r"<summary.*?</summary>", row, re.DOTALL)
    assert found is not None
    return found.group(0)


def test_a_collapsed_row_is_one_summary_of_structured_fields_with_the_client_once(world: ApiWorld) -> None:
    world.adapter.state.logs["imap"] = imap_lines()
    html = Browser(world).get("/ui/logs?category=imap").text
    assert "ui-card-header" not in html.split("data-logs-toolbar")[0].split("log-card")[-1]
    success = next(row for row in rows_of(html) if "Login successful" in summary_of(row))
    summary = summary_of(success)
    assert '<span class="log-title">Login successful</span>' in summary
    assert '<span class="log-component">imap-login</span>' in summary
    assert '<span class="log-client">192.0.2.1</span>' in summary
    assert "ui-status" in summary and ">18:01:00 UTC</time>" in summary
    assert summary.count("192.0.2.1") == 1
    assert "data-ip-enrichment" not in summary
    assert "log-detail" not in summary and "PLAIN" not in summary
    opened = success.split("</summary>", 1)[1]
    assert "<dt>Detail</dt><dd>postmaster@example.org · PLAIN</dd>" in opened
    assert "<dt>Address</dt><dd>postmaster@example.org</dd>" in opened
    assert opened.count("data-ip-enrichment") == 1
    assert '<pre class="log-lines">' in opened and escape(imap_lines()[0]) in opened


def test_an_event_without_a_client_ip_keeps_the_raw_line_enrichment(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["relay via 192.0.2.77 failed"]
    row = rows_of(Browser(world).get("/ui/logs?category=smtp").text)[0]
    assert '<span class="log-client"></span>' in summary_of(row)
    assert "data-ip-enrichment" not in summary_of(row)
    assert '<pre class="log-lines" data-ip-enrichment>relay via 192.0.2.77 failed</pre>' in row
    assert 'data-ip-enrichment="metadata"' not in row


def test_the_address_is_never_shown_or_enriched_as_the_client(world: ApiWorld) -> None:
    line = f"{STAMP.format(minute=4)} Login aborted: Logged out (no auth attempts in 0 secs): "
    line += "user=<a@example.org>, rip=dead"
    world.adapter.state.logs["imap"] = [line]
    row = rows_of(Browser(world).get("/ui/logs?category=imap").text)[0]
    summary = summary_of(row)
    assert "a@example.org" not in summary and '<span class="log-client"></span>' in summary
    assert "<dt>Client</dt><dd>dead</dd>" in row and 'data-ip-enrichment="metadata"' not in row
    assert '<pre class="log-lines" data-ip-enrichment>' in row


def test_marker_rows_keep_their_text_and_have_no_open_part() -> None:

    html = TEMPLATES.get_template("web/logs_rows.html").module.log_row(skipped_marker("smtp", 1, datetime.now(UTC)))
    assert "Some events were skipped" in html and "Open the history to see them" in html
    assert 'class="log-text"' in html and "log-component" not in html and "<dl" not in html


def test_filters_cover_more_than_the_visible_page(world: ApiWorld) -> None:
    success = f"{STAMP.format(minute=1)} Login: user=<old@example.org>, method=PLAIN, rip=192.0.2.1"
    world.adapter.state.logs["imap"] = [success, *[f"connect from {number}" for number in range(150)]]
    browser = Browser(world)
    assert "old@example.org" not in browser.get("/ui/logs?category=imap").text
    found = browser.get("/ui/logs?category=imap&event=success").text
    assert "old@example.org" in found and "1 lines" in found
    assert "connect from 3" in browser.get("/ui/logs?category=imap&q=connect+from+3&event=info").text
    assert "0 lines" in browser.get("/ui/logs?category=imap&event=error").text
    assert "0 lines" in browser.get("/ui/logs?category=imap&event=success&range=15m").text


def test_secrets_are_masked_and_markup_is_escaped_in_page_and_fragment(world: ApiWorld) -> None:
    browser = Browser(world)
    cursor = cursor_of(browser.get("/ui/logs?category=imap").text)
    world.services.log_tail.observe()
    world.adapter.state.logs["imap"] = [
        f"password=hunter2 AUTH PLAIN {PAYLOAD} <script>alert(1)</script> <img src=x onerror=alert(1)>",
        f"AUTH LOGIN {LOGIN_PAYLOAD}",
        "Authorization: Bearer tok3n.value.sig",
    ]
    page = browser.get("/ui/logs?category=imap").text
    world.services.log_tail.observe()
    batch = tail(browser, cursor)
    for text in (page, batch):
        assert "hunter2" not in text and PAYLOAD not in text
        assert LOGIN_PAYLOAD not in text and "tok3n.value.sig" not in text
        assert "<script>alert(1)" not in text and "<img src=x" not in text
    assert "&lt;script&gt;" in batch


def test_the_page_has_no_polling_trigger(world: ApiWorld) -> None:
    world.adapter.state.logs["imap"] = imap_lines()
    text = Browser(world).get("/ui/logs?category=imap", **HTMX).text
    assert "every " not in text and "dms-live-sync" not in text


def test_page_beyond_the_last_page_redirects_and_page_two_starts_with_the_newest_of_the_rest(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = [f"connect from {number}" for number in range(150)]
    browser = Browser(world)
    beyond = browser.client.get("/ui/logs?category=smtp&q=connect&page=999", follow_redirects=False)
    assert beyond.status_code == HTTPStatus.SEE_OTHER
    assert beyond.headers["location"] == "/ui/logs?category=smtp&q=connect&page=2"
    last = browser.get("/ui/logs?category=smtp&q=connect&page=2").text
    assert "page 2 of 2" in last and "connect from 49" in last and "connect from 50" not in last
    empty = browser.client.get("/ui/logs?category=imap&page=5", follow_redirects=False)
    assert empty.headers["location"] == "/ui/logs?category=imap&q=&page=1"


def test_the_filters_apply_without_a_search_button(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["connect from a", "reject from b"]
    text = Browser(world).get("/ui/logs?category=smtp").text
    form = re.search(r"<form[^>]*data-logs-toolbar[^>]*>(.*?)</form>", text, re.DOTALL)
    assert form is not None
    markup = re.sub(r"<noscript>.*?</noscript>", "", form.group(0), flags=re.DOTALL)
    assert 'type="submit"' not in markup and ">Search</button>" not in markup
    assert "<noscript>" in form.group(0)
    opening = re.search(r"<form[^>]*>", form.group(0))
    assert opening is not None
    for part in ("submit", "change from:#log-event", "change from:#log-range", "input changed delay:300ms from:#log-q"):
        assert part in opening.group(0)
    assert 'hx-target="#log-results"' in opening.group(0) and 'hx-sync="#view-body:replace"' in opening.group(0)
    assert 'hx-replace-url="true"' in opening.group(0)


def test_a_results_request_returns_the_filtered_region_only(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["connect from a", "reject from b", "Connect from C"]
    headers = {"HX-Request": "true", "HX-Target": "log-results"}
    fragment = Browser(world).get("/ui/logs?category=smtp&q=%20CONNECT%20&event=all&range=all", **headers).text
    assert fragment.lstrip().startswith('<div id="log-results"')
    assert "<form" not in fragment and 'id="view-body"' not in fragment
    assert "connect from a" in fragment and "Connect from C" in fragment and "reject from b" not in fragment
    assert "2 lines" in fragment and "search CONNECT, 2 lines" in fragment


def test_the_search_text_is_literal_and_ignores_masked_secrets(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["a.b 100% done", "axb 1000 done", "password=hunter2 ok"]
    browser = Browser(world)
    assert "1 lines" in browser.get("/ui/logs?category=smtp&q=a.b").text
    assert "1 lines" in browser.get("/ui/logs?category=smtp&q=100%25").text
    assert "0 lines" in browser.get("/ui/logs?category=smtp&q=hunter2").text


def test_unknown_filters_fall_back_and_paging_links_encode_the_search(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = [f"a&b=c % d ü {number}" for number in range(150)]
    browser = Browser(world)
    for headers in ({}, {"HX-Request": "true", "HX-Target": "log-results"}):
        answer = browser.client.get("/ui/logs?category=nope&event=x&range=y", headers=headers)
        assert answer.status_code == HTTPStatus.OK and "Logs, SMTP" in answer.text
    page = browser.get("/ui/logs?category=smtp&q=a%26b%3Dc+%25+d+%C3%BC").text
    assert 'href="/ui/logs?category=smtp&amp;q=a%26b%3Dc+%25+d+%C3%BC&amp;event=all&amp;range=all&amp;page=2"' in page


def test_fragment_request_returns_the_body_only(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["connect from a", "password=hunter2 login"]
    fragment = Browser(world).get("/ui/logs?category=smtp&q=connect", **HTMX).text
    assert "<html" not in fragment and 'id="view-body"' in fragment and "hunter2" not in fragment


def test_tail_delivers_new_events_once_in_newest_first_order(world: ApiWorld) -> None:
    browser = Browser(world)
    world.services.log_tail.observe()
    cursor = cursor_of(browser.get("/ui/logs?category=imap").text)
    world.adapter.state.logs["imap"] = imap_lines()
    assert world.services.log_tail.observe() == ("logs.changed",)
    answer = browser.get(f"/ui/logs/tail?category=imap&after={cursor}")
    assert "hx-trigger" not in answer.text.lower() and "HX-Trigger" not in answer.headers
    assert (
        answer.text.index("Login aborted")
        < answer.text.index("Authentication failed")
        < answer.text.index("Login successful")
    )
    following = cursor_of(answer.text)
    assert 'data-count="3"' in answer.text and following != cursor
    assert 'data-count="0"' in tail(browser, following)
    assert world.services.log_tail.observe() == ()


def test_tail_applies_the_same_filters_and_peek_counts_only(world: ApiWorld) -> None:
    browser = Browser(world)
    world.services.log_tail.observe()
    cursor = cursor_of(browser.get("/ui/logs?category=imap").text)
    world.adapter.state.logs["imap"] = imap_lines()
    world.services.log_tail.observe()
    only_warnings = tail(browser, cursor, event="warning")
    assert "Authentication failed" in only_warnings and "Login successful" not in only_warnings
    peeked = tail(browser, cursor, peek="true")
    assert 'data-count="3"' in peeked and "log-row" not in peeked
    assert "Login aborted" in tail(browser, cursor, q="no+auth")


def test_tail_rejects_malformed_and_resets_foreign_cursors(world: ApiWorld) -> None:
    browser = Browser(world)
    assert browser.get("/ui/logs/tail?category=imap&after=nonsense").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert browser.get("/ui/logs/tail?category=other&after=aaaaaaaa-1").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    reset = tail(browser, "ffffffff-5")
    assert 'data-reset="true"' in reset and "log-row" not in reset


def test_read_only_users_and_anonymous_visitors_get_nothing(world: ApiWorld) -> None:
    viewer = Browser(world, "viewer")
    for path in ("/ui/logs?category=imap", "/ui/logs/tail?category=imap&after=aaaaaaaa-0"):
        assert viewer.get(path).status_code == HTTPStatus.FORBIDDEN
    anonymous = Browser(world).client
    anonymous.cookies.clear()
    answer = anonymous.get("/ui/logs/tail?category=imap&after=aaaaaaaa-0", follow_redirects=False)
    assert answer.status_code == HTTPStatus.SEE_OTHER and "/ui/login" in answer.headers["location"]


def test_an_unreadable_source_is_shown_as_unreadable_not_as_an_empty_list(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise DmsUnavailableError("interface_unreachable", "mail.log is not readable")

    monkeypatch.setattr(world.services.views, "log_lines", refuse)
    text = Browser(world).get("/ui/logs?category=imap").text
    assert "mail.log is not readable" in text and "No log events match" not in text
    assert "<span>Unknown</span>" in text and "Mail server not connected" not in text


def test_a_stale_failed_tail_state_does_not_hide_a_successful_history_read(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.adapter.state.logs["imap"] = imap_lines()
    monkeypatch.setattr(world.services.log_tail, "state", lambda *_args: TailState.UNREADABLE)
    text = Browser(world).get("/ui/logs?category=imap").text
    assert "Login aborted" in text and "cannot read it" not in text
    assert 'data-tail-state="readable"' in text


def test_log_access_that_is_not_feasible_shows_not_supported_with_its_reason(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    status = CapabilityStatus(
        capability="log_access", evidence="not_feasible", availability="unavailable", simulated=False
    )

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise NotSupportedError(status, LOG_ACCESS_REASON)

    monkeypatch.setattr(world.services.views, "log_lines", refuse)
    text = Browser(world).get("/ui/logs?category=imap").text
    assert f"not supported: {escape(LOG_ACCESS_REASON)}" in text
    assert "The log source is not available" not in text
    assert "No log events match" not in text and "data-logs-list" not in text


def test_an_unreadable_mail_log_shows_unknown_with_the_adapter_reason_not_a_generic_text(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    status = CapabilityStatus(
        capability="log_access", evidence="unverified", availability="unavailable", simulated=False
    )

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise ResourceUnreadableError(status, LOG_ACCESS_REASON)

    monkeypatch.setattr(world.services.views, "log_lines", refuse)
    text = Browser(world).get("/ui/logs?category=smtp").text
    assert escape(LOG_ACCESS_REASON) in text
    assert "The log source is not available" not in text
    assert "data-logs-list" not in text


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_logs_show_the_shared_notice_and_read_nothing_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)

    reads: list[str] = []
    monkeypatch.setattr(world.services.views, "log_lines", lambda *_args: reads.append("read") or ([], False))
    text = Browser(world).get("/ui/logs?category=imap").text
    notice = text[text.index('id="log-results"') :].split("</main>")[0]
    assert f'aria-label="{title}"' in notice and f"<span>{badge}</span>" in notice
    assert reason in notice and 'href="/ui/system?tab=services"' in notice
    assert reads == []
    for word in ("Not supported", "not supported", "Unreadable", "No log events", "data-logs-view"):
        assert word not in notice


def test_logs_notice_replaces_the_results_fragment_and_recovers(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.adapter.state.logs["imap"] = imap_lines()
    browser = Browser(world)
    with monkeypatch.context() as patch:
        _without_connection(world, patch, "not_connected")
        assert "Mail server not connected" in browser.get("/ui/logs?category=imap", **HTMX).text
    recovered = browser.get("/ui/logs?category=imap", **HTMX).text
    assert "Login aborted" in recovered and "Mail server not connected" not in recovered
