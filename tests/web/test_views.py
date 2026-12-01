#!/usr/bin/env python3
#
# tests/web/test_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The administration views: access, permission-aware controls, staging markers and confirmation dialogs."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone
from http import HTTPStatus
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.adapters.base import Availability
from app.adapters.contract import QueueReading, QueueReadingState
from app.audit.service import AuditLog
from app.auth.cookies import SESSION_COOKIE
from app.auth.roles import Role
from app.auth.service import LOCKOUT_THRESHOLD
from app.db.sqlite.repositories import AuditEvent
from app.schemas.capabilities import Capability
from app.services.mail_objects import PasswordPolicy
from app.services.theme_preference import ThemeChoice
from app.web.locale_format import local_number, local_time
from tests.api.support import FORM, LOGIN, ORIGIN, ApiWorld, SignedInBrowser, build_world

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


class Browser(SignedInBrowser):
    """The signed-in browser of the view tests."""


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


def test_legacy_audit_results_render_in_english_without_changing_stored_rows(world: ApiWorld) -> None:
    legacy_results = ("gesperrt", "abgewiesen: reauth_required", "erfolgreich", "verweigert", "gestartet")
    for result in legacy_results:
        AuditLog(world.services.database).record(AuditEvent("legacy", "login", result))

    answer = Browser(world).get("/ui/administration")

    assert answer.status_code == HTTPStatus.OK
    assert "Locked" in answer.text
    assert "Rejected: reauth_required" in answer.text
    assert "Success" in answer.text
    assert "Denied" in answer.text
    assert "Started" in answer.text
    assert "gestartet" not in answer.text
    stored = [row["result"] for row in world.rows("SELECT result FROM audit_log WHERE actor = 'legacy' ORDER BY id")]
    assert stored == list(legacy_results)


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
        assert 'class="ui-modal ui-modal-form" id="domain-add-dialog"' in body
        assert 'data-dialog-open="domain-add-dialog"' in body
        assert 'id="domain-add" hx-post="/ui/domains/add"' in body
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
    assert world.rows("SELECT * FROM change_items") == []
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


def _queue_page(world: ApiWorld) -> str:
    answer = Browser(world).get("/ui/queue")
    assert answer.status_code == HTTPStatus.OK
    return answer.text


def _figures(html: str) -> dict[str, str]:
    found = re.findall(r'data-queue-figure="(\w+)".*?data-queue-value>\s*(?:<span[^>]*>)?([^<]+)', html, re.DOTALL)
    return {name: value.strip() for name, value in found}


def test_queue_page_shows_the_counts_with_descriptions_and_the_measurement_time(world: ApiWorld) -> None:
    world.adapter.state.queue = (7, 4, 2, 1)
    html = _queue_page(world)
    assert 'data-queue-state="known"' in html
    assert _figures(html) == {"total": "7", "deferred": "4", "active": "2", "hold": "1"}
    assert re.search(r"Last successful measurement: <time", html)
    for text in ("Waiting messages", "Delivery failed for now", "Messages being delivered right now", "held back"):
        assert text in html


def test_queue_page_shows_a_real_zero_as_its_own_state(world: ApiWorld) -> None:
    html = _queue_page(world)
    assert 'data-queue-state="zero"' in html
    assert set(_figures(html).values()) == {"0"}
    assert "Unknown" not in html[html.index("data-queue-page") :].split("</main>")[0]


def test_queue_page_shows_an_unreadable_queue_as_unknown_never_zero(world: ApiWorld) -> None:
    world.adapter.state.queue = None
    html = _queue_page(world)
    assert 'data-queue-state="unknown"' in html
    assert set(_figures(html).values()) == {"Unknown"}
    assert "No successful measurement yet." in html


def test_queue_page_shows_unsupported_without_counts(world: ApiWorld) -> None:
    world.adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
    html = _queue_page(world)
    assert 'data-queue-state="unsupported"' in html
    assert set(_figures(html).values()) == {"Unsupported"}


