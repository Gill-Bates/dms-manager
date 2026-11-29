#!/usr/bin/env python3
#
# tests/web/test_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The administration views: access, permission-aware controls, staging markers and confirmation dialogs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from http import HTTPStatus
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.auth.cookies import SESSION_COOKIE
from app.auth.roles import Role
from app.auth.service import LOCKOUT_THRESHOLD
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER
from app.services.mail_objects import PasswordPolicy
from app.services.theme_preference import ThemeChoice
from app.web.locale_format import local_number, local_time
from tests.api.support import LOGIN, ORIGIN, ApiWorld, build_world

FORM = "application/x-www-form-urlencoded"
CREDENTIAL = "Passw0rd-long-enough-1"
OTHER_CREDENTIAL = "a-long-enough-pass-2"
WRONG_CREDENTIAL = "nope"
PAGES = (
    "domains",
    "mailboxes",
    "aliases",
    "antispam",
    "queue",
    "logs",
    "system",
    "system/services",
    "administration",
)


class Browser:
    """A signed-in browser: the session cookie, and for HTMX actions the Origin and CSRF token."""

    def __init__(self, world: ApiWorld, name: str = "root") -> None:
        self.client = TestClient(world.app, base_url=ORIGIN, raise_server_exceptions=False)
        answer = self.sign_in(name)
        assert answer.status_code == HTTPStatus.SEE_OTHER

    def sign_in(self, name: str, password: str = LOGIN):
        return self.client.post(
            "/ui/login",
            content=urlencode({"name": name, "password": password}),
            headers={"Origin": ORIGIN, "content-type": FORM},
            follow_redirects=False,
        )

    def get(self, path: str, **headers: str):
        return self.client.get(path, headers=headers)

    def post(self, path: str, **fields: str):
        return self.client.post(
            path,
            content=urlencode(fields, doseq=True),
            headers={
                "Origin": ORIGIN,
                "content-type": FORM,
                "HX-Request": "true",
                CSRF_HEADER: self.client.cookies.get(CSRF_COOKIE, ""),
            },
        )


@pytest.fixture
def world() -> ApiWorld:
    return build_world(
        mailboxes={"anna@example.org": 1048576, "bert@example.org": None},
        users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR},
    )


