#!/usr/bin/env python3
#
# tests/web/test_mailbox_create.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The mailbox creation page: domain options, the two submit paths and refused input."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus

import pytest

from app.auth.roles import Role
from app.services.staging import StagingError
from app.web.views import mailboxes
from tests.api.support import ApiWorld, build_world
from tests.web.test_views import CREDENTIAL, Browser


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": None}, users={"viewer": Role.READ_ONLY})


def _create(browser: Browser, after: str = "list", **fields: str):
    values = {"local_part": "carl", "domain": "example.org", "password": CREDENTIAL, "after": after, **fields}
    return browser.post("/ui/mailboxes/create", **values)


def _staged_items(world: ApiWorld) -> list[dict[str, object]]:
    return world.rows("SELECT * FROM change_items")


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
    before = _staged_items(world)
    answer = _create(browser, **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "ui-notification-error" in answer.text
    assert _staged_items(world) == before


def _snapshot(world: ApiWorld) -> list[dict[str, object]]:
    return world.rows("SELECT id, logical_key, new_value FROM change_items ORDER BY id")


def _fail_after(monkeypatch: pytest.MonkeyPatch, name: str, real: Callable[..., object], marker: str = "") -> None:
    """Run the real staging step and then fail it, so the test sees what an earlier success left behind."""

    def failing(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)
        if marker in str(args):
            message = f"{name} failed"
            raise StagingError("injected", message)

    monkeypatch.setattr(mailboxes, name, failing)


@pytest.mark.parametrize("already_staged", [False, True])
@pytest.mark.parametrize("failure", ["password_policy", "password_storage", "quota"])
def test_a_failed_creation_leaves_the_change_set_as_it_was(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, failure: str, already_staged: bool
) -> None:
    browser = Browser(world)
    if already_staged:
        assert _create(browser, local_part="carl", quota_mib="5").status_code == HTTPStatus.OK
    before = _snapshot(world)
    fields = {"local_part": "carl", "quota_mib": "7"}
    if failure == "password_policy":
        fields |= {"password": "short"}
    elif failure == "password_storage":
        _fail_after(monkeypatch, "stage_secret", mailboxes.stage_secret)
    else:
        _fail_after(monkeypatch, "stage_value", mailboxes.stage_value, "quota")
    answer = _create(browser, **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _snapshot(world) == before
