#!/usr/bin/env python3
#
# tests/web/test_forms.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Strict confirmation checkboxes: only an explicit positive value is consent."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from app.web.forms import confirmation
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


@pytest.mark.parametrize("text", ["false", "0", "off", "", "maybe"])
def test_a_dns_check_is_not_run_without_an_explicit_confirmation(text: str) -> None:
    browser = Browser(build_world(mailboxes={"anna@example.org": None}))
    answer = browser.post("/ui/domains/dns-check", domain="example.org", confirmed=text)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "ui-notification-error" in answer.text
