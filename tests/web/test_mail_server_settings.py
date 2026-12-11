#!/usr/bin/env python3
#
# tests/web/test_mail_server_settings.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Mail server settings page: separate states, staging through the shared use cases, reset and the operator step."""

from __future__ import annotations

import dataclasses
import html
import json
import re
from http import HTTPStatus
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from app.adapters.v17 import start_set
from app.adapters.v17.start_operations import START_VARIABLE_BY_KEY
from app.auth.roles import Role
from app.services.dms_views import DmsUnavailableError
from app.services.staging import ChangeItemKind
from app.services.start_adoption import is_start_setting
from app.settings.registry import KEY_MAILBOX_SIZE_LIMIT, KEY_MESSAGE_SIZE_LIMIT, UnknownSettingError
from app.web.setting_labels import setting_label
from tests.api.support import LOGIN, ORIGIN, Api, ApiWorld, SignedInBrowser, build_world
from tests.web.test_views import NOT_CONNECTED_CASES, _without_connection

PAGE = "/ui/system/mail-server"
SIZE = KEY_MESSAGE_SIZE_LIMIT
MAILBOX = KEY_MAILBOX_SIZE_LIMIT
LONG_MAX = 2**63 - 1
GROUP = "delivery"
RECREATE_COMMAND = "docker compose up -d --force-recreate mailserver"


class Browser(SignedInBrowser):
    """The signed-in browser of the view tests."""

    def stage(self, key: str, value: str) -> Response:
        try:
            group = self.world.services.staging.registry.lookup(key)[0].group
        except UnknownSettingError:
            group = "delivery"
        if group not in {"delivery", "security", "forwarding", "spam", "reports"}:
            group = "delivery"
        return self.post(f"{PAGE}/groups/{group}", **{key: value})


@pytest.fixture
def world() -> ApiWorld:
    return build_world(users={"viewer": Role.READ_ONLY})


def toast(answer: Response) -> dict[str, str]:
    return json.loads(answer.headers["HX-Trigger"])["dms-toast"]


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
    assert 'href="/ui/system/mail-server"' in page
    assert 'href="/ui/system/services"' in page
    assert state(page, SIZE, "default") == "10240000"
    assert state(page, SIZE, "saved") == "Not set"
    assert state(page, SIZE, "running") == "10240000"
    assert "Never set" in state(page, SIZE, "source")
    assert state(page, SIZE, "adoption") == "No write recorded"
    assert 'data-adoption="effective"' not in page
    assert "data-recreate-command" not in page


def test_every_start_setting_has_a_curated_label_on_the_page(world: ApiWorld) -> None:
    page = Browser(world).get(PAGE).text
    keys = [d.key for d in world.services.staging.registry.definitions if is_start_setting(d)]
    assert keys
    for key in keys:
        label = setting_label(key)
        assert label, key
        assert label in page, key


def test_the_rendered_page_holds_no_dms_representation(world: ApiWorld) -> None:
    page = Browser(world).get(PAGE).text
    names = {v.name for v in START_VARIABLE_BY_KEY.values()}
    assert names
    assert not [name for name in names if name in page]
    assert "__FILE" not in page
    assert "file:start" not in page


GUI_PAGES = (PAGE, "/ui/changes", "/ui/system/services")


def _gui_contract(world: ApiWorld) -> tuple[list[str], list[tuple[str, object, ChangeItemKind]]]:
    """The pages that can show a start setting and the staged change items after one staging of the size limit."""
    browser = Browser(world)
    assert browser.stage(SIZE, "4096").status_code == HTTPStatus.OK
    pages = [re.sub(r'(name="csrf[^"]*"[^>]*value=")[^"]*', r"\1", browser.get(path).text) for path in GUI_PAGES]
    return pages, items(world)


