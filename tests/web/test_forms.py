#!/usr/bin/env python3
#
# tests/web/test_forms.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Strict confirmation checkboxes: only an explicit positive value is consent."""

from __future__ import annotations

from http import HTTPStatus
from types import SimpleNamespace

import pytest

from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsReport
from app.web.forms import confirmation
from app.web.views.onboarding import _flag
from tests.api.support import build_world
from tests.web.test_views import Browser

POSITIVE = ["1", "true", "on", "TRUE", " On "]
NEGATIVE = ["", "0", "false", "off", "False"]


@pytest.mark.parametrize("text", POSITIVE)
def test_positive_values_confirm(text: str) -> None:
    assert confirmation({"confirmed": [text]}, "confirmed") is True


@pytest.mark.parametrize("text", NEGATIVE)
def test_negative_values_and_a_missing_field_do_not_confirm(text: str) -> None:
    assert confirmation({"confirmed": [text]}, "confirmed") is False
    assert confirmation({}, "confirmed") is False


@pytest.mark.parametrize("text", ["yes", "2", "null", "truee"])
def test_unexpected_values_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="not a valid confirmation"):
        confirmation({"confirmed": [text]}, "confirmed")


def test_dns_and_tls_checks_run_from_their_submit_buttons_without_confirmation_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world(mailboxes={"anna@example.org": None})
    calls: list[tuple[str, str]] = []

    class Diagnostics:
        def check_dns(self, actor, domain, expectations):
            del actor, expectations
            calls.append(("dns", domain))
            return DnsReport(
                domain,
                tuple(DnsCheckItem(record, domain, CheckStatus.MISSING, None, None) for record in ("SPF", "DMARC")),
            )

        def check_tls(self, actor, domain, endpoints):
            del actor, endpoints
            calls.append(("tls", domain))
            return SimpleNamespace(domain=domain, items=())

    monkeypatch.setattr(world.services, "diagnostics", Diagnostics())
    browser = Browser(world)
    page = browser.get("/ui/domains").text
    assert "I confirm these DNS queries" not in page
    assert "I confirm connecting to this endpoint" not in page

    dns = browser.post("/ui/domains/dns-check", domain="example.org")
    tls = browser.post(
        "/ui/domains/tls-check",
        domain="example.org",
        service="smtp",
        host="mail.example.org",
        port="465",
        mode="implicit",
    )

    assert dns.status_code == HTTPStatus.OK
    assert "v=spf1 mx -all (recommended)" in dns.text
    assert "v=DMARC1; p=quarantine; rua=mailto:postmaster@example.org (recommended)" in dns.text
    assert tls.status_code == HTTPStatus.OK
    assert calls == [("dns", "example.org"), ("tls", "example.org")]


@pytest.mark.parametrize(
    ("value", "expected"), [("1", True), ("on", True), ("true", True), ("0", False), ("bogus", False)]
)
def test_onboarding_flag_follows_the_shared_parser_and_refuses_unexpected_values(value: str, expected: bool) -> None:
    assert _flag({"saved": [value]}, "saved") is expected
    assert _flag({}, "saved") is False
