#!/usr/bin/env python3
#
# tests/web/test_mail_server_settings.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Mail server settings page: separate states, staging through the shared use cases, reset and the operator step."""

from __future__ import annotations

import json
import re
from http import HTTPStatus

import pytest

from app.adapters.v17.start_operations import START_VARIABLE_BY_KEY
from app.auth.roles import Role
from app.services.staging import ChangeItemKind
from app.services.start_adoption import is_start_setting
from app.settings.registry import KEY_MAILBOX_SIZE_LIMIT, KEY_MESSAGE_SIZE_LIMIT
from tests.api.support import LOGIN, Api, ApiWorld, SignedInBrowser, build_world

PAGE = "/ui/system/mail-server"
SIZE = KEY_MESSAGE_SIZE_LIMIT
MAILBOX = KEY_MAILBOX_SIZE_LIMIT
LONG_MAX = 2**63 - 1
RECREATE_COMMAND = "docker compose up -d --force-recreate mailserver"


class Browser(SignedInBrowser):
    """The signed-in browser of the view tests."""

    def stage(self, key: str, value: str) -> object:
        return self.post(f"{PAGE}/stage", key=key, value=value)


@pytest.fixture
def world() -> ApiWorld:
    return build_world(users={"viewer": Role.READ_ONLY})


def toast(answer: object) -> dict[str, str]:
    return json.loads(answer.headers["HX-Trigger"])["dms-toast"]  # type: ignore[attr-defined]


def items(world: ApiWorld) -> list[tuple[str, object, ChangeItemKind]]:
    actor = world.services.auth.login("root", LOGIN).principal.actor
    return [
        (item.logical_key, item.new_value, item.kind)
        for change_set in world.services.staging.list_change_sets(actor)
        for item in change_set.items
    ]


def section(page: str, key: str) -> str:
    start = page.index(f'data-setting-key="{key}"')
    return page[start:].split("</section>", 1)[0]


def state(page: str, key: str, name: str) -> str:
    match = re.search(rf'data-state-of="{name}"[^>]*>(.*?)</dd>', section(page, key), re.DOTALL)
    assert match, name
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", match.group(1))).strip()


def apply_value(world: ApiWorld, key: str, value: object) -> None:
    api: Api = world.signed_in("root")
    digest = api.get("/drift/baseline").json()["digest"]
    assert api.post("/drift/initialize", {"digest": digest}).status_code == HTTPStatus.OK
    change_set = api.post("/change-sets").json()["id"]
    assert api.post(f"/change-sets/{change_set}/changes", json={"key": key, "value": value}).status_code == (
        HTTPStatus.CREATED
    )
    package = api.post(f"/change-sets/{change_set}/review").json()
    plan = package["plan"]
    confirmation = {
        "content_digest": plan["content_digest"],
        "base_revision": plan["base_revision"],
        "plan_id": plan["plan_id"],
        "risk_acknowledged": True,
    }
    assert api.post(f"/change-sets/{change_set}/apply", json=confirmation).json()["status"] == "succeeded"


def test_the_page_lists_exactly_the_start_settings_of_the_registry_with_separate_states(world: ApiWorld) -> None:
    page = Browser(world).get(PAGE).text
    expected = {d.key for d in world.services.staging.registry.definitions if is_start_setting(d)}
    assert {SIZE, MAILBOX} <= expected
    assert set(re.findall(r'data-setting-key="([^"]+)"', page)) == expected
    assert re.search(r'<a[^>]*href="/ui/system/mail-server"[^>]*aria-current', page) or 'href="/ui/system/mail-server"' in page
    assert 'href="/ui/system/services"' in page
    assert state(page, SIZE, "default") == "10240000"
    assert state(page, SIZE, "saved") == "Not set"
    assert state(page, SIZE, "running") == "Unknown"
    assert "Never set" in state(page, SIZE, "source")
    assert state(page, SIZE, "adoption") == "No write recorded"
    assert "Effective" not in page
    assert 'data-recreate-command' not in page