def test_queue_page_marks_old_counts_as_stale_and_keeps_the_time(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = datetime.now(UTC) - timedelta(minutes=10)
    reading = QueueReading(
        state=QueueReadingState.KNOWN, reason=None, measured_at=old, total=3, deferred=3, active=0, hold=0
    )
    monkeypatch.setattr(world.services.views, "_read_queue", lambda _actor: reading)
    html = _queue_page(world)
    assert 'data-queue-state="stale"' in html
    assert 'data-queue-stale="true"' in html
    assert _figures(html)["total"] == "3"
    assert "Outdated" in html
    assert old.strftime("%Y-%m-%dT%H:%M") in html


def test_queue_page_refreshes_politely_and_offers_no_write_action(world: ApiWorld) -> None:
    world.adapter.state.queue = (2, 2, 0, 0)
    browser = Browser(world)
    html = browser.get("/ui/queue").text
    assert 'hx-trigger="every 30s' in html
    assert 'role="status" aria-live="polite"' in html
    queue_part = html[html.index("data-queue-page") :]
    assert "<form" not in queue_part.split("</main>")[0]
    for word in ("Delete", "Retry", "Release", 'type="checkbox"', "queue/delete"):
        assert word not in queue_part.split("</main>")[0]
    assert browser.post("/ui/queue/delete", entry=["AB12"]).status_code in (
        HTTPStatus.NOT_FOUND,
        HTTPStatus.METHOD_NOT_ALLOWED,
    )


def test_logs_filter_and_fragment(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = ["connect from a", "password=hunter2 login", "connect from b"]
    browser = Browser(world)
    full = browser.get("/ui/logs?category=smtp&q=connect")
    assert "connect from a" in full.text and "hunter2" not in full.text
    fragment = browser.get("/ui/logs?category=smtp&q=connect", **{"HX-Request": "true", "HX-Target": "view-body"})
    assert "<html" not in fragment.text and 'id="view-body"' in fragment.text
    assert "login" not in fragment.text.split("Log lines")[1]


def test_logs_page_beyond_the_last_page_redirects_to_the_last_page(world: ApiWorld) -> None:
    world.adapter.state.logs["smtp"] = [f"connect from {number}" for number in range(150)]
    browser = Browser(world)
    beyond = browser.client.get("/ui/logs?category=smtp&q=connect&page=999", follow_redirects=False)
    assert beyond.status_code == HTTPStatus.SEE_OTHER
    assert beyond.headers["location"] == "/ui/logs?category=smtp&q=connect&page=2"
    last = browser.get("/ui/logs?category=smtp&q=connect&page=2").text
    assert "page 2 of 2" in last and '<th scope="row">101</th>' in last
    empty = browser.client.get("/ui/logs?category=imap&page=5", follow_redirects=False)
    assert empty.headers["location"] == "/ui/logs?category=imap&q=&page=1"


def test_brand_link_leads_to_the_start_page_it_names(world: ApiWorld) -> None:
    text = Browser(world).get("/ui/dashboard").text
    brand = re.search(r'<a class="app-brand" href="([^"]+)"', text)
    assert brand is not None and brand.group(1) == "/ui/dashboard"


def test_services_subview_is_a_concept_preview(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/system/services").text
    assert "Preview" in page
    assert "not connected to a real DMS container" in page


def test_administration_creates_a_user_with_reauthentication(world: ApiWorld) -> None:
    browser = Browser(world)
    created = browser.post(
        "/ui/administration/users", name="newuser", password=CREDENTIAL, role="read_only", reauth_password=LOGIN
    )
    assert created.status_code == HTTPStatus.OK
    assert "newuser" in created.text
    wrong = browser.post(
        "/ui/administration/users",
        name="other",
        password=OTHER_CREDENTIAL,
        role="read_only",
        reauth_password=WRONG_CREDENTIAL,
    )
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.rows("SELECT name FROM app_users WHERE name = 'other'") == []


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


def test_antispam_shows_the_availability_of_each_setting_and_disables_an_unsupported_one(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    page = Browser(world).get("/ui/antispam").text
    assert 'id="spam-greylisting-enabled-availability"' in page
    assert "Availability: available" in page

    world.adapter.set_capability(Capability.RSPAMD, Availability.UNAVAILABLE)
    world.services.detector.detect()
    world.refresh()
    blocked = Browser(world).get("/ui/antispam").text
    assert "Availability: unsupported" in blocked
    assert 'aria-describedby="spam-greylisting-enabled-availability"' in blocked
