#!/usr/bin/env python3
#
# tests/web/test_mailbox_create.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The mailbox creation page: domain options, the two submit paths and refused input."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from app.auth.roles import Role
from tests.api.support import ApiWorld, build_world
from tests.web.test_views import CREDENTIAL, Browser


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": None}, users={"viewer": Role.READ_ONLY})


def _create(browser: Browser, after: str = "list", **fields: str):
    values = {"local_part": "carl", "domain": "example.org", "password": CREDENTIAL, "after": after, **fields}
    return browser.post("/ui/mailboxes/create", **values)


def test_page_offers_the_managed_domains_and_is_closed_to_viewers(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/mailboxes/new").text
    assert '<option value="example.org">' in page
    assert 'href="/ui/mailboxes"' in page
    refused = Browser(world, "viewer").client.get("/ui/mailboxes/new", follow_redirects=False)
    assert refused.status_code == HTTPStatus.SEE_OTHER
    assert refused.headers["location"] == "/ui/mailboxes"


def test_submit_returns_to_the_list_and_submit_and_new_to_an_empty_form(world: ApiWorld) -> None:
    browser = Browser(world)
    again = _create(browser, "new")
    assert again.status_code == HTTPStatus.OK
    assert 'id="mailbox-create"' in again.text
    assert 'value="carl"' not in again.text
    assert CREDENTIAL not in again.text
    assert "HX-Push-Url" not in again.headers
    listed = _create(browser, local_part="dora")
    assert listed.headers["HX-Push-Url"] == "/ui/mailboxes"
    assert "dora@example.org" in listed.text
    assert CREDENTIAL not in listed.text


@pytest.mark.parametrize("fields", [{"local_part": "carl@example.org"}, {"domain": ""}, {"password": "short"}])
def test_refused_input_stages_nothing(world: ApiWorld, fields: dict[str, str]) -> None:
    browser = Browser(world)
    answer = _create(browser, **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "ui-notification-error" in answer.text
    assert "Creation staged" not in browser.get("/ui/mailboxes").text
