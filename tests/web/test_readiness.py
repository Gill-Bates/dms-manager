#!/usr/bin/env python3
#
# tests/web/test_readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The first-start dialog and the Setup entry replace the readiness banner; the state labels in the pending menu."""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth.roles import Role
from app.provisioning.legacy import LEGACY_START_FILE, LegacyFinding
from app.services.dms_views import DmsUnavailableError
from app.services.staging import STATUS_AWAITING_EXTERNAL
from app.web import readiness as web_readiness
from app.web import support
from app.web.support import pending_state
from tests.api.support import ORIGIN, ApiWorld, build_world
from tests.web.test_onboarding import attach
from tests.web.test_views import CREDENTIAL, Browser

PAGE = "/ui/domains"
PROMPT = 'id="setup-prompt"'
SETUP_ENTRY = 'href="/ui/setup"'
NO_BANNER = ("readiness-banner", "readiness-title", "data-readiness", "data-dms-stage")


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": 1048576}, users={"operator": Role.OPERATOR})


def nav_of(page: str) -> str:
    return page[page.index('<nav class="app-nav"') : page.index("</nav>")]


@pytest.mark.parametrize("path", [PAGE, "/ui/drift", "/ui/dashboard"])
def test_a_fresh_installation_asks_for_the_setup_on_every_page_without_a_banner(world: ApiWorld, path: str) -> None:
    attach(world, "fresh")
    page = Browser(world).get(path).text
    assert PROMPT in page
    assert "New setup detected" in page
    assert "Do you want to start the setup wizard now?" in page
    assert ">Yes</a>" in page
    assert ">No</button>" in page
    assert "ask me again</button>" in page
    assert 'href="/ui/setup" data-setup-prompt-yes' in page
    assert "/static/js/setup-prompt.js" in page
    assert SETUP_ENTRY in nav_of(page)
    assert not [marker for marker in NO_BANNER if marker in page]


def test_the_setup_page_has_the_entry_but_no_dialog(world: ApiWorld) -> None:
    attach(world, "fresh")
    page = Browser(world).get("/ui/setup").text
    assert PROMPT not in page
    assert 'aria-current="page"' in nav_of(page).split(SETUP_ENTRY)[1].split("</a>")[0]


def test_an_existing_installation_gets_no_dialog_no_entry_and_no_banner(world: ApiWorld) -> None:
    attach(world, "existing")
    for path in (PAGE, "/ui/dashboard"):
        page = Browser(world).get(path).text
        assert PROMPT not in page
        assert SETUP_ENTRY not in nav_of(page)
        assert not [marker for marker in NO_BANNER if marker in page]


def test_a_user_who_may_not_run_the_setup_is_not_asked(world: ApiWorld) -> None:
    attach(world, "fresh")
    page = Browser(world, "operator").get(PAGE).text
    assert PROMPT not in page
    assert SETUP_ENTRY not in nav_of(page)


def test_the_missing_dms_state_stays_on_the_dashboard_of_an_existing_installation(world: ApiWorld) -> None:
    attach(world, "existing")
    page = Browser(world).get("/ui/dashboard").text
    assert "data-overview-state" in page
    assert "DMS could not be read" not in Browser(world).get(PAGE).text


def test_the_failure_card_of_the_dashboard_links_to_the_setup_while_it_is_offered(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(_actor: object) -> list[object]:
        raise DmsUnavailableError("dms_down", "DMS version not confirmed; the configuration is not read")

    monkeypatch.setattr(world.services.dashboard, "tiles", down)
    attach(world, "fresh")
    card = Browser(world).get("/ui/dashboard").text
    assert "DMS version not confirmed" in card
    assert ">Open setup</a>" in card
    attach(world, "existing")
    assert ">Open setup</a>" not in Browser(world).get("/ui/dashboard").text


def test_a_leftover_of_the_former_setup_still_names_its_recovery_step(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding = LegacyFinding("legacy_dms_env", "/m/dms.env", "/host/dms.env", "an old file", "delete the old file")
    monkeypatch.setattr(support, "detect_legacy_state", lambda _environment: (finding,))
    page = Browser(world).get(PAGE).text
    assert 'data-legacy-state="legacy_dms_env"' in page
    assert "delete the old file" in page


def test_the_legacy_warning_follows_the_environment_the_app_was_created_with(
    world: ApiWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / LEGACY_START_FILE).write_text("old")
    monkeypatch.delenv("DMS_MANAGER_DMS_MANAGED_DIR", raising=False)
    assert 'data-legacy-state="dms.env"' not in Browser(world).get(PAGE).text
    world.app.state.environ = {"DMS_MANAGER_DMS_MANAGED_DIR": str(managed)}
    page = Browser(world).get(PAGE).text
    assert 'data-legacy-state="dms.env"' in page
    assert str(managed) in page


def test_the_readiness_facts_read_the_environment_the_app_was_created_with(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = {"DMS_MANAGER_DMS_CONFIG_DIR": "/created-with"}
    seen: list[object] = []
    monkeypatch.setattr(web_readiness, "detect_legacy_state", lambda given: seen.append(given) or ())
    monkeypatch.setattr(web_readiness, "directories", lambda given: seen.append(given) or (Path("/nowhere"),) * 3)
    world.app.state.environ = environment
    Browser(world).get("/ui/dashboard")
    assert seen
    assert all(given is environment for given in seen)


def test_an_htmx_fragment_without_the_shell_carries_no_dialog(world: ApiWorld) -> None:
    attach(world, "fresh")
    answer = Browser(world).get(PAGE, **{"HX-Request": "true", "HX-Target": "view-body"})
    assert answer.status_code == HTTPStatus.OK
    assert PROMPT not in answer.text


def test_the_login_page_has_no_dialog(world: ApiWorld) -> None:
    attach(world, "fresh")
    assert PROMPT not in TestClient(world.app, base_url=ORIGIN).get("/ui/login").text


def test_the_pending_menu_names_the_staged_state(world: ApiWorld) -> None:
    browser = Browser(world)
    assert browser.post("/ui/domains/add", domain="new.example", password=CREDENTIAL).status_code == HTTPStatus.OK
    menu = browser.get("/ui/fragments/pending-changes").text
    assert 'data-config-state="staged"' in menu
    assert "Staged · not applied yet" in menu


def test_the_pending_menu_names_stored_in_deployment_for_an_awaiting_change_set() -> None:
    state = pending_state(STATUS_AWAITING_EXTERNAL)
    assert state == ("stored_in_deployment", "Stored in deployment")