def test_a_different_dms_variable_name_for_the_same_logical_key_leaves_the_gui_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _gui_contract(build_world(users={"viewer": Role.READ_ONLY}))
    original = START_VARIABLE_BY_KEY[SIZE]
    renamed = dataclasses.replace(original, name="POSTFIX_MESSAGE_SIZE_LIMIT_RENAMED_BY_TEST")
    monkeypatch.delitem(start_set.MANAGED_START_VARIABLES, original.name)
    monkeypatch.setitem(start_set.MANAGED_START_VARIABLES, renamed.name, renamed)
    monkeypatch.setitem(START_VARIABLE_BY_KEY, SIZE, renamed)
    after = _gui_contract(build_world(users={"viewer": Role.READ_ONLY}))
    assert f'data-setting-key="{SIZE}"' in after[0][0]
    assert not [path for path, page in zip(GUI_PAGES, after[0], strict=True) if renamed.name in page]
    assert after == before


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


@pytest.mark.parametrize("value", [str(LONG_MAX + 1), "-1", "0x10", "", "9" * 65])
def test_the_refusal_carries_the_error_code_of_the_rest_api(world: ApiWorld, value: str) -> None:
    refused = Browser(world).stage(SIZE, value)
    rest = world.signed_in("root")
    change_set = rest.post("/change-sets").json()["id"]
    answer = rest.post(f"/change-sets/{change_set}/changes", json={"key": SIZE, "value": value})
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert refused.headers["X-Error-Code"] == answer.json()["code"] == "invalid_value"


def test_a_boolean_start_setting_is_staged_as_a_boolean_and_a_malformed_one_is_refused(world: ApiWorld) -> None:
    browser = Browser(world)
    assert browser.stage("spam.greylisting.enabled", "maybe").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert items(world) == []
    assert browser.stage("spam.greylisting.enabled", "true").status_code == HTTPStatus.OK
    assert items(world) == [("spam.greylisting.enabled", True, ChangeItemKind.SET)]


def test_a_list_start_setting_is_edited_as_comma_text_and_staged_as_a_list(world: ApiWorld) -> None:
    browser = Browser(world)
    key = "forwarding.srs.exclude_domains"
    assert "forwarding" in browser.get(PAGE).text
    assert browser.stage(key, "example.org, example.net").status_code == HTTPStatus.OK
    assert items(world) == [(key, ["example.org", "example.net"], ChangeItemKind.SET)]
    assert "example.org, example.net" in section(browser.get(PAGE).text, key)


def test_an_invalid_domain_list_is_refused_like_rest_and_stages_nothing(world: ApiWorld) -> None:
    browser = Browser(world)
    for text in ("Example.org", "a.org,a.org", "a.org|b.org", "a b"):
        assert browser.stage("forwarding.srs.exclude_domains", text).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert items(world) == []


def test_the_relay_host_is_staged_as_text_and_a_login_or_malformed_host_is_refused(world: ApiWorld) -> None:
    browser = Browser(world)
    key = "relay.default_host"
    assert setting_label(key) == "Outgoing mail relay (smarthost)"
    assert "No login is stored" in section(browser.get(PAGE).text, key)
    assert browser.stage(key, "[smtp.example.org]:587").status_code == HTTPStatus.OK
    assert items(world) == [(key, "[smtp.example.org]:587", ChangeItemKind.SET)]
    assert "[smtp.example.org]:587" in section(browser.get(PAGE).text, key)


def test_an_unset_relay_host_renders_an_empty_optional_field_and_an_untouched_area_submit_stages_nothing(
    world: ApiWorld,
) -> None:
    browser = Browser(world)
    key = "relay.default_host"
    page = browser.get(PAGE).text
    tag = re.search(rf'<input[^>]*name="{re.escape(key)}"[^>]*>', page)
    assert tag is not None
    assert 'value=""' in tag.group(0) or "value=" not in tag.group(0)
    assert "required" not in tag.group(0)
    rendered = re.search(r'value="([^"]*)"', tag.group(0))
    answer = browser.post(f"{PAGE}/groups/{GROUP}", **{key: html.unescape(rendered.group(1)) if rendered else ""})
    assert answer.status_code == HTTPStatus.OK
    assert items(world) == []


