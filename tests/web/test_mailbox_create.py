#!/usr/bin/env python3
#
# tests/web/test_mailbox_create.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The mailbox creation page: domain options, the two submit paths and refused input."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from http import HTTPStatus

import pytest

from app.auth.roles import Role
from app.services.mail_objects import InventoryUnavailableError, PasswordPolicy
from app.services.staging import StagingError
from app.web.text import ERROR_TEXT
from app.web.views import mailboxes
from tests.api.support import ApiWorld, build_world
from tests.web.test_views import CREDENTIAL, NOT_CONNECTED_CASES, Browser, _without_connection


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


def test_missing_domain_offers_the_prerequisite_before_mailbox_creation() -> None:
    browser = Browser(build_world(mailboxes={}))
    listed = browser.get("/ui/mailboxes").text
    assert 'href="/ui/domains"' in listed
    assert "Create a domain first" in listed
    assert 'data-ui-tab-owner="mailbox-list-tab"' in listed
    create = browser.get("/ui/mailboxes/new").text
    assert "Create a new mailbox" in create
    assert 'id="mailbox-create"' not in create
    assert "Create a domain first" in create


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


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"local_part": "carl@example.org"}, "local_part"),
        ({"domain": ""}, "domain"),
        ({"password": "short"}, "password"),
    ],
)
def test_refused_input_stages_nothing(world: ApiWorld, fields: dict[str, str], field: str) -> None:
    browser = Browser(world)
    before = _staged_items(world)
    answer = _create(browser, **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "ui-notification-error" in answer.text
    assert f'data-field="{field}"' in answer.text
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


def test_a_refused_creation_is_a_plain_language_toast_and_not_inline(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def inventory_down() -> object:
        message = "list-mailboxes: failed"
        raise InventoryUnavailableError(message)

    monkeypatch.setattr(world.services.staging, "_inventory", inventory_down)
    answer = _create(Browser(world))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert answer.headers["X-UI-Fragment"] == "1"
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert ERROR_TEXT["inventory_unavailable"] in toast["text"]
    assert "inventory_unavailable" not in toast["text"]
    assert "ui-notification-error" not in answer.text
    assert _staged_items(world) == []


def test_password_hints_and_browser_limits_follow_the_server_policy(world: ApiWorld) -> None:
    browser = Browser(world)
    created = browser.get("/ui/mailboxes/new").text
    assert f'data-min-length="{PasswordPolicy.min_length}"' in created
    assert "3 of: uppercase" not in created
    assert f'minlength="{PasswordPolicy.min_length}"' in created
    listed = browser.get("/ui/mailboxes").text
    assert f'minlength="{PasswordPolicy.min_length}"' in listed
    assert re.search(r'name="quota_mib"[^>]*\bmin="0"', listed)
    assert re.search(r'name="quota_mib"[^>]*\bmin="0"', created)


def test_a_view_context_cannot_replace_the_server_chosen_body_template(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = mailboxes.page

    def hostile(ctx, *args, **kwargs):
        return original(ctx, *args, body_template="web/missing.html", **kwargs)

    monkeypatch.setattr(mailboxes, "page", hostile)
    response = Browser(world).get("/ui/mailboxes")
    assert response.status_code == HTTPStatus.OK
    assert "Mailboxes" in response.text


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_create_page_shows_the_shared_notice_and_no_form_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = Browser(world).get("/ui/mailboxes/new").text
    notice = page[page.index('id="mailbox-connection-notice"') :].split("</div>")[0]
    assert f'aria-label="{title}"' in notice
    assert f"<span>{badge}</span>" in notice
    assert reason in notice
    assert 'id="mailbox-create"' not in page
    for word in ("Domain list", "No managed domain", "Not supported", "Not ready to save"):
        assert word not in page
    assert 'href="/ui/mailboxes"' in page


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_creating_a_mailbox_is_refused_before_any_input_check_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, _title, _badge = _without_connection(world, monkeypatch, case)
    answer = _create(Browser(world), local_part="carl@invalid")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert toast["text"] == f"{reason} Nothing was staged."
    assert _staged_items(world) == []