def test_the_rendered_page_holds_no_dms_representation(world: ApiWorld) -> None:
    page = Browser(world).get(PAGE).text
    names = {v.name for v in START_VARIABLE_BY_KEY.values()}
    assert names
    assert not [name for name in names if name in page]
    assert "__FILE" not in page
    assert "file:start" not in page


@pytest.mark.parametrize("value", [str(LONG_MAX), "0", "0007", "  42  "])
def test_a_size_limit_inside_the_range_is_staged_losslessly(world: ApiWorld, value: str) -> None:
    answer = Browser(world).stage(SIZE, value)
    assert answer.status_code == HTTPStatus.OK
    assert toast(answer)["kind"] == "success"
    assert items(world) == [(SIZE, int(value), ChangeItemKind.SET)]


@pytest.mark.parametrize(
    "value",
    [str(LONG_MAX + 1), "9" * 70, "9" * 5000, "", "-1", "0x10", "1e3", "1.5", "１２", "abc"],
)
def test_a_size_limit_outside_the_range_is_refused_like_rest(world: ApiWorld, value: str) -> None:
    answer = Browser(world).stage(SIZE, value)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert toast(answer)["kind"] == "error"
    assert items(world) == []


@pytest.mark.parametrize("value", [str(LONG_MAX + 1), "-1", "0x10", ""])
def test_the_refusal_carries_the_error_code_of_the_rest_api(world: ApiWorld, value: str) -> None:
    refused = Browser(world).stage(SIZE, value)
    rest = world.signed_in("root")
    change_set = rest.post("/change-sets").json()["id"]
    answer = rest.post(f"/change-sets/{change_set}/changes", json={"key": SIZE, "value": value})
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert refused.headers["X-Error-Code"] == answer.json()["code"] == "invalid_value"


def test_a_boolean_start_setting_is_staged_as_a_boolean_and_a_malformed_one_is_refused(world: ApiWorld) -> None:
    browser = Browser(world)
    assert browser.post(f"{PAGE}/stage", key="spam.greylisting.enabled", value="maybe").status_code == (
        HTTPStatus.UNPROCESSABLE_ENTITY
    )
    assert items(world) == []
    assert browser.post(f"{PAGE}/stage", key="spam.greylisting.enabled", value="true").status_code == HTTPStatus.OK
    assert items(world) == [("spam.greylisting.enabled", True, ChangeItemKind.SET)]


@pytest.mark.parametrize("key", ["services.clamav.enabled", "no.such.key", "mail.mailbox.quota.x@example.org", ""])
def test_the_page_stages_only_start_settings(world: ApiWorld, key: str) -> None:
    answer = Browser(world).stage(key, "true")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert items(world) == []