def test_a_relay_host_with_a_login_stages_nothing(world: ApiWorld) -> None:
    browser = Browser(world)
    for text in ("user:secret@smtp.example.org", "smtp.example.org:0", "Smtp.example.org", "a b"):
        assert browser.stage("relay.default_host", text).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert items(world) == []


def test_report_recipients_are_staged_as_an_address_list_and_malformed_addresses_stage_nothing(world: ApiWorld) -> None:
    browser = Browser(world)
    key = "reports.pflogsumm.recipient"
    assert setting_label(key) == "Mail log summary recipients"
    assert "e-mail addresses" in section(browser.get(PAGE).text, key)
    assert browser.stage(key, "ops@example.org, admin@example.net").status_code == HTTPStatus.OK
    assert items(world) == [(key, ["ops@example.org", "admin@example.net"], ChangeItemKind.SET)]
    for text in ("Ops@example.org", "-oX@example.org", "ops@example.org;a@example.net", "a b@example.org"):
        assert browser.stage(key, text).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert (
        browser.stage("reports.sender", "a@example.org, b@example.org").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    )
    assert len(items(world)) == 1


def test_set_to_default_stages_the_default_value_without_resetting_the_setting(world: ApiWorld) -> None:
    browser = Browser(world)
    world.adapter.state.start_values[START_VARIABLE_BY_KEY[SIZE].name] = "5242880"
    page = browser.get(PAGE).text
    assert f'id="set-default-{SIZE.replace(".", "-")}"' in section(page, SIZE)
    answer = browser.post(f"{PAGE}/groups/delivery", **{SIZE: "10240000"})
    assert answer.status_code == HTTPStatus.OK
    assert items(world) == [(SIZE, 10240000, ChangeItemKind.SET)]
    assert state(browser.get(PAGE).text, SIZE, "source") == "Changed from the default"


def test_services_and_mail_server_pages_share_adoption_labels(world: ApiWorld) -> None:
    apply_value(world, "services.clamav.enabled", True)
    world.adapter.simulate_recreate()
    world.refresh()
    services = Browser(world).get("/ui/system/services").text
    settings = Browser(world).get(PAGE).text
    assert "Applied, not verified" in services
    assert "Applied, not verified" in settings


def test_an_applied_start_setting_keeps_the_result_box_with_the_recreate_step(world: ApiWorld) -> None:
    apply_value(world, SIZE, 5242880)
    text = Browser(world).get("/ui/changes").text
    assert "Saved, not yet confirmed" in text
    assert "docker compose up -d --force-recreate mailserver" in text
    assert "only the recreate is supported" in text
    assert "Every change was applied and checked" not in text


@pytest.mark.parametrize("key", ["dkim.signing.engine", "no.such.key", "mail.mailbox.quota.x@example.org", ""])
def test_the_page_stages_only_start_settings(world: ApiWorld, key: str) -> None:
    answer = Browser(world).stage(key, "true")
    assert answer.status_code == HTTPStatus.OK
    assert toast(answer)["text"] == "No changes to stage."
    assert items(world) == []


