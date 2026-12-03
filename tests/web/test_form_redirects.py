#!/usr/bin/env python3
#
# tests/web/test_form_redirects.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Change-set discard answers HTMX with HX-Redirect and a plain form post with 303."""

from __future__ import annotations

from http import HTTPStatus
from urllib.parse import urlencode

import pytest

from app.auth.roles import Role
from tests.api.support import CSRF_COOKIE, CSRF_HEADER, FORM, ORIGIN, ApiWorld, build_world
from tests.web.test_changes import Browser


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": 1048576}, users={"operator": Role.OPERATOR})


def _plain_post(browser: Browser, path: str, **fields: str):
    return browser.client.post(
        path,
        content=urlencode(fields, doseq=True),
        headers={"Origin": ORIGIN, "content-type": FORM, CSRF_HEADER: browser.client.cookies.get(CSRF_COOKIE, "")},
        follow_redirects=False,
    )


def test_discard_redirects_by_request_type(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    htmx = browser.post("/ui/changes/1/discard")
    assert htmx.status_code == HTTPStatus.OK
    assert htmx.headers["HX-Redirect"] == "/ui/changes"
    browser.stage_quota()
    plain = _plain_post(browser, "/ui/changes/2/discard")
    assert plain.status_code == HTTPStatus.SEE_OTHER
    assert plain.headers["location"] == "/ui/changes"
    assert "HX-Redirect" not in plain.headers