def test_a_staged_value_is_shown_and_hides_the_controls(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.stage(SIZE, "5242880")
    page = section(browser.get(PAGE).text, SIZE)
    assert "5242880" in state(browser.get(PAGE).text, SIZE, "staged")
    assert "data-already-staged" in page
    assert "data-stage-form" not in page
    again = browser.stage(SIZE, "1")
    assert again.status_code == HTTPStatus.OK  # the same draft edits the item, as in the other views
    assert items(world) == [(SIZE, 1, ChangeItemKind.SET)]


def test_a_reset_is_offered_only_for_a_written_value_and_staged_as_its_own_kind(world: ApiWorld) -> None:
    browser = Browser(world)
    assert f'id="reset-{SIZE.replace(".", "-")}"' not in browser.get(PAGE).text
    refused = browser.post(f"{PAGE}/reset", key=SIZE)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert refused.headers["X-Error-Code"] == "unchanged"
    world.adapter.state.start_values[START_VARIABLE_BY_KEY[SIZE].name] = "5242880"
    page = browser.get(PAGE).text
    assert state(page, SIZE, "written") == "5242880"
    assert "Changed from the default" in state(page, SIZE, "source")
    assert f'id="reset-{SIZE.replace(".", "-")}"' in page
    answer = browser.post(f"{PAGE}/reset", key=SIZE)
    assert answer.status_code == HTTPStatus.OK
    assert items(world) == [(SIZE, None, ChangeItemKind.RESET)]
    assert "Reset to the DMS default" in state(browser.get(PAGE).text, SIZE, "staged")


def test_a_pending_adoption_shows_the_operator_step_and_never_a_restart(world: ApiWorld) -> None:
    apply_value(world, SIZE, "52428800")
    browser = Browser(world)
    page = browser.get(PAGE).text
    assert re.search(rf'data-recreate-command>\s*{re.escape(RECREATE_COMMAND)}\s*<', page)
    assert re.search(r"data-working-directory>\s*docker/\s*<", page)
    assert state(page, SIZE, "adoption").startswith("Pending Recreate pending")
    assert 'data-adoption="recreate_pending"' in page
    assert state(page, SIZE, "written") == "52428800"
    assert state(page, SIZE, "running") == "Unknown"
    assert "A restart is not enough" in page
    commands = re.findall(r"<code[^>]*>(.*?)</code>", page, re.DOTALL)
    assert commands and not [c for c in commands if "restart" in c]
    assert "Effective" not in page


def test_the_report_changes_no_state_and_is_shown_as_not_proven(world: ApiWorld) -> None:
    apply_value(world, SIZE, "52428800")
    browser = Browser(world)
    before = browser.get(PAGE).text
    answer = browser.post(f"{PAGE}/report-recreated")
    assert answer.status_code == HTTPStatus.OK
    assert "not proven" in toast(answer)["text"]
    after = browser.get(PAGE).text
    assert 'data-adoption="recreate_pending"' in after
    assert "reported by the operator, not proven" in after
    assert state(after, SIZE, "running") == state(before, SIZE, "running") == "Unknown"
    assert "Effective" not in after


def test_an_unobservable_value_stays_applied_unverified_with_the_text_of_the_spec(world: ApiWorld) -> None:
    apply_value(world, MAILBOX, "20000000")
    page = Browser(world).get(PAGE).text
    assert 'data-adoption="applied_unverified"' in section(page, MAILBOX)
    text = state(page, MAILBOX, "adoption")
    assert "Applied, not verified" in text
    assert "adoption not confirmed" in text
    assert "Written at" in text
    assert "Run the recreate command after this time" in text
    assert "cannot confirm the adoption" in text
    assert "Effective" not in section(page, MAILBOX)


def test_no_recreate_command_is_offered_while_a_write_runs(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_value(world, SIZE, "52428800")
    del world.app.state.mail_server
    monkeypatch.setattr(world.services.engine, "start_write_running", lambda: True)
    page = Browser(world).get(PAGE).text
    assert 'data-writing="true"' in page
    assert "Do not recreate the mail server now" in page
    assert "data-recreate-command" not in page
    assert "report-recreated" not in page
    assert RECREATE_COMMAND not in page


def test_a_viewer_sees_the_states_but_no_control_and_cannot_stage_or_report(world: ApiWorld) -> None:
    apply_value(world, SIZE, "52428800")
    viewer = Browser(world, "viewer")
    page = viewer.get(PAGE).text
    assert RECREATE_COMMAND in page
    assert "data-stage-form" not in page
    assert "report-recreated" not in page
    assert "Your role cannot change settings" in page
    for answer in (viewer.stage(SIZE, "1"), viewer.post(f"{PAGE}/reset", key=SIZE), viewer.post(f"{PAGE}/report-recreated")):
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert toast(answer)["title"] == "Not authorized"
    assert items(world) == []


def test_the_page_needs_a_session(world: ApiWorld) -> None:
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from tests.api.support import ORIGIN  # noqa: PLC0415

    answer = TestClient(world.app, base_url=ORIGIN).get(PAGE, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (HTTPStatus.SEE_OTHER, "/ui/login")