def test_a_staged_value_is_shown_and_hides_the_controls(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.stage(SIZE, "5242880")
    page = section(browser.get(PAGE).text, SIZE)
    assert "5242880" in state(browser.get(PAGE).text, SIZE, "staged")
    assert "data-already-staged" in page
    assert f'name="{SIZE}"' not in page
    again = browser.stage(SIZE, "1")
    assert again.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert toast(again)["title"] == "Already staged"
    assert items(world) == [(SIZE, 5242880, ChangeItemKind.SET)]


def test_every_group_is_one_option_area_with_one_stage_button_and_no_nested_form(world: ApiWorld) -> None:
    page = Browser(world).get(PAGE).text
    areas = re.findall(r'<form class="form-panel settings-area" id="area-([a-z_]+)" hx-post="([^"]+)"', page)
    assert areas
    assert all(url == f"{PAGE}/groups/{group}" for group, url in areas)
    assert page.count("Stage changes") == len(areas)
    for part in page.split('<form class="form-panel settings-area"')[1:]:
        assert "<form" not in part.split("</form>", 1)[0]
    assert f'name="{SIZE}"' in page
    assert 'name="value"' not in page


def test_an_area_stages_only_the_changed_settings_in_one_submit(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post(f"{PAGE}/groups/{GROUP}", **{SIZE: "5242880", MAILBOX: "1048576"})
    assert answer.status_code == HTTPStatus.OK
    assert sorted(items(world), key=str) == sorted(
        [(SIZE, 5242880, ChangeItemKind.SET), (MAILBOX, 1048576, ChangeItemKind.SET)], key=str
    )
    assert toast(answer)["text"] == "2 changes staged."
    assert f'name="{SIZE}"' not in browser.get(PAGE).text


def test_an_unchanged_area_form_stages_nothing(world: ApiWorld) -> None:
    browser = Browser(world)
    page = browser.get(PAGE).text
    rendered = re.search(rf'<input[^>]*name="{re.escape(SIZE)}"[^>]*value="([^"]*)"', page)
    assert rendered
    answer = browser.post(f"{PAGE}/groups/{GROUP}", **{SIZE: rendered.group(1)})
    assert answer.status_code == HTTPStatus.OK
    assert toast(answer)["text"] == "No changes to stage."
    assert items(world) == []


def test_a_refused_key_does_not_hide_the_other_staged_keys_and_carries_the_rest_code(world: ApiWorld) -> None:
    answer = Browser(world).post(f"{PAGE}/groups/{GROUP}", **{SIZE: "5242880", MAILBOX: "-1"})
    assert answer.status_code == HTTPStatus.OK
    assert items(world) == [(SIZE, 5242880, ChangeItemKind.SET)]
    assert toast(answer)["text"].startswith("1 change staged.")
    assert answer.headers["X-Error-Code"]
    refused = Browser(world).post(f"{PAGE}/groups/{GROUP}", **{MAILBOX: "abc"})
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_a_key_of_another_group_or_an_unknown_group_is_not_staged(world: ApiWorld) -> None:
    browser = Browser(world)
    assert browser.post(f"{PAGE}/groups/no-such-group", **{SIZE: "1"}).status_code == HTTPStatus.NOT_FOUND
    other = browser.post(f"{PAGE}/groups/{GROUP}", **{"dkim.signing.engine": "x"})
    assert toast(other)["text"] == "No changes to stage."
    assert items(world) == []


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
    tag = re.search(rf'<button[^>]*id="reset-{re.escape(SIZE.replace(".", "-"))}"[^>]*>', page)
    assert tag is not None
    payload = re.search(r'hx-vals="([^"]*)"', tag.group(0))
    assert payload is not None
    assert json.loads(html.unescape(payload.group(1))) == {"key": SIZE}
    answer = browser.post(f"{PAGE}/reset", key=SIZE)
    assert answer.status_code == HTTPStatus.OK
    assert items(world) == [(SIZE, None, ChangeItemKind.RESET)]
    assert "Reset to the DMS default" in state(browser.get(PAGE).text, SIZE, "staged")


def test_a_pending_adoption_shows_the_operator_step_and_never_a_restart(world: ApiWorld) -> None:
    apply_value(world, SIZE, "52428800")
    browser = Browser(world)
    page = browser.get(PAGE).text
    assert re.search(rf"data-recreate-command>\s*{re.escape(RECREATE_COMMAND)}\s*<", page)
    assert re.search(r"data-working-directory>\s*docker/\s*<", page)
    assert state(page, SIZE, "adoption").startswith("Pending Awaiting confirmation")
    assert 'data-adoption="recreate_pending"' in page
    assert state(page, SIZE, "written") == "52428800"
    assert state(page, SIZE, "running") == "10240000"
    assert "A restart is not enough" in page
    commands = re.findall(r"<code[^>]*>(.*?)</code>", page, re.DOTALL)
    assert commands and not [c for c in commands if "restart" in c]
    assert 'data-adoption="effective"' not in page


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
    assert state(after, SIZE, "running") == state(before, SIZE, "running") == "10240000"
    assert 'data-adoption="effective"' not in after


def test_an_unobservable_value_stays_applied_unverified_with_the_text_of_the_spec(world: ApiWorld) -> None:
    apply_value(world, MAILBOX, "20000000")
    page = Browser(world).get(PAGE).text
    assert 'data-adoption="applied_unverified"' in section(page, MAILBOX)
    text = state(page, MAILBOX, "adoption")
    assert "Applied, not verified" in text
    assert "adoption not confirmed" in text
    assert "Written at" in text
    assert "Run the recreate command after this time" not in text
    assert "cannot confirm the adoption" in text
    assert "Effective" not in text


def test_no_recreate_command_is_offered_while_a_write_runs(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    apply_value(world, SIZE, "52428800")
    monkeypatch.setattr(world.services.engine, "start_write_running", lambda: True)
    page = Browser(world).get(PAGE).text
    assert 'data-writing="true"' in page
    assert "The result is shown once the running mail server confirms it" in page
    assert "Run the recreate command after this time" not in section(page, SIZE)
    assert "shows the new value only after you recreate it" not in section(page, SIZE)
    assert "data-recreate-command" not in page
    assert "report-recreated" not in page
    assert RECREATE_COMMAND not in page


def test_a_viewer_sees_the_states_but_no_control_and_cannot_stage_or_report(world: ApiWorld) -> None:
    apply_value(world, SIZE, "52428800")
    viewer = Browser(world, "viewer")
    staged_before = items(world)
    page = viewer.get(PAGE).text
    assert RECREATE_COMMAND in page
    assert "settings-area" not in page
    assert "Stage changes" not in page
    assert "report-recreated" not in page
    assert "Your role cannot change settings" in page
    refusals = (
        viewer.stage(SIZE, "1"),
        viewer.post(f"{PAGE}/groups/{GROUP}", **{SIZE: "1"}),
        viewer.post(f"{PAGE}/reset", key=SIZE),
        viewer.post(f"{PAGE}/report-recreated"),
    )
    for answer in refusals:
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert toast(answer)["title"] == "Not authorized"
    assert items(world) == staged_before


def test_the_page_needs_a_session(world: ApiWorld) -> None:
    answer = TestClient(world.app, base_url=ORIGIN).get(PAGE, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (HTTPStatus.SEE_OTHER, "/ui/login")


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_page_shows_the_shared_notice_and_no_setting_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    for role in ("root", "viewer"):
        page = Browser(world, role).get(PAGE).text
        notice = re.search(r'<div id="mail-server-connection-notice">.*?</section>', page, re.DOTALL)
        assert notice is not None
        assert f'aria-label="{title}"' in notice.group(0) and f"<span>{badge}</span>" in notice.group(0)
        assert page.count(reason) == 1
        assert 'href="/ui/system/services"' in page
        for word in ("Not supported", "Unsupported", "Stage changes", "data-setting-key", "Not ready to save"):
            assert word not in page


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_server_refuses_every_mail_server_post_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, _title, _badge = _without_connection(world, monkeypatch, case)
    browser = Browser(world)
    for answer in (browser.stage(SIZE, "5242880"), browser.post(f"{PAGE}/reset", key=SIZE)):
        assert toast(answer)["kind"] == "error"
        assert toast(answer)["text"] == f"{reason} Nothing was staged."
    assert items(world) == []


def test_a_connected_dms_shows_no_notice(world: ApiWorld) -> None:
    page = Browser(world).get(PAGE).text
    assert "mail-server-connection-notice" not in page and "Stage changes" in page


def test_a_read_failure_with_a_confirmed_version_is_unknown_with_its_reason_and_no_notice(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_actor: object) -> object:
        raise DmsUnavailableError("interface_unreachable", "start settings could not be read")

    broken = SimpleNamespace(settings=SimpleNamespace(settings=fail), adoption=SimpleNamespace(summary=fail))
    monkeypatch.setattr("app.web.views.mail_server.get_mail_server", lambda *_args: broken)
    page = Browser(world).get(PAGE).text
    assert "mail-server-connection-notice" not in page and "Mail server not connected" not in page
    assert "<span>Unknown</span>" in page and "start settings could not be read" in page
