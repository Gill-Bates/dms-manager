#!/usr/bin/env python3
#
# tests/web/test_change_password.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The required password change of the Web_GUI: confirmation field, field errors and the way on."""

from __future__ import annotations

import re
from http import HTTPStatus
from pathlib import Path

import pytest

from app.auth.passwords import _COMMON_PASSWORDS
from tests.api.support import LOGIN, ApiWorld, build_world
from tests.web.test_views import OTHER_CREDENTIAL, Browser

MISMATCH = "The passwords do not match."
PASSWORD_FIELDS = 2
TOO_SHORT = "short"


@pytest.fixture
def pending() -> tuple[ApiWorld, Browser]:
    world = build_world()
    world.services.database.execute("UPDATE app_users SET must_change_password = 1 WHERE name = 'root'")
    return world, Browser(world)


def _must_change(world: ApiWorld) -> int:
    row = world.services.database.query_one("SELECT must_change_password FROM app_users WHERE name = 'root'")
    return row["must_change_password"]


def _sign_in_status(browser: Browser, password: str) -> int:
    browser.client.cookies.clear()
    return browser.sign_in("root", password).status_code


def _assert_credential_unchanged(browser: Browser) -> None:
    assert _sign_in_status(browser, OTHER_CREDENTIAL) == HTTPStatus.UNAUTHORIZED
    assert _sign_in_status(browser, LOGIN) == HTTPStatus.SEE_OTHER


def test_page_asks_for_the_new_password_twice(pending: tuple[ApiWorld, Browser]) -> None:
    _, browser = pending
    page = browser.get("/ui/change-password")
    assert page.status_code == HTTPStatus.OK
    assert page.text.count('autocomplete="new-password"') == PASSWORD_FIELDS
    assert 'name="new_password"' in page.text
    assert 'name="confirm_password"' in page.text
    assert "current-password" not in page.text
    assert 'id="confirm_password-error"' in page.text
    assert "<script>" not in page.text


def test_a_mismatching_confirmation_is_refused_and_changes_nothing(pending: tuple[ApiWorld, Browser]) -> None:
    world, browser = pending
    answer = browser.post("/ui/change-password", new_password=OTHER_CREDENTIAL, confirm_password=OTHER_CREDENTIAL + "x")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert MISMATCH in answer.text
    assert 'aria-invalid="true"' in answer.text
    assert OTHER_CREDENTIAL not in answer.text
    assert _must_change(world) == 1
    _assert_credential_unchanged(browser)


def test_a_missing_confirmation_is_refused(pending: tuple[ApiWorld, Browser]) -> None:
    world, browser = pending
    answer = browser.post("/ui/change-password", new_password=OTHER_CREDENTIAL)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert MISMATCH in answer.text
    assert _must_change(world) == 1
    _assert_credential_unchanged(browser)


def test_a_policy_violation_is_shown_at_the_new_password_field(pending: tuple[ApiWorld, Browser]) -> None:
    world, browser = pending
    answer = browser.post("/ui/change-password", new_password=TOO_SHORT, confirm_password=TOO_SHORT)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert 'id="new_password-error"' in answer.text
    assert "The password has 8 to 256 characters" in answer.text
    assert _must_change(world) == 1
    _assert_credential_unchanged(browser)


def test_a_matching_confirmation_is_accepted_and_the_next_sign_in_reaches_the_dashboard(
    pending: tuple[ApiWorld, Browser],
) -> None:
    world, browser = pending
    answer = browser.post("/ui/change-password", new_password=OTHER_CREDENTIAL, confirm_password=OTHER_CREDENTIAL)
    assert answer.status_code == HTTPStatus.NO_CONTENT
    assert answer.headers["HX-Redirect"] == "/ui/login"
    assert _must_change(world) == 0
    assert _sign_in_status(browser, LOGIN) == HTTPStatus.UNAUTHORIZED
    again = browser.sign_in("root", OTHER_CREDENTIAL)
    assert again.status_code == HTTPStatus.SEE_OTHER
    assert again.headers["location"] == "/ui/dashboard"
    assert browser.client.get("/ui/change-password", follow_redirects=False).status_code == HTTPStatus.SEE_OTHER


def test_the_client_list_of_common_passwords_equals_the_server_list() -> None:
    source = (Path(__file__).parents[2] / "app/static/js/change-password.js").read_text(encoding="utf-8")
    block = re.search(r"const COMMON = new Set\(\[(.*?)\]\);", source, re.DOTALL)
    assert block is not None
    assert set(re.findall(r'"([^"]+)"', block.group(1))) == _COMMON_PASSWORDS