def test_pages_need_a_session(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    root = client.get("/", follow_redirects=False)
    assert root.status_code == HTTPStatus.SEE_OTHER
    assert root.headers["location"] == "/ui/dashboard"
    assert client.get("/").url.path == "/ui/login"
    for path in PAGES:
        answer = client.get(f"/ui/{path}", follow_redirects=False)
        assert answer.status_code == HTTPStatus.SEE_OTHER
        assert answer.headers["location"] == "/ui/login"
    action = client.post(
        "/ui/domains/add", content="domain=x.org", headers={"HX-Request": "true", "content-type": FORM}
    )
    assert action.headers.get("HX-Redirect") == "/ui/login" or action.status_code in {401, 403}


def test_login_refuses_wrong_credentials(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    answer = client.post(
        "/ui/login",
        content=urlencode({"name": "root", "password": "wrong"}),
        headers={"Origin": ORIGIN, "content-type": FORM},
    )
    assert answer.status_code == HTTPStatus.UNAUTHORIZED
    assert "Sign-in failed" in answer.text


@pytest.mark.parametrize("path", PAGES)
def test_every_view_renders_with_navigation_and_one_offline_indicator(world: ApiWorld, path: str) -> None:
    answer = Browser(world).get(f"/ui/{path}")
    assert answer.status_code == HTTPStatus.OK
    assert 'aria-current="page"' in answer.text
    assert answer.text.count("DMS offline") == 1
    assert f"DMS Manager v{__version__} (" in answer.text
    assert 'href="https://github.com/Gill-Bates/dms-manager"' in answer.text
    assert answer.text.index('class="app-topbar"') < answer.text.index("DMS offline") < answer.text.index("<main")
    assert "Simulated" not in answer.text
    assert "simulated adapter" not in answer.text
    for label in ("Domains", "Mailboxes", "Aliases", "Antispam", "Mail queue", "Logs", "System", "Administration"):
        assert label in answer.text


def test_signed_in_pages_render_the_server_theme_before_loading_styles(world: ApiWorld) -> None:
    browser = Browser(world)
    world.services.theme_preferences.save(world.services.auth.login("root", LOGIN).principal.actor, 1, ThemeChoice.DARK)

    answer = browser.get("/ui/dashboard")

    assert answer.status_code == HTTPStatus.OK
    assert '<html lang="en" data-theme="dark" data-theme-user="true">' in answer.text
    assert answer.text.index('data-theme="dark"') < answer.text.index("/static/css/tokens.css")


def test_domain_staging_marks_the_change_and_updates_the_pending_indicator(world: ApiWorld) -> None:
    browser = Browser(world)
    alone = browser.post("/ui/domains/add", domain="empty.example", password=CREDENTIAL)
    assert alone.status_code == HTTPStatus.OK
    assert (
        browser.post("/ui/mailboxes/create", address="carl@new.example", password=CREDENTIAL).status_code
        == HTTPStatus.OK
    )
    answer = browser.post("/ui/domains/add", domain="new.example", password=CREDENTIAL)
    assert answer.status_code == HTTPStatus.OK
    assert ">Staged</span>" in answer.text
    assert answer.headers["HX-Trigger"] == "pending-changed"
    assert "Pending changes: 8" in browser.get("/ui/fragments/pending-changes").text
    assert "Staged · not applied yet" in browser.get("/ui/domains").text
    assert world.adapter.state.mailboxes.keys() == {"anna@example.org", "bert@example.org"}


def test_domain_creation_stages_postmaster_once_and_rolls_back_on_a_weak_password(world: ApiWorld) -> None:
    browser = Browser(world)
    weak = browser.post("/ui/domains/add", domain="fresh.example.org", password=CREDENTIAL[:3])
    assert weak.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Pending changes: 0" in browser.get("/ui/fragments/pending-changes").text
    answer = browser.post("/ui/domains/add", domain="fresh.example.org", password=CREDENTIAL)
    assert "mailbox postmaster@fresh.example.org" in answer.text
    assert "Pending changes: 3" in browser.get("/ui/fragments/pending-changes").text
    again = browser.post("/ui/domains/add", domain="fresh.example.org", password=CREDENTIAL)
    assert again.status_code == HTTPStatus.OK
    assert "Pending changes: 3" in browser.get("/ui/fragments/pending-changes").text
    staged = world.services.staging.list_change_sets(world.services.auth.login("root", LOGIN).principal.actor)
    keys = {item.logical_key for change_set in staged for item in change_set.items}
    assert "mailbox.postmaster@fresh.example.org.exists" in keys
    assert "mailbox.postmaster@fresh.example.org.password_hash" in keys


def test_domain_form_asks_for_the_postmaster_password_with_its_assets(world: ApiWorld) -> None:
    browser = Browser(world)
    page = browser.get("/ui/domains").text
    refused = browser.post("/ui/domains/add", domain="not a domain").text
    assert "/static/js/mailbox-create.js" in page
    assert "/static/css/mailbox-create.css" in page
    for body in (page, refused):
        assert "postmaster@&lt;domain&gt; is staged" in body
        assert f'name="password" type="password" required minlength="{PasswordPolicy.min_length}"' in body


def test_staging_errors_are_shown_as_fragment_notice(world: ApiWorld) -> None:
    answer = Browser(world).post("/ui/domains/add", domain="not a domain")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert answer.headers["X-UI-Fragment"] == "1"
    assert 'role="alert"' in answer.text


def test_mailbox_removal_needs_the_address_and_names_the_mail_data(world: ApiWorld) -> None:
    browser = Browser(world)
    page = browser.get("/ui/mailboxes").text
    assert 'id="remove-mailbox-dialog"' in page
    assert 'data-fill-address="anna@example.org"' in page
    assert "Mail data" in page
    refused = browser.post("/ui/mailboxes/remove", address="anna@example.org", confirm_address="other@example.org")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Removal staged</span>" not in browser.get("/ui/mailboxes").text
    accepted = browser.post("/ui/mailboxes/remove", address="anna@example.org", confirm_address="anna@example.org")
    assert accepted.status_code == HTTPStatus.OK
    assert "Removal staged</span>" in accepted.text


def test_mailbox_creation_never_shows_the_password(world: ApiWorld) -> None:
    browser = Browser(world)
    marker = "S3cret-value-for-test-1"
    answer = browser.post("/ui/mailboxes/create", address="carl@example.org", password=marker, quota_mib="5")
    assert answer.status_code == HTTPStatus.OK
    assert marker not in answer.text
    assert marker not in browser.get("/ui/mailboxes").text
    assert "Creation staged" in browser.get("/ui/mailboxes").text


def test_controls_without_permission_are_not_rendered_and_actions_are_refused(world: ApiWorld) -> None:
    viewer = Browser(world, "viewer")
    page = viewer.get("/ui/mailboxes").text
    assert "Create mailbox" not in page
    assert "remove-mailbox-dialog" not in page
    refused = viewer.post("/ui/mailboxes/create", address="x@example.org", password=CREDENTIAL)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Not authorized" in refused.text
    assert "DNS check" not in viewer.get("/ui/domains").text
    assert "Create user" not in viewer.get("/ui/administration").text


def test_aliases_are_staged_and_removed(world: ApiWorld) -> None:
    browser = Browser(world)
    staged = browser.post(
        "/ui/aliases/set", source="info@example.org", kind="address", targets="anna@example.org, bert@example.org"
    )
    assert staged.status_code == HTTPStatus.OK
    assert "staged" in staged.text
    refused = browser.post("/ui/aliases/set", source="x@example.org", kind="address", targets="  ")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_antispam_states_when_rspamd_is_disabled(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "inactive"
    world.refresh()
    page = Browser(world).get("/ui/antispam").text
    assert "unavailable: Rspamd is disabled" in page
    assert 'id="stats-title"' not in page


def test_antispam_lists_unsupported_functions_with_reason(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    page = Browser(world).get("/ui/antispam").text
    assert "Filter rules" in page
    assert "not supported: no integration path has been verified" in page


def test_antispam_setting_is_staged_with_the_learning_warning(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    assert "shared learning database" in browser.get("/ui/antispam").text
    answer = browser.post("/ui/antispam/settings", key="spam.greylisting.enabled", value="true")
    assert answer.status_code == HTTPStatus.OK
    assert "staged: Yes" in answer.text


def test_queue_is_unsupported_and_deletion_names_the_count(world: ApiWorld) -> None:
    browser = Browser(world)
    assert "Not supported" in browser.get("/ui/queue").text
    dialog = browser.post("/ui/queue/confirm-delete", entry=["AB12", "CD34", "EF56"])
    assert dialog.status_code == HTTPStatus.OK
    assert "data-auto-open" in dialog.text
    assert "<strong>3</strong> Messages" in dialog.text
    refused = browser.post("/ui/queue/delete", entry=["AB12"])
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Not supported" in refused.text
    assert browser.post("/ui/queue/confirm-delete").status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_logs_filter_and_fragment(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["connect from a", "password=hunter2 login", "connect from b"]
    browser = Browser(world)
    full = browser.get("/ui/logs?category=smtp&q=connect")
    assert "connect from a" in full.text and "hunter2" not in full.text
    fragment = browser.get("/ui/logs?category=smtp&q=connect", **{"HX-Request": "true", "HX-Target": "view-body"})
    assert "<html" not in fragment.text and 'id="view-body"' in fragment.text
    assert "login" not in fragment.text.split("Log lines")[1]


def test_services_subview_is_a_concept_preview(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/system/services").text
    assert "Preview" in page
    assert "not connected to a real DMS container" in page


def test_administration_creates_a_user_with_reauthentication(world: ApiWorld) -> None:
    browser = Browser(world)
    created = browser.post(
        "/ui/administration/users", name="newuser", password=CREDENTIAL, role="lesezugriff", reauth_password=LOGIN
    )
    assert created.status_code == HTTPStatus.OK
    assert "newuser" in created.text
    wrong = browser.post(
        "/ui/administration/users",
        name="other",
        password=OTHER_CREDENTIAL,
        role="lesezugriff",
        reauth_password=WRONG_CREDENTIAL,
    )
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_pending_changes_can_be_discarded_from_the_indicator(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.post("/ui/mailboxes/create", address="gone@gone.example", password=CREDENTIAL)
    change_set = world.services.staging.list_change_sets(world.services.auth.login("root", LOGIN).principal.actor)[0]
    answer = browser.post(f"/ui/changes/{change_set.id}/discard")
    assert answer.status_code == HTTPStatus.OK
    assert "Staged changes" not in answer.text


def test_logout_ends_the_session(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post("/ui/logout")
    assert answer.headers["HX-Redirect"] == "/ui/login"
    assert browser.client.get("/ui/domains", follow_redirects=False).status_code == HTTPStatus.SEE_OTHER


def _submit_login(client: TestClient, fields: dict[str, str], **headers: str):
    return client.post(
        "/ui/login",
        content=urlencode(fields),
        headers={"Origin": ORIGIN, "content-type": FORM, **headers},
        follow_redirects=False,
    )


def test_login_honeypot_refuses_even_correct_credentials_without_locking_the_account(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    trapped = _submit_login(client, {"name": "root", "password": LOGIN, "contact_reference": "x"})
    wrong = _submit_login(client, {"name": "root", "password": "wrong", "contact_reference": ""})
    assert trapped.status_code == wrong.status_code == HTTPStatus.UNAUTHORIZED
    assert trapped.text == wrong.text
    assert not client.cookies
    keys = [row["key"] for row in world.services.database.query_all("SELECT key FROM login_attempts WHERE success = 0")]
    assert sorted(keys) == ["account:root", "ip:testclient", "ip:testclient"]


def test_login_answers_htmx_with_a_redirect_or_an_error_fragment(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    refused = _submit_login(client, {"name": "root", "password": "wrong"}, **{"HX-Request": "true"})
    assert refused.status_code == HTTPStatus.UNAUTHORIZED
    assert refused.headers["X-UI-Fragment"] == "1"
    assert "ui-notification-error" in refused.text
    assert "<form" not in refused.text
    accepted = _submit_login(client, {"name": "root", "password": LOGIN}, **{"HX-Request": "true"})
    assert accepted.status_code == HTTPStatus.NO_CONTENT
    assert accepted.headers["HX-Redirect"] == "/ui/dashboard"
    assert SESSION_COOKIE in client.cookies
    again = client.get("/ui/login", follow_redirects=False)
    assert again.headers["location"] == "/ui/dashboard"


def test_a_locked_login_tells_how_long_to_wait(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    for _ in range(LOCKOUT_THRESHOLD):
        world.services.database.execute(
            "INSERT INTO login_attempts (key, ts, success) VALUES ('account:root', ?, 0)",
            (datetime.now(UTC).isoformat(),),
        )
    answer = _submit_login(client, {"name": "root", "password": LOGIN})
    assert answer.status_code == HTTPStatus.TOO_MANY_REQUESTS
    assert int(answer.headers["Retry-After"]) > 0
    assert answer.headers["Cache-Control"] == "no-store"


def test_the_login_page_drops_a_dead_session_cookie(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, "gone")
    answer = client.get("/ui/login")
    assert answer.status_code == HTTPStatus.OK
    assert f'{SESSION_COOKIE}=""' in answer.headers["set-cookie"]


def test_timestamps_and_numbers_are_emitted_machine_readable_for_the_browser() -> None:
    aware = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    assert str(local_time(aware)) == (
        '<time class="local-time" datetime="2026-01-02T01:04:05Z" data-ts>2026-01-02 01:04:05 UTC</time>'
    )
    assert 'datetime="2026-03-04T05:06:07Z"' in str(local_time("2026-03-04 05:06:07"))
    assert str(local_time(None)) == "–"
    assert local_time("<b>x</b>") == "<b>x</b>"  # plain str: Jinja escapes it
    assert str(local_number(1234567.5)) == '<span class="local-number" data-number="1234567.5">1234567.5</span>'
    rate = str(local_number(0.1234, fraction=1, percent=True))
    assert 'data-number="0.1234"' in rate
    assert 'data-number-style="percent"' in rate
    assert 'data-fraction="1"' in rate
    assert rate.endswith(">12.3 %</span>")
