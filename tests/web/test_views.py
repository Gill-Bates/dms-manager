#!/usr/bin/env python3
#
# tests/web/test_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The administration views: access, permission-aware controls, staging markers and confirmation dialogs."""

from __future__ import annotations

import html
import importlib
import json
import logging
import pkgutil
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from gillbates_geoip import GeoIPConfig, GeoIPUnavailableError, LogSink
from gillbates_geoip import GeoIPDatabases as PinnedGeoIPDatabases
from gillbates_github_release_checker import ReleaseNotFoundError

from app import __version__
from app.adapters.base import Availability
from app.adapters.contract import QueueReading, QueueReadingState, ServiceObservation
from app.audit.service import AuditLog
from app.auth.cookies import SESSION_COOKIE
from app.auth.roles import Role
from app.auth.service import LOCKOUT_THRESHOLD
from app.db.sqlite.repositories import AuditEvent
from app.middleware.csrf import CSRF_HEADER
from app.schemas.capabilities import Capability
from app.services.dms_views import DmsUnavailableError, DmsViewService
from app.services.ip_enrichment import MAX_LOOKUP_IPS, IpEnrichment
from app.services.mail_objects import PasswordPolicy
from app.services.read_state import REASON_REFRESH_EXHAUSTED, REFRESH_LIMIT
from app.services.readiness import ReadinessFacts, connection
from app.services.service_condition import SERVICE_STATUS_MAX_AGE
from app.services.theme_preference import ThemeChoice
from app.services.update_check import REASON_NO_MANAGER_RELEASE, Subject, UpdateCheckService
from app.web import views as web_views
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
    "system?tab=services",
    "administration",
    "about",
)


class Browser(SignedInBrowser):
    """The signed-in browser of the view tests."""


@pytest.fixture
def world() -> ApiWorld:
    return build_world(
        mailboxes={"anna@example.org": 1048576, "bert@example.org": None},
        users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR},
    )


ABOUT_SUBJECTS = len(Subject)
STAGED_FILTER_ITEMS = 2
PAGE_ACCEPT = {"Accept": "text/html,application/xhtml+xml"}
EXPECTED_ENRICHED_ADDRESSES = 3
EXPECTED_GEOIP_DATABASES = 2
EXPECTED_UNSUPPORTED_RULE_PANELS = 2
GEOIP_DOWNLOAD_HOST = "github.com"
GOOGLE_ASN = 15169


def test_an_unknown_address_in_the_browser_leads_to_the_dashboard_or_the_login(world: ApiWorld) -> None:
    anonymous = TestClient(world.app, base_url=ORIGIN)
    unknown = anonymous.get("/ui/no-such-page", headers=PAGE_ACCEPT, follow_redirects=False)
    assert (unknown.status_code, unknown.headers["location"]) == (HTTPStatus.SEE_OTHER, "/ui/dashboard")
    assert anonymous.get("/ui/no-such-page", headers=PAGE_ACCEPT).url.path == "/ui/login"
    signed_in = Browser(world)
    assert signed_in.client.get("/ui/no-such-page", headers=PAGE_ACCEPT).url.path == "/ui/dashboard"
    # API clients and htmx fragments keep the machine-readable error.
    assert signed_in.client.get("/api/v1/no-such-route", headers=PAGE_ACCEPT).status_code == HTTPStatus.NOT_FOUND
    fragment = signed_in.client.get("/ui/no-such-page", headers={**PAGE_ACCEPT, "HX-Request": "true"})
    assert fragment.status_code == HTTPStatus.NOT_FOUND
    assert signed_in.client.get("/ui/no-such-page").status_code == HTTPStatus.NOT_FOUND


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
    assert action.headers.get("HX-Redirect") == "/ui/login"


def test_ip_enrichment_is_authenticated_bounded_to_literal_ips_and_keeps_ipv6_keys(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    database_calls: list[str] = []
    updater_starts: list[object] = []
    log_sinks: list[LogSink] = []

    class Updater:
        def stop(self) -> None:
            pass

    class Databases:
        def __init__(self, _config: object, *, log: LogSink) -> None:
            self.calls = database_calls
            self.log = log
            log_sinks.append(log)

        def lookup(self, ip: str) -> dict[str, str | int | None]:
            self.log.info("City DB not found at /cache/GeoLite2-City.mmdb")
            self.log.info("ASN DB not found at /cache/GeoLite2-ASN.mmdb")
            self.calls.append(ip)
            return {"city": None, "country": "US" if ":" not in ip else None, "asn": GOOGLE_ASN, "provider": "Google"}

        def signature(self, _kind: str) -> tuple[int, int, int]:
            return (1, 1, 1)

        def start_auto_update(self, **kwargs: object) -> Updater:
            updater_starts.append(kwargs)
            self.log.info("City DB updated at /cache/GeoLite2-City.mmdb")
            return Updater()

        def close(self) -> None:
            pass

    monkeypatch.setattr("app.services.ip_enrichment.GeoIPDatabases", Databases)
    enrichment = IpEnrichment()
    world.app.state.ip_enrichment = enrichment
    anonymous = TestClient(world.app, base_url=ORIGIN)
    denied = anonymous.post("/ui/ip-enrichment", json={"ips": ["8.8.8.8"]}, follow_redirects=False)
    assert denied.status_code == HTTPStatus.SEE_OTHER
    assert denied.headers["location"] == "/ui/login"

    browser = Browser(world)
    with caplog.at_level(logging.DEBUG, logger="app.services.ip_enrichment"):
        answer = browser.client.post(
            "/ui/ip-enrichment",
            json={"ips": ["8.8.8.8", "8.8.8.8", "8.8.8.8:53", "localhost", "10.0.0.1", "2001:4860:4860:0:0:0:0:8888"]},
            headers={"Origin": ORIGIN, CSRF_HEADER: browser.client.cookies.get("dms_csrf", "")},
        )
    assert answer.status_code == HTTPStatus.OK
    assert database_calls == ["8.8.8.8", "2001:4860:4860::8888"]
    data = answer.json()["data"]
    assert data["8.8.8.8"] == {
        "city": None,
        "country": "US",
        "asn": GOOGLE_ASN,
        "provider": "Google",
        "global": True,
        "pending": False,
    }
    assert data["10.0.0.1"]["global"] is False
    assert data["2001:4860:4860:0:0:0:0:8888"]["asn"] == GOOGLE_ASN
    assert "localhost" not in data and "8.8.8.8:53" not in data
    assert len(data) == EXPECTED_ENRICHED_ADDRESSES
    app_records = [record for record in caplog.records if record.name == "app.services.ip_enrichment"]
    cache_misses = [record for record in app_records if "DB not found at /cache/" in record.message]
    assert {record.levelno for record in cache_misses} == {logging.DEBUG}
    assert any(
        record.levelno == logging.INFO and record.message == "City DB updated at /cache/GeoLite2-City.mmdb"
        for record in app_records
    )
    assert len(log_sinks) == 1
    enrichment.close()
    closed = enrichment.lookup_many(["8.8.4.4"])
    assert len(updater_starts) == 1, "a closed enrichment must not start a new updater"
    assert "8.8.4.4" not in database_calls, "a closed enrichment must not touch the closed database"
    assert closed["8.8.4.4"] == {"city": None, "country": None, "asn": None, "provider": None, "global": True}


def test_pinned_geoip_cache_misses_are_debug_and_failed_bootstrap_stays_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log_sinks: list[LogSink] = []

    class SinkCapture:
        def __init__(self, _config: object, *, log: LogSink) -> None:
            log_sinks.append(log)

        def close(self) -> None:
            pass

    monkeypatch.setattr("app.services.ip_enrichment.GeoIPDatabases", SinkCapture)
    enrichment = IpEnrichment()
    try:
        log_sink = log_sinks[0]
    finally:
        enrichment.close()

    resolver_calls: list[str] = []

    def offline_resolver(host: str) -> list[str]:
        resolver_calls.append(host)
        message = "network disabled by the test"
        raise OSError(message)

    databases = PinnedGeoIPDatabases(
        GeoIPConfig(directory=tmp_path / "geoip", min_city_size=1, min_asn_size=1, max_attempts=1),
        log=log_sink,
        resolver=offline_resolver,
    )
    try:
        with caplog.at_level(logging.DEBUG, logger="app.services.ip_enrichment"):
            databases.lookup("8.8.8.8")
            before_ensure = [record for record in caplog.records if record.name == "app.services.ip_enrichment"]
            assert not any(record.levelno >= logging.WARNING for record in before_ensure)
            with pytest.raises(GeoIPUnavailableError):
                databases.ensure()
    finally:
        databases.close()

    records = [record for record in caplog.records if record.name == "app.services.ip_enrichment"]
    cache_misses = [record for record in records if "DB not found at " in record.message]
    assert len(cache_misses) == EXPECTED_GEOIP_DATABASES
    assert {record.levelno for record in cache_misses} == {logging.DEBUG}
    assert resolver_calls == [GEOIP_DOWNLOAD_HOST] * EXPECTED_GEOIP_DATABASES
    assert any(
        record.levelno == logging.ERROR and "download failed after 1 attempts" in record.message for record in records
    )
    assert any(
        record.levelno == logging.WARNING and "GeoIP City DB unavailable" in record.message for record in records
    )
    assert any(record.levelno == logging.WARNING and "GeoIP ASN DB unavailable" in record.message for record in records)


def test_the_browser_batches_ip_lookups_within_the_server_limit() -> None:
    source = (Path(__file__).parents[2] / "app/static/js/ip-enrichment.js").read_text(encoding="utf-8")
    match = re.search(r"const LOOKUP_LIMIT = (\d+);", source)
    assert match is not None
    assert int(match.group(1)) <= MAX_LOOKUP_IPS, "addresses beyond the server limit are dropped unanswered"


def test_login_refuses_wrong_credentials(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    answer = client.post(
        "/ui/login",
        content=urlencode({"name": "root", "password": "wrong"}),
        headers={"Origin": ORIGIN, "content-type": FORM},
    )
    assert answer.status_code == HTTPStatus.UNAUTHORIZED
    assert "Sign-in failed" in answer.text


def test_audit_results_render_as_display_text_without_changing_stored_rows(world: ApiWorld) -> None:
    events = (
        AuditEvent("audit", "login", "locked", source_ip="192.0.2.10"),
        AuditEvent("audit", "login", "rejected: domain_has_dependents", target="example.test"),
        AuditEvent("audit", "theme.preference.update", "success", source_ip="2001:db8::7"),
        AuditEvent("audit", "changeset.stage", "denied", target="<b>setting.key</b>"),
        AuditEvent("audit", "custom.thing", "rejected: unknown_reason_code"),
        AuditEvent("audit", "login", "started"),
        AuditEvent("audit", "login", "mystery<i>"),
    )
    for event in events:
        AuditLog(world.services.database).record(event)
    stamps = [row["ts_utc"] for row in world.rows("SELECT ts_utc FROM audit_log WHERE actor = 'audit' ORDER BY id")]

    answer = Browser(world).get("/ui/administration")

    assert answer.status_code == HTTPStatus.OK
    text = answer.text[answer.text.index('id="audit-title"') :]
    for label in ("Sign in", "Theme preference updated", "Stage change"):
        assert label in text
    assert '<code class="audit-code">custom.thing</code>' in text
    assert '<span class="ui-status ui-status-danger"><span>Locked</span>' in text
    assert '<span class="ui-status ui-status-danger"><span>Rejected</span>' in text
    assert '<span class="ui-status ui-status-success"><span>Successful</span>' in text
    assert '<span class="ui-status ui-status-danger"><span>Denied</span>' in text
    assert '<span class="ui-status ui-status-warning"><span>Started</span>' in text
    assert '<span class="ui-status ui-status-neutral"><span>Unknown</span>' in text
    assert "mystery&lt;i&gt;" in text
    assert text.count("ui-status-success") == text.count("<span>Successful</span>")
    assert "A domain can only be removed together with all of its mailboxes and aliases in the same change set." in text
    assert '<code class="audit-code">domain_has_dependents</code>' in text
    assert '<code class="audit-code">unknown_reason_code</code>' in text
    assert "&lt;b&gt;setting.key&lt;/b&gt;" in text
    assert "<b>setting.key</b>" not in text
    assert text.count("192.0.2.10") == 1
    assert '<span data-ip-enrichment="metadata">192.0.2.10</span>' in text
    assert text.count("2001:db8::7") == 1
    for stamp in stamps:
        moment = datetime.fromisoformat(stamp).astimezone(UTC)
        assert f'datetime="{moment.isoformat().replace("+00:00", "Z")}"' in text
        assert f"(recorded {stamp})" in text
    stored = world.rows("SELECT action, result, target, source_ip FROM audit_log WHERE actor = 'audit' ORDER BY id")
    assert [(row["action"], row["result"], row["target"], row["source_ip"]) for row in stored] == [
        (e.action, e.result, e.target, e.source_ip) for e in events
    ]


def test_local_time_keeps_recorded_sub_seconds_only_when_precise() -> None:
    stamp = "2026-12-03T16:28:48.639072+00:00"

    assert 'datetime="2026-12-03T16:28:48.639072Z"' in str(local_time(stamp, precise=True))
    assert 'datetime="2026-12-03T16:28:48Z"' in str(local_time(stamp))
    assert ">2026-12-03 16:28:48 UTC</time>" in str(local_time(stamp, precise=True))


@pytest.mark.parametrize("path", PAGES)
def test_every_view_renders_with_navigation_and_the_simulated_source(world: ApiWorld, path: str) -> None:
    answer = Browser(world).get(f"/ui/{path}")
    assert answer.status_code == HTTPStatus.OK
    assert 'aria-current="page"' in answer.text
    assert answer.text.count("Simulated adapter") == 1
    assert f"DMS Manager v{__version__}</span>" in answer.text
    assert re.search(r'\(<span class="app-footer-build">#[^<]+</span>\)', answer.text)
    assert 'href="https://github.com/Gill-Bates/dms-manager"' in answer.text
    assert answer.text.index('class="app-topbar"') < answer.text.index("Simulated adapter") < answer.text.index("<main")
    for label in ("Domains", "Mailboxes", "Aliases", "Anti-Spam", "Mail queue", "Logs", "System", "Administration"):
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
    triggers = json.loads(answer.headers["HX-Trigger"])
    assert triggers["pending-changed"] is True
    assert triggers["dms-toast"]["kind"] == "success"
    assert "Pending changes: 3" in browser.get("/ui/fragments/pending-changes").text
    assert ">Staged</span>" in browser.get("/ui/domains").text
    assert world.adapter.state.mailboxes.keys() == {"anna@example.org", "bert@example.org"}


def test_domain_creation_stages_postmaster_once_and_rolls_back_on_a_weak_password(world: ApiWorld) -> None:
    browser = Browser(world)
    weak = browser.post("/ui/domains/add", domain="fresh.example.org", password=CREDENTIAL[:3])
    assert weak.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Pending changes: 0" in browser.get("/ui/fragments/pending-changes").text
    answer = browser.post("/ui/domains/add", domain="fresh.example.org", password=CREDENTIAL)
    assert "mailbox postmaster@fresh.example.org" in json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"]
    assert "Pending changes: 1" in browser.get("/ui/fragments/pending-changes").text
    again = browser.post("/ui/domains/add", domain="fresh.example.org", password=CREDENTIAL)
    assert again.status_code == HTTPStatus.OK
    assert "Pending changes: 1" in browser.get("/ui/fragments/pending-changes").text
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
        # One input group: input, Copy, Show/Hide, Generate, then the requirements panel.
        group = body[body.index('class="ui-input-group pw-group"') :]
        order = [
            group.index(marker)
            for marker in (
                'id="domain-postmaster-password"',
                "data-password-copy=",
                "data-password-toggle=",
                "data-password-generate=",
                "data-password-requirements",
            )
        ]
        assert order == sorted(order)
        assert 'autocomplete="new-password"' in group
        assert f'data-min-length="{PasswordPolicy.min_length}"' in group


def test_no_template_renders_a_password_input_outside_the_password_macro() -> None:
    templates = Path(__file__).parents[2] / "app" / "templates"
    offenders = [
        str(path.relative_to(templates))
        for path in sorted(templates.rglob("*.html"))
        if re.search(r'type="password"|input_type="password"', path.read_text(encoding="utf-8"))
    ]
    assert offenders == ["components/ui.html"]


def test_staging_errors_are_shown_as_fragment_notice(world: ApiWorld) -> None:
    answer = Browser(world).post("/ui/domains/add", domain="not a domain")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert answer.headers["X-UI-Fragment"] == "1"
    assert 'role="alert"' in answer.text
    assert "HX-Trigger" not in answer.headers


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
    assert "Removal" in accepted.text and ">Staged</span>" in accepted.text


def test_mailbox_creation_never_shows_the_password(world: ApiWorld) -> None:
    browser = Browser(world)
    marker = "S3cret-value-for-test-1"
    answer = browser.post("/ui/mailboxes/create", address="carl@example.org", password=marker, quota_mib="5")
    assert answer.status_code == HTTPStatus.OK
    assert marker not in answer.text
    assert marker not in browser.get("/ui/mailboxes").text
    assert ">Staged</span>" in browser.get("/ui/mailboxes").text


def test_controls_without_permission_are_not_rendered_and_actions_are_refused(world: ApiWorld) -> None:
    viewer = Browser(world, "viewer")
    page = viewer.get("/ui/mailboxes").text
    assert "Create mailbox" not in page
    assert "remove-mailbox-dialog" not in page
    refused = viewer.post("/ui/mailboxes/create", address="x@example.org", password=CREDENTIAL)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert json.loads(refused.headers["HX-Trigger"])["dms-toast"]["title"] == "Not authorized"
    assert "Not authorized" not in refused.text
    assert "DNS check" not in viewer.get("/ui/domains").text
    assert "Create user" not in viewer.get("/ui/administration").text


def test_aliases_are_staged_and_an_empty_target_list_is_refused(world: ApiWorld) -> None:
    browser = Browser(world)
    staged = browser.post(
        "/ui/aliases/set", source="info@example.org", kind="address", targets="anna@example.org, bert@example.org"
    )
    assert staged.status_code == HTTPStatus.OK
    assert "staged" in json.loads(staged.headers["HX-Trigger"])["dms-toast"]["text"]
    refused = browser.post("/ui/aliases/set", source="x@example.org", kind="address", targets="  ")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_antispam_states_when_rspamd_is_disabled(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "inactive"
    world.refresh()
    page = Browser(world).get("/ui/antispam").text
    assert "unavailable: Rspamd is disabled" in page
    assert 'id="stats-title"' not in page


@pytest.mark.parametrize("path", ["/ui/antispam", "/ui/system/mail-server"])
def test_settings_pages_read_the_running_values_once_while_the_measurement_is_fresh(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    reads: list[str] = []
    run_operation = world.adapter.run_operation

    def counting(call: Any) -> Any:
        reads.append(call.operation)
        return run_operation(call)

    monkeypatch.setattr(world.adapter, "run_operation", counting)
    browser = Browser(world)
    assert browser.get(path).status_code == HTTPStatus.OK
    first = reads.count("read-running-settings")
    assert browser.get(path).status_code == HTTPStatus.OK
    assert first == 1
    assert reads.count("read-running-settings") == first


def test_the_antispam_chart_asks_only_for_ranges_the_timeseries_api_serves(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    page = browser.get("/ui/antispam").text
    chart = re.search(r'<div class="tile-chart"[^>]*data-chart-tile="antispam-statistics"[^>]*>', page)
    assert chart is not None
    range_ = re.search(r'data-chart-range="([^"]+)"', chart.group(0))
    metrics = re.search(r'data-chart-metrics="([^"]+)"', chart.group(0))
    assert range_ is not None and metrics is not None
    for metric in metrics.group(1).split(","):
        answer = browser.get(f"/api/v1/metrics/timeseries?metric={metric}&range={range_.group(1)}")
        assert answer.status_code == HTTPStatus.OK, (metric, range_.group(1), answer.text)


def test_antispam_lists_unsupported_functions_with_reason(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    page = Browser(world).get("/ui/antispam").text
    assert 'id="antispam-rules-tab"' in page
    assert 'id="antispam-rules-pane"' in page
    rules = re.search(r'<section[^>]*id="antispam-rules-pane".*?</section>\s*(?=</div>)', page, re.DOTALL)
    assert rules is not None
    panel = rules.group(0)
    assert panel.count("unsupported-panel") == EXPECTED_UNSUPPORTED_RULE_PANELS
    assert 'aria-label="Allow lists, block lists and scores"' in panel
    assert 'aria-label="Manual training"' in panel
    assert "Manual training is not supported until it is verified" in panel
    assert "Capability spam_rules is unavailable" in panel
    assert panel.count("ui-status-neutral") == EXPECTED_UNSUPPORTED_RULE_PANELS
    assert "Not supported" in panel
    assert "unsupported-panel" not in page.replace(panel, "")


def _verified_spam_world(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    for capability in (Capability.SPAM_RULES, Capability.SPAM_TRAINING):
        world.adapter.set_capability(capability, Availability.AVAILABLE)
    world.refresh()


def _toast(answer: Any) -> str:
    return json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"]


def test_the_lists_are_edited_through_the_application_and_shown_with_their_loaded_state(world: ApiWorld) -> None:
    _verified_spam_world(world)
    browser = Browser(world)
    added = browser.post("/ui/antispam/rules/add", list="block", kind="sender", value=" Spammer@Bad.Test ")
    assert added.status_code == HTTPStatus.OK
    assert "Added spammer@bad.test to the block list." in _toast(added)
    added = browser.post("/ui/antispam/rules/add", list="allow", kind="ip", value="192.0.2.0/24")
    assert added.status_code == HTTPStatus.OK
    table = re.search(
        r'<table class="ui-table" id="antispam-rules-table">.*?</table>', browser.get("/ui/antispam").text, re.DOTALL
    )
    assert table is not None
    assert "spammer@bad.test" in table.group(0)
    assert "192.0.2.0/24" in table.group(0)
    assert "<td>Yes</td>" in table.group(0)
    removed = browser.post("/ui/antispam/rules/remove", remove="block|sender|spammer@bad.test")
    assert removed.status_code == HTTPStatus.OK
    assert "spammer@bad.test" not in browser.get("/ui/antispam").text
    scored = browser.post("/ui/antispam/rules/scores", allow_score="-20", block_score="12.5")
    assert scored.status_code == HTTPStatus.OK
    assert (world.adapter.state.spam_rules["allow"].score, world.adapter.state.spam_rules["block"].score) == (
        -20.0,
        12.5,
    )


@pytest.mark.parametrize(
    ("action", "fields"),
    [
        ("add", {"list": "allow", "kind": "ip", "value": "192.0.2.5/24"}),
        ("add", {"list": "other", "kind": "sender", "value": "a@b.test"}),
        ("remove", {}),
        ("scores", {"allow_score": "-99", "block_score": "1"}),
        ("scores", {"allow_score": "x", "block_score": "1"}),
    ],
)
def test_a_refused_list_form_names_the_reason_and_changes_nothing(
    world: ApiWorld, action: str, fields: dict[str, str]
) -> None:
    _verified_spam_world(world)
    executed = list(world.adapter.executed)
    answer = Browser(world).post(f"/ui/antispam/rules/{action}", **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert 'class="ui-notification ui-notification-error"' in answer.text
    assert [name for name in world.adapter.executed[len(executed) :] if name == "set-spam-rules"] == []


def test_only_an_administrator_gets_the_list_forms_and_an_operator_is_refused(world: ApiWorld) -> None:
    _verified_spam_world(world)
    operator = Browser(world, "operator")
    page = operator.get("/ui/antispam").text
    assert 'id="antispam-rules-table"' in page
    assert "antispam-rules-add" not in page
    refused = operator.post("/ui/antispam/rules/add", list="allow", kind="domain", value="x.test")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "not authorized" in _toast(refused).lower() or "permission" in _toast(refused).lower()


def test_training_is_offered_only_when_verified_and_never_echoes_the_message(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    page = Browser(world).get("/ui/antispam").text
    assert 'id="antispam-training"' not in page
    assert 'aria-label="Manual training"' in page
    _verified_spam_world(world)
    operator = Browser(world, "operator")
    assert 'id="antispam-training"' in operator.get("/ui/antispam").text
    answer = operator.post("/ui/antispam/training", message="From: secret@example.org\n\nsecret-body", verdict="ham")
    assert answer.status_code == HTTPStatus.OK
    assert "learned as ham" in _toast(answer)
    assert world.adapter.state.trained["ham"] == 1
    assert "secret-body" not in answer.text
    assert "secret" not in Browser(world).get("/ui/changes").text


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"message": "  ", "verdict": "spam"}, "Paste one complete message"),
        ({"message": "Subject: x", "verdict": "maybe"}, "Choose spam or ham"),
        ({"message": "x" * 262145, "verdict": "spam"}, "larger than 256 KiB"),
    ],
)
def test_a_refused_training_keeps_the_message_and_trains_nothing(
    world: ApiWorld, fields: dict[str, str], reason: str
) -> None:
    _verified_spam_world(world)
    answer = Browser(world).post("/ui/antispam/training", **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert reason in answer.text
    assert world.adapter.state.trained == {"spam": 0, "ham": 0}


def test_an_unverified_list_or_training_change_is_refused_without_execution(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    executed = list(world.adapter.executed)
    browser = Browser(world)
    lists = browser.post("/ui/antispam/rules/add", list="allow", kind="domain", value="x.test")
    training = browser.post("/ui/antispam/training", message="Subject: x", verdict="spam")
    assert lists.status_code == training.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "set-spam-rules" not in world.adapter.executed[len(executed) :]
    assert "train-spam" not in world.adapter.executed[len(executed) :]


def test_antispam_rules_tab_is_absent_when_rspamd_is_disabled(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "inactive"
    world.refresh()
    page = Browser(world).get("/ui/antispam").text
    assert "antispam-rules" not in page
    assert 'aria-label="Manual training"' not in page


def test_antispam_setting_is_staged_with_the_learning_warning(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    assert "shared learning database" in browser.get("/ui/antispam").text
    answer = browser.post("/ui/antispam/settings", key="spam.greylisting.enabled", value="true")
    assert answer.status_code == HTTPStatus.OK
    title = re.search(r'<h2 id="spam-greylisting-enabled-title">(.*?)</h2>', answer.text, re.DOTALL)
    assert title is not None and "<span>Staged</span>" in title.group(1)
    assert re.search(r'id="spam-greylisting-enabled-value"[^>]* checked', answer.text)
    assert "Staged value" not in answer.text and "Last approved" not in answer.text
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert toast["kind"] == "success"
    assert toast["text"] == "Setting spam.greylisting.enabled change staged."
    assert "remains unchanged until apply" not in answer.text


def _queue_page(world: ApiWorld) -> str:
    answer = Browser(world).get("/ui/queue")
    assert answer.status_code == HTTPStatus.OK
    return answer.text


def _figures(html: str) -> dict[str, str]:
    found = re.findall(r'data-queue-figure="(\w+)".*?data-queue-value>\s*(?:<span[^>]*>)?([^<]+)', html, re.DOTALL)
    return {name: value.strip() for name, value in found}


def test_queue_page_shows_the_counts_with_descriptions(world: ApiWorld) -> None:
    world.adapter.state.queue = (7, 4, 2, 1)
    html = _queue_page(world)
    assert 'data-queue-state="known"' in html
    assert _figures(html) == {"total": "7", "deferred": "4", "active": "2", "hold": "1"}
    assert "data-queue-summary" not in html
    assert "data-queue-measured" not in html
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
    assert set(_figures(html).values()) == {"n/a"}
    assert 'aria-describedby="queue-state-badge"' in html
    assert "No successful measurement yet." not in html
    badge = html[html.index('id="queue-state-badge"') :].split("</p>")[0]
    assert "<span>Unknown</span>" in badge
    assert "The mail queue socket could not be reached." in badge
    assert "Mail server not connected" not in html


def test_queue_page_shows_unsupported_without_counts(world: ApiWorld) -> None:
    world.adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
    html = _queue_page(world)
    assert 'data-queue-state="unsupported"' in html
    assert set(_figures(html).values()) == {"n/a"}


ANTISPAM_AREAS = ("filtering", "learning", "postscreen")
NOT_CONNECTED_CASES = {
    "not_connected": (
        ReadinessFacts(adapter_selected=True, dms_reachable=False, version_confirmed=True),
        "Mail server not connected",
        "Unavailable",
    ),
    "version_checking": (
        ReadinessFacts(adapter_selected=True, version_confirmed=False, version_lock="checking"),
        "Mail server version not confirmed",
        "Analyzing",
    ),
    "version_not_confirmed": (
        ReadinessFacts(adapter_selected=True, version_confirmed=False, version_lock="behavior_mismatch"),
        "Mail server version not confirmed",
        "Unknown",
    ),
    "no_adapter": (ReadinessFacts(adapter_selected=False), "No adapter for this mail server", "Failed"),
}


def _without_connection(world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str) -> tuple[str, str, str]:
    facts, title, badge = NOT_CONNECTED_CASES[case]
    signal = connection(facts)
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    return signal.reason, title, badge


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_queue_page_shows_the_shared_notice_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    html = _queue_page(world)
    body = html[html.index("data-queue-page") :].split("</main>")[0]
    notice = body[body.index('id="queue-connection-notice"') :].split("</dl>")[0]
    assert f'aria-label="{title}"' in notice
    assert f"<span>{badge}</span>" in notice
    assert reason in notice
    assert 'href="/ui/system?tab=services"' in notice
    assert set(_figures(html).values()) == {"n/a"}
    assert body.count('aria-describedby="queue-connection-notice"') == len(_figures(html))
    assert f'data-queue-state="{case}"' in body
    for word in ("Not supported", "Unsupported", "queue-state-badge", "data-queue-badge"):
        assert word not in body


def test_queue_page_keeps_the_setup_call_to_action_off_the_notice(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    signal = connection(ReadinessFacts(setup_offered=True, adapter_selected=True, dms_reachable=False))
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    page = _queue_page(world)
    assert "Start setup" not in page
    assert signal.next_step not in page


def test_queue_page_does_not_read_the_queue_without_a_connection(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_connection(world, monkeypatch, "not_connected")

    def fail(_actor: object) -> None:
        pytest.fail("the queue must not be read while the DMS is not connected")

    monkeypatch.setattr(world.services.views, "queue_status", fail)
    assert "Mail server not connected" in _queue_page(world)


def test_queue_page_fragment_shows_the_notice_and_recovers_with_the_connection(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    with monkeypatch.context() as patch:
        signal = connection(NOT_CONNECTED_CASES["not_connected"][0])
        patch.setattr(world.services, "dms_connection", lambda: signal)
        assert "Mail server not connected" in browser.get("/ui/queue", **{"HX-Request": "true"}).text
    recovered = browser.get("/ui/queue", **{"HX-Request": "true"}).text
    assert 'data-queue-state="zero"' in recovered
    assert "Mail server not connected" not in recovered


def test_queue_page_marks_old_counts_as_stale(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    old = datetime.now(UTC) - timedelta(minutes=10)
    reading = QueueReading(
        state=QueueReadingState.KNOWN, reason=None, measured_at=old, total=3, deferred=3, active=0, hold=0
    )
    monkeypatch.setattr(world.services.views, "_read_queue", lambda _actor: reading)
    html = _queue_page(world)
    assert 'data-queue-state="stale"' in html
    assert 'data-queue-stale="true"' in html
    assert _figures(html)["total"] == "3"
    assert "<span>Unknown</span>" in html
    assert old.strftime("%Y-%m-%dT%H:%M") not in html


def test_queue_page_refreshes_politely_and_offers_no_write_action(world: ApiWorld) -> None:
    world.adapter.state.queue = (2, 2, 0, 0)
    browser = Browser(world)
    html = browser.get("/ui/queue").text
    assert 'hx-trigger="dms-queue-changed from:body, dms-live-sync from:body"' in html
    assert "every " not in html[html.index('id="queue-live"') :].split(">", 1)[0]
    assert 'role="status" aria-live="polite"' in html
    queue_part = html[html.index("data-queue-page") :]
    assert "<form" not in queue_part.split("</main>")[0]
    for word in ("Delete", "Retry", "Release", 'type="checkbox"', "queue/delete"):
        assert word not in queue_part.split("</main>")[0]
    assert browser.post("/ui/queue/delete", entry=["AB12"]).status_code in (
        HTTPStatus.NOT_FOUND,
        HTTPStatus.METHOD_NOT_ALLOWED,
    )


def test_queue_read_error_keeps_a_live_container_for_recovery(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    browser = Browser(world)
    original = world.services.views.queue_status
    reads = 0

    def fail_once(actor):
        nonlocal reads
        reads += 1
        if reads == 1:
            raise DmsUnavailableError("timeout", "The queue read timed out.")
        return original(actor)

    monkeypatch.setattr(world.services.views, "queue_status", fail_once)
    initial = browser.get("/ui/queue").text
    assert "The queue read timed out." in initial
    assert "<span>Unknown</span>" in initial
    assert "Mail server not connected" not in initial
    assert 'id="queue-live"' in initial
    assert 'hx-trigger="dms-queue-changed from:body, dms-live-sync from:body"' in initial
    recovered = browser.get("/ui/queue", **{"HX-Request": "true", "HX-Target": "queue-live"}).text
    assert 'data-queue-state="zero"' in recovered


def test_brand_link_leads_to_the_start_page_it_names(world: ApiWorld) -> None:
    text = Browser(world).get("/ui/dashboard").text
    brand = re.search(r'<a class="app-brand" href="([^"]+)"', text)
    assert brand is not None and brand.group(1) == "/ui/dashboard"


def _service_row(page: str, name: str) -> str:
    match = re.search(rf'<tr>\s*<th scope="row"[^>]*>{name}\b.*?</tr>', page, re.DOTALL)
    assert match is not None, name
    return re.sub(r"\s+", " ", match.group(0))


def test_system_page_sections_sit_in_one_tile_grid_in_reading_order(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/system").text
    grid = page.split('<div class="tile-grid">', 1)[1].split("\n  </div>\n</div>", 1)[0]
    sections = re.findall(r"<section class=\"panel[^>]*>\s*<h2[^>]*>([^<]+)", grid)
    assert [re.sub(r"\s+", " ", title).strip() for title in sections] == [
        "Versions and compatibility",
        "Service health",
        "Resources",
        "Backup coverage",
    ]
    assert page.count('class="tile-grid"') == 1
    assert grid.count('class="table-wrap"') == grid.count("<table")


def _service_cells(page: str, name: str) -> list[str]:
    return [re.sub(r"\s+", " ", cell) for cell in re.findall(r"<td\b.*?</td>", _service_row(page, name), re.DOTALL)]


def _badge_words(cell: str) -> list[str]:
    return re.findall(
        r'class="ui-status [^"]*">(?:<span class="material-icons[^>]*>[^<]*</span>)?<span>([^<]+)</span>', cell
    )


def _services_table(page: str) -> str:
    return page.split("<tbody>", 1)[1].split("</tbody>", 1)[0]


def test_services_page_shows_every_switch_with_access_and_reason_and_no_preview_text(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/system?tab=services").text
    assert "not connected to a real DMS container" not in page
    assert ">Preview<" not in page
    rspamd = _service_row(page, "rspamd")
    assert "Spam filter" not in rspamd and "Desired state" not in rspamd
    assert rspamd.count("Fixed by the setup") == 1
    assert "The setup fixes this service" in rspamd
    assert "Value source" not in page and "Set to the default" not in page
    assert "Not supported" in _service_row(page, "fail2ban")
    assert "does not grant the container" in _service_row(page, "fail2ban")
    assert "Changeable" in _service_row(page, "clamav")
    assert "IMAP stays active" in _service_row(page, "imap")


def test_services_page_lists_smtp_and_submission_and_keeps_the_switch_details_out_of_the_main_columns(
    world: ApiWorld,
) -> None:
    world.adapter.state.operational.update({"smtp": "active", "submission": "inactive"})
    page = Browser(world).get("/ui/system?tab=services").text
    headers = re.findall(r'<th scope="col"[^>]*>(.*?)</th>', page, re.DOTALL)
    assert [re.sub(r"<[^>]+>|\s+", "", header) for header in headers] == [
        "Service",
        "Running",
        "Lastcheck",
        "Details",
        "Switch",
    ]
    assert _badge_words(_service_cells(page, "smtp")[0]) == ["Active"]
    assert _badge_words(_service_cells(page, "submission")[0]) == ["Inactive"]
    for name, details in (("smtp", 0), ("submission", 1)):
        cells = _service_cells(page, name)
        assert len(cells) == len(headers) - 1
        # Details open only for a service that is not running or unknown; a healthy row has none.
        assert len(re.findall(r'<details class="ui-disclosure">', _service_row(page, name))) == details
        assert not re.search(r"Written|Default|Access", "".join(cells[:2]))


def test_services_page_counts_active_inactive_and_unknown_rows(world: ApiWorld) -> None:
    world.adapter.state.operational.update({"smtp": "active", "submission": "active", "imap": "inactive"})
    page = Browser(world).get("/ui/system?tab=services").text
    rows = re.findall(r"<tr>.*?</tr>", _services_table(page), re.DOTALL)
    words = [_badge_words(re.findall(r"<td\b.*?</td>", row, re.DOTALL)[0])[0] for row in rows]
    counts = dict(re.findall(r'<span data-count="(\w+)">(\d+)</span>', page))
    assert counts == {state: str(words.count(state.capitalize())) for state in ("active", "inactive", "unknown")}
    assert counts["active"] == "2" and counts["inactive"] == "1"


def test_services_page_reports_the_written_state_without_assuming_defaults(world: ApiWorld) -> None:
    world.adapter.state.start_values["ENABLE_CLAMAV"] = "1"
    world.adapter.state.wizard_files.pop("ENABLE_RSPAMD", None)
    page = Browser(world).get("/ui/system?tab=services").text
    clamav = _service_row(page, "clamav")
    assert "Enabled" in clamav and "Changed from the default" not in clamav
    rspamd = _service_row(page, "rspamd")
    assert "Fixed by the setup" in rspamd and "Unknown" in rspamd
    postgrey = _service_row(page, "postgrey")
    assert "Not set" in postgrey and "The default applies." in postgrey


def test_services_page_shows_a_badge_only_in_the_running_column(world: ApiWorld) -> None:
    world.adapter.state.start_values["ENABLE_CLAMAV"] = "1"
    page = Browser(world).get("/ui/system?tab=services").text
    rows = re.findall(r"<tr>.*?</tr>", _services_table(page), re.DOTALL)
    assert rows
    for row in rows:
        cells = re.findall(r"<td\b.*?</td>", row, re.DOTALL)
        assert len(_badge_words(cells[0])) == 1, re.sub(r"\s+", " ", cells[0])
        assert not _badge_words(cells[1]), re.sub(r"\s+", " ", cells[1])
        assert _badge_words(cells[0])[0] in {"Active", "Inactive", "Unknown", "Analyzing"}
    assert 'ui-status-success"><span>Enabled' in _service_row(page, "clamav").replace("\n", "")


def test_services_page_shows_a_stale_active_check_as_unknown_with_its_cause(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    fresh = _service_cells(Browser(world).get("/ui/system?tab=services").text, "rspamd")
    assert _badge_words(fresh[0]) == ["Active"] and "<time " in fresh[1]
    world.adapter.state.service_checked_at = datetime.now(UTC) - SERVICE_STATUS_MAX_AGE - timedelta(seconds=1)
    page = Browser(world).get("/ui/system?tab=services").text
    cells = _service_cells(page, "rspamd")
    assert _badge_words(cells[0]) == ["Unknown"] and "Active" not in cells[0]
    assert "older than 2 minutes" in cells[2] and "<time " in cells[1]


def _report_services(world: ApiWorld, monkeypatch: pytest.MonkeyPatch, **updates: dict[str, object]) -> None:
    """Make the adapter report the given fields for the named services, as a probe result would."""
    original = world.adapter.run_operation

    def run(call):
        result = original(call)
        if call.operation != "read-service-status":
            return result
        data = [item.model_copy(update=updates.get(item.service, {})) for item in result.data]
        return result.model_copy(update={"data": data})

    monkeypatch.setattr(world.adapter, "run_operation", run)


def test_services_page_never_shows_the_old_value_after_a_failed_service_check(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    failed = {"state": "unknown", "observation": ServiceObservation.UNAVAILABLE, "detail": "The probe failed"}
    _report_services(world, monkeypatch, rspamd=failed)
    cells = _service_cells(Browser(world).get("/ui/system?tab=services").text, "rspamd")
    assert _badge_words(cells[0]) == ["Unknown"] and "Active" not in cells[0]
    assert "Unavailable. The probe failed." in cells[2]


def test_services_page_shows_analyzing_while_the_first_check_runs_without_polling(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = {"state": "unknown", "observation": ServiceObservation.UNAVAILABLE, "detail": "Not checked yet"}
    _report_services(world, monkeypatch, smtp=pending, rspamd=pending)
    monkeypatch.setattr(DmsViewService, "_first_check_pending", lambda _self: True)
    page = Browser(world).get("/ui/system?tab=services").text
    assert _badge_words(_service_cells(page, "smtp")[0]) == ["Analyzing"]
    assert _badge_words(_service_cells(page, "submission")[0]) != ["Analyzing"]
    assert "data-pending-refresh" not in page and "data-pending-page" not in page


def test_services_page_shows_every_row_as_unknown_with_the_reason_when_the_read_fails(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.adapter.state.operational["rspamd"] = "active"

    def fail(*_args, **_kwargs):
        raise DmsUnavailableError("timeout", "The service check timed out.")

    monkeypatch.setattr(world.services.views, "_run_read", fail)
    page = Browser(world).get("/ui/system?tab=services").text
    rows = re.findall(r"<tr>.*?</tr>", _services_table(page), re.DOTALL)
    assert rows
    for row in rows:
        assert _badge_words(re.findall(r"<td\b.*?</td>", row, re.DOTALL)[0]) == ["Unknown"]
    assert "The service check failed: The service check timed out." in _service_cells(page, "rspamd")[2]


def test_services_page_shows_a_service_without_a_check_as_not_observable_in_plain_text(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _report_services(world, monkeypatch, clamav={"state": "unknown", "observation": ServiceObservation.NOT_OBSERVABLE})
    cells = _service_cells(Browser(world).get("/ui/system?tab=services").text, "clamav")
    assert _badge_words(cells[0]) == ["Unknown"]
    assert "n/a" in cells[1] and "Not checked" not in cells[1]
    assert "ui-status" not in cells[1] and "<time" not in cells[1]
    assert "Not observable." in cells[2]


def test_services_page_reloads_its_table_on_the_live_event_and_has_no_pending_polling(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/system?tab=services").text
    region = page[page.index('id="services-running"') :][:400]
    assert 'hx-trigger="dms-services-updated from:body, dms-live-sync from:body"' in region
    assert 'hx-select="#services-running-inner > *"' in region and 'hx-sync="this:replace"' in region
    assert "data-pending-refresh" not in page and 'hx-trigger="load delay' not in page


def test_services_page_keeps_the_live_region_when_the_profile_cannot_be_read(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_actor):
        raise DmsUnavailableError("timeout", "The profile read timed out.")

    browser = Browser(world)
    browser.get("/ui/system?tab=services")
    monkeypatch.setattr(world.app.state.mail_server.service_profile, "profile", fail)
    page = browser.get("/ui/system?tab=services").text
    assert 'id="services-running"' in page and "dms-services-updated from:body" in page


def test_services_page_offers_a_switch_only_for_changeable_services_and_names_the_reason_otherwise(
    world: ApiWorld,
) -> None:
    page = Browser(world).get("/ui/system?tab=services").text
    assert "Change on Anti-Spam" not in page
    for name, label in (
        ("clamav", "ClamAV"),
        ("postgrey", "Postgrey"),
        ("pop3", "POP3"),
        ("managesieve", "ManageSieve"),
    ):
        row = _service_row(page, name)
        assert 'hx-post="/ui/system/services"' in row and f'name="services.{name}.enabled" value="true"' in row
        assert "data-request-notice" in row
        assert f"Enable {label}" in row
    for name in ("rspamd", "imap", "fail2ban", "smtp", "submission"):
        row = _service_row(page, name)
        assert 'role="switch"' not in row and "<form" not in row
        assert "Not switchable in this version." in row
    assert "stays" in _service_row(page, "imap") or "Fixed by the setup." in _service_row(page, "imap")
    assert "Not supported" in _service_row(page, "fail2ban")
    assert "No runtime handler for this service yet." in _service_row(page, "smtp")
    viewer = Browser(world, "viewer").get("/ui/system?tab=services").text
    assert 'role="switch"' not in viewer and "Your role cannot stage changes." in _service_row(viewer, "clamav")


def test_antispam_filtering_tab_offers_no_service_switches(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    page = Browser(world).get("/ui/antispam").text
    forms = re.findall(r"<form\b[^>]*>.*?</form>", page, re.DOTALL)
    assert [re.search(r'aria-label="([^"]+)"', form).group(1) for form in forms if "/ui/antispam/" in form] == [
        "Filtering settings",
        "Learning settings",
        "Postscreen settings",
    ]
    filtering = next(form for form in forms if 'aria-label="Filtering settings"' in form)
    assert 'hx-post="/ui/antispam/filtering"' in filtering and filtering.count("Stage changes") == 1
    assert 'name="spam.greylisting.enabled" value="true"' in filtering
    # The observed Postgrey state and its link are the only mention of a service switched elsewhere.
    rest = re.sub(r"<p[^>]*data-service-state=.*?</p>", "", page, flags=re.DOTALL)
    assert "services." not in page and "ClamAV" not in rest and "Postgrey" not in rest
    tile = re.search(
        r'<section class="panel" aria-labelledby="spam-greylisting-enabled-title">.*?</section>', page, re.DOTALL
    )
    assert tile is not None and len(re.findall(r">Greylisting\b", tile.group(0))) == 1
    assert tile.group(0).index("<h2") < tile.group(0).index('role="switch"') < tile.group(0).index("text-muted")
    assert re.search(r'<span class="u-visually-hidden">Enable [^<]*</span>', tile.group(0))


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_antispam_shows_the_shared_notice_and_disables_every_stage_control_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = Browser(world).get("/ui/antispam").text
    notice = re.search(r'<div id="antispam-connection-notice">.*?</section>', page, re.DOTALL)
    assert notice is not None
    assert f'aria-label="{title}"' in notice.group(0) and badge.capitalize() in notice.group(0)
    assert reason in notice.group(0)
    assert page.count(reason) == 1
    for word in ("Not supported", "Unsupported", "Service status", 'id="antispam-rules-tab"', "Rspamd is disabled"):
        assert word not in page
    forms = re.findall(r"<form\b[^>]*>.*?</form>", page, re.DOTALL)
    area_forms = [form for form in forms if "/ui/antispam/" in form]
    assert len(area_forms) == len(ANTISPAM_AREAS)
    for form in area_forms:
        button = re.search(r"<button[^>]*>[^<]*(?:<[^>]*>[^<]*)*?Stage changes", form)
        assert button is not None and " disabled" in button.group(0)
        assert 'aria-describedby="antispam-connection-notice"' in button.group(0)
        assert "disabled" in re.search(r"<input[^>]*role=\"switch\"[^>]*>", form).group(0)
    viewer = Browser(world, "viewer").get("/ui/antispam").text
    assert "Stage changes" not in viewer and reason in viewer


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_antispam_posts_are_refused_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    _without_connection(world, monkeypatch, case)
    browser = Browser(world)
    posts = (
        ("/ui/antispam/settings", {"key": "spam.greylisting.enabled", "value": "true"}),
        ("/ui/system/services", {"services.clamav.enabled": "true"}),
        ("/ui/antispam/filtering", {"spam.greylisting.enabled": "true"}),
        ("/ui/antispam/learning", {"spam.learning.auto.enabled": "false"}),
    )
    for url, fields in posts:
        answer = browser.post(url, **fields)
        toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
        assert toast["kind"] == "error", url
        assert toast["text"] == f"{world.services.dms_connection().reason} Nothing was staged.", url
    assert _staged_keys(world) == []


NOT_CONNECTED_ROUTES = (
    "/ui/queue",
    "/ui/logs",
    "/ui/domains",
    "/ui/mailboxes",
    "/ui/mailboxes/new",
    "/ui/aliases",
    "/ui/aliases/new",
    "/ui/antispam",
    "/ui/system/mail-server",
    "/ui/changes",
    "/ui/dashboard",
    "/ui/system",
    "/ui/system?tab=services",
)
# System → Services is the next-step target itself, so its notice carries no link to it.
SELF_LINKED_ROUTES = frozenset({"/ui/system?tab=services"})


@pytest.mark.parametrize("route", NOT_CONNECTED_ROUTES)
@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_every_data_page_gives_the_same_answer_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, route: str, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = html.unescape(Browser(world).get(route).text)
    notices = page.count(f'aria-label="{title}"')
    assert notices >= 1
    assert page.count(f"<span>{badge}</span>") >= notices
    assert page.count(reason) == notices
    next_step = f'href="/ui/system?tab=services">{connection(NOT_CONNECTED_CASES[case][0]).next_step}</a>'
    assert (next_step in page) is (route not in SELF_LINKED_ROUTES)
    assert "Not supported" not in page


_MIXED_STATE_WORDS = ("Detection in progress", "DMS version unknown", "Not checked", "Verified", "Enabled", "Supported")
_SYSTEM_ROWS = ("DMS version", "Compatibility", "Configuration writes")


def _system_states(page: str) -> dict[str, list[str]]:
    versions = page.split('aria-labelledby="version-title"', 1)[1].split("</section>", 1)[0]
    return {
        label: _badge_words(re.sub(r"\s+", " ", cell))
        for label, cell in re.findall(r'<th scope="row">([^<]+)</th><td>(.*?)</td>', versions, re.DOTALL)
        if label in _SYSTEM_ROWS
    }


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_system_page_rows_follow_the_one_connection_state_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = html.unescape(Browser(world).get("/ui/system").text)
    assert page.count(f'aria-label="{title}"') == 1 and page.count(reason) == 1
    assert _system_states(page) == {label: [badge] for label in _SYSTEM_ROWS}
    health = page.split('aria-labelledby="health-title"', 1)[1].split("</section>", 1)[0]
    assert _badge_words(re.sub(r"\s+", " ", health)) == [badge]
    assert 'id="system-service-states"' not in page and "data-pending-refresh" not in health
    visible = re.sub(r"<[^>]+>", " ", page)
    assert not any(word in visible for word in _MIXED_STATE_WORDS)
    assert "Backup coverage" in page and "Resources" in page


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_services_page_shows_the_notice_and_no_rows_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = html.unescape(Browser(world).get("/ui/system?tab=services").text)
    region = page[page.index('id="services-running"') :]
    assert region.count(f'aria-label="{title}"') == 1 and region.count(reason) == 1
    assert f"<span>{badge}</span>" in region
    assert "<table" not in region and "data-services-summary" not in region
    assert 'hx-trigger="dms-services-updated from:body, dms-live-sync from:body"' in region


def test_services_page_keeps_the_setup_call_to_action_off_the_notice(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    signal = connection(replace(NOT_CONNECTED_CASES["not_connected"][0], setup_offered=True))
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    page = Browser(world).get("/ui/system?tab=services").text
    assert signal.next_step not in page
    assert "Start setup" not in page


def test_system_and_services_pages_show_a_read_failure_with_a_confirmed_version_as_unknown_without_notice(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args, **_kwargs):
        raise DmsUnavailableError("timeout", "The service check timed out.")

    monkeypatch.setattr(world.services.views, "_run_read", fail)
    system = Browser(world).get("/ui/system").text
    assert "system-connection-notice" not in system and "Mail server not connected" not in system
    health = system.split('aria-labelledby="health-title"', 1)[1].split("</section>", 1)[0]
    assert "<span>Unknown</span>" in health and "Unavailable" not in health


def test_services_rows_carry_a_stable_anchor_per_service(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/system?tab=services").text
    for name in ("smtp", "submission", "imap", "rspamd", "clamav"):
        assert page.count(f'id="service-{name}"') == 1
        assert f'id="service-{name}"' in _service_row(page, name)


def test_system_page_shows_compatibility_and_writes_as_analyzing_while_detection_is_pending(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(world.services.detector), "pending", property(lambda _self: True))
    page = Browser(world).get("/ui/system").text
    versions = page.split('aria-labelledby="version-title"', 1)[1].split("</section>", 1)[0]
    rows = dict(re.findall(r'<th scope="row">([^<]+)</th><td>(.*?)</td>', versions, re.DOTALL))
    for label in _SYSTEM_ROWS:
        assert _badge_words(re.sub(r"\s+", " ", rows[label]))[0] == "Analyzing", label
        assert "data-pending-page" in rows[label], label
    assert "Detection in progress" not in page


def test_antispam_with_a_connected_dms_shows_no_notice_and_keeps_its_stage_controls(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/antispam").text
    assert "antispam-connection-notice" not in page
    assert "Stage changes" in page


def test_service_switches_stay_available_while_rspamd_is_disabled(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "inactive"
    world.refresh()
    page = Browser(world).get("/ui/system?tab=services").text
    assert "Enable ClamAV" in page and "Enable Postgrey" in page
    assert "Enable Greylisting" not in Browser(world).get("/ui/antispam").text


def test_services_stages_a_switch_and_marks_it_on_the_services_page(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post("/ui/system/services", **{"services.clamav.enabled": "true"})
    assert answer.status_code == HTTPStatus.OK
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"] == "1 change staged."
    row = _service_row(answer.text, "clamav")
    assert re.search(r'id="switch-clamav"[^>]* checked', row)
    assert "Staged" in _service_row(browser.get("/ui/system?tab=services").text, "clamav")
    items = world.services.staging.list_change_sets(world.services.auth.login("root", LOGIN).principal.actor)[0].items
    assert [(i.logical_key, i.new_value) for i in items] == [("services.clamav.enabled", True)]
    repeated = browser.post("/ui/system/services", **{"services.clamav.enabled": "true"})
    assert json.loads(repeated.headers["HX-Trigger"])["dms-toast"]["text"] == "No changes to stage."


def test_services_staging_answers_over_budget_requests_with_a_429_and_retry_after(world: ApiWorld) -> None:
    browser = Browser(world)
    answers = [browser.post("/ui/system/services", **{"services.clamav.enabled": "true"}) for _ in range(61)]
    assert answers[0].status_code == HTTPStatus.OK
    assert answers[-1].status_code == HTTPStatus.TOO_MANY_REQUESTS
    assert int(answers[-1].headers["Retry-After"]) > 0


def test_services_page_stages_the_srs_enable_switch_with_an_unknown_runtime_state(world: ApiWorld) -> None:
    browser = Browser(world)
    row = _service_row(browser.get("/ui/system?tab=services").text, "srs")
    assert 'id="switch-srs"' in row and "Unknown" in row
    answer = browser.post("/ui/system/services", **{"forwarding.srs.enabled": "true"})
    assert answer.status_code == HTTPStatus.OK
    assert re.search(r'id="switch-srs"[^>]* checked', _service_row(answer.text, "srs"))
    assert _staged_items(world) == [("forwarding.srs.enabled", True)]


def test_antispam_no_longer_stages_service_switches(world: ApiWorld) -> None:
    for url, fields in (
        ("/ui/antispam/settings", {"key": "services.clamav.enabled", "value": "true"}),
        ("/ui/antispam/filtering", {"services.clamav.enabled": "true"}),
    ):
        Browser(world).post(url, **fields)
    assert _staged_items(world) == []


def test_services_page_marks_a_switch_staged_in_several_open_change_sets_and_prefers_the_own_value(
    world: ApiWorld,
) -> None:
    operator, root = Browser(world, "operator"), Browser(world)
    assert operator.post("/ui/system/services", **{"services.clamav.enabled": "true"}).status_code == HTTPStatus.OK
    assert root.post("/ui/system/services", **{"services.clamav.enabled": "false"}).status_code == HTTPStatus.OK
    for browser in (operator, root):
        row = _service_row(browser.get("/ui/system?tab=services").text, "clamav")
        assert 'href="/ui/changes">Overlapping change' in row
    assert "Overlapping change" not in _service_row(root.get("/ui/system?tab=services").text, "postgrey")
    profile = world.app.state.mail_server.service_profile
    for name, expected in (("operator", True), ("root", False)):
        actor = world.services.auth.login(name, LOGIN).principal.actor
        entry = next(e for e in profile.profile(actor).entries if e.key == "services.clamav.enabled")
        assert (entry.conflicting, entry.staged) == (True, expected)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("services.rspamd.enabled", "false"),
        ("services.imap.enabled", "false"),
        ("services.fail2ban.enabled", "true"),
        ("services.clamav.enabled", "maybe"),
    ],
)
def test_services_refuses_fixed_unsupported_and_malformed_service_switches(
    world: ApiWorld, key: str, value: str
) -> None:
    Browser(world).post("/ui/system/services", **{key: value})
    assert _staged_items(world) == []


def test_services_refuses_a_malformed_switch_value_with_an_error(world: ApiWorld) -> None:
    refused = Browser(world).post("/ui/system/services", **{"services.clamav.enabled": "maybe"})
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_services_refuses_staging_a_switch_for_a_read_only_user(world: ApiWorld) -> None:
    refused = Browser(world, "viewer").post("/ui/system/services", **{"services.clamav.enabled": "true"})
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _staged_items(world) == []


def _staged_items(world: ApiWorld) -> list[tuple[str, object]]:
    sets = world.services.staging.list_change_sets(world.services.auth.login("root", LOGIN).principal.actor)
    return [(item.logical_key, item.new_value) for change_set in sets for item in change_set.items]


def test_the_filtering_area_stages_only_the_changed_settings_in_one_submit(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    answer = browser.post(
        "/ui/antispam/filtering",
        **{"spam.greylisting.enabled": "true"},
    )
    assert answer.status_code == HTTPStatus.OK
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"] == "1 change staged."
    assert _staged_items(world) == [("spam.greylisting.enabled", True)]
    repeated = browser.post("/ui/antispam/filtering", **{"spam.greylisting.enabled": "true"})
    assert json.loads(repeated.headers["HX-Trigger"])["dms-toast"]["text"] == "No changes to stage."


def test_the_filtering_area_stages_the_handled_spam_delivery_settings(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    page = browser.get("/ui/antispam").text
    assert re.search(r'name="spam.move_to_junk.enabled" value="true"[^>]* checked', page)
    assert not re.search(r'name="spam.check_authenticated.enabled" value="true"[^>]* checked', page)
    browser.post(
        "/ui/antispam/filtering",
        **{"spam.move_to_junk.enabled": "false", "spam.check_authenticated.enabled": "true"},
    )
    assert sorted(_staged_items(world)) == [
        ("spam.check_authenticated.enabled", True),
        ("spam.move_to_junk.enabled", False),
    ]


def test_the_filtering_area_stages_the_host_name_check_its_score_and_mark_as_read(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    page = browser.get("/ui/antispam").text
    score = re.search(r'<input[^>]*name="spam.hfilter.hostname_unknown_score"[^>]*>', page)
    assert score is not None
    assert all(f"{name}" in score.group(0) for name in ('type="number"', 'min="0"', 'max="20"', 'value="6"'))
    assert " disabled" not in score.group(0)
    assert re.search(r'name="spam.hfilter.enabled" value="true"[^>]* checked', page)
    assert not re.search(r'name="spam.mark_as_read.enabled" value="true"[^>]* checked', page)
    browser.post(
        "/ui/antispam/filtering",
        **{
            "spam.hfilter.hostname_unknown_score": "10",
            "spam.mark_as_read.enabled": "true",
        },
    )
    assert sorted(_staged_items(world)) == [
        ("spam.hfilter.hostname_unknown_score", 10),
        ("spam.mark_as_read.enabled", True),
    ]
    for bad in ("21", "-1", "6.5", "", "abc"):
        refused = browser.post("/ui/antispam/filtering", **{"spam.hfilter.hostname_unknown_score": bad})
        assert json.loads(refused.headers["HX-Trigger"])["dms-toast"]["kind"] == "error"
    assert len(_staged_items(world)) == STAGED_FILTER_ITEMS


def test_the_host_name_score_is_locked_and_not_staged_while_the_host_name_check_is_off(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    browser.post("/ui/antispam/filtering", **{"spam.hfilter.enabled": "false"})
    page = browser.get("/ui/antispam").text
    score = re.search(r'<input[^>]*name="spam.hfilter.hostname_unknown_score"[^>]*>', page)
    assert score is not None and " disabled" in score.group(0)
    assert "Turn on the host name check to change the score." in page
    answer = browser.post("/ui/antispam/filtering", **{"spam.hfilter.hostname_unknown_score": "9"})
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["kind"] == "error"
    assert _staged_items(world) == [("spam.hfilter.enabled", False)]


def test_the_single_setting_route_stages_only_switches(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    browser.post("/ui/antispam/settings", key="spam.hfilter.hostname_unknown_score", value="true")
    assert _staged_items(world) == []


def test_the_filtering_tab_warns_only_when_rspamd_greylisting_and_postgrey_are_both_on(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    world.adapter.state.running_env["ENABLE_POSTGREY"] = "1"
    world.adapter.state.operational["postgrey"] = "active"
    world.refresh()
    browser = Browser(world)
    assert "delayed twice" not in browser.get("/ui/antispam").text
    browser.post("/ui/antispam/filtering", **{"spam.greylisting.enabled": "true"})
    note = re.search(
        r'<p id="spam-greylisting-enabled-note"[^>]*>(.*?)</p>', browser.get("/ui/antispam").text, re.DOTALL
    )
    assert note is not None and "delayed twice" in note.group(1)
    world.adapter.state.operational["postgrey"] = "inactive"
    world.refresh()
    assert "delayed twice" not in browser.get("/ui/antispam").text


def test_the_postscreen_area_stages_dnsbl_and_the_action(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    page = browser.get("/ui/antispam").text
    assert 'id="antispam-postscreen-tab"' in page and 'hx-post="/ui/antispam/postscreen"' in page
    action = re.search(r'<select[^>]*name="smtp.postscreen.action".*?</select>', page, re.DOTALL)
    assert action is not None
    assert re.findall(r'<option value="([^"]+)"', action.group(0)) == ["enforce", "drop", "ignore"]
    browser.post("/ui/antispam/postscreen", **{"smtp.dnsbl.enabled": "true", "smtp.postscreen.action": "drop"})
    assert sorted(_staged_items(world)) == [("smtp.dnsbl.enabled", True), ("smtp.postscreen.action", "drop")]
    refused = browser.post("/ui/antispam/postscreen", **{"smtp.postscreen.action": "bogus"})
    assert json.loads(refused.headers["HX-Trigger"])["dms-toast"]["kind"] == "error"


def test_the_postscreen_area_stages_the_reverse_dns_check_without_rspamd(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "inactive"
    browser = Browser(world)
    page = browser.get("/ui/antispam").text
    assert re.search(r'name="smtp.reject_unknown_client_hostname.enabled" value="true"', page)
    browser.post("/ui/antispam/postscreen", **{"smtp.reject_unknown_client_hostname.enabled": "true"})
    assert _staged_items(world) == [("smtp.reject_unknown_client_hostname.enabled", True)]


def test_the_postscreen_note_about_ignore_shows_only_for_ignore(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    assert "smtp-postscreen-action-ignore-note" not in browser.get("/ui/antispam").text
    answer = browser.post("/ui/antispam/postscreen", **{"smtp.postscreen.action": "ignore"})
    note = re.search(r'<p id="smtp-postscreen-action-ignore-note"[^>]*>(.*?)</p>', answer.text, re.DOTALL)
    assert note is not None and "block lists have no effect" in note.group(1)


def test_the_postscreen_controls_stay_usable_while_rspamd_is_disabled(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "inactive"
    browser = Browser(world)
    pane = re.search(r'<form[^>]*id="antispam-postscreen-form".*?</form>', browser.get("/ui/antispam").text, re.DOTALL)
    assert pane is not None
    assert not re.search(r"<(?:input|select|button)\b[^>]*\sdisabled(?:\s|>|=)", pane.group(0))
    browser.post("/ui/antispam/postscreen", **{"smtp.dnsbl.enabled": "true"})
    assert _staged_items(world) == [("smtp.dnsbl.enabled", True)]


def test_the_services_form_stages_several_changes_with_one_notice(world: ApiWorld) -> None:
    answer = Browser(world).post(
        "/ui/system/services", **{"services.clamav.enabled": "true", "services.postgrey.enabled": "true"}
    )
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert toast["text"] == "2 changes staged."
    assert sorted(key for key, _ in _staged_items(world)) == ["services.clamav.enabled", "services.postgrey.enabled"]


def test_an_unchanged_area_form_stages_nothing(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    answer = Browser(world).post("/ui/antispam/learning", **{"spam.learning.auto.enabled": "false"})
    assert answer.status_code == HTTPStatus.OK
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"] == "No changes to stage."
    assert _staged_items(world) == []


def test_a_refused_key_does_not_hide_the_keys_staged_in_the_same_submit(world: ApiWorld) -> None:
    answer = Browser(world).post(
        "/ui/system/services", **{"services.clamav.enabled": "true", "services.postgrey.enabled": "maybe"}
    )
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert answer.status_code == HTTPStatus.OK
    assert toast["text"].startswith("1 change staged. Postgrey")
    assert _staged_items(world) == [("services.clamav.enabled", True)]


def test_a_blocked_tile_is_disabled_and_not_staged_by_the_area_form(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    world.adapter.set_capability(Capability.START_SETTINGS, Availability.UNAVAILABLE)
    world.services.detector.detect()
    world.refresh()
    browser = Browser(world)
    page = browser.get("/ui/antispam").text
    assert re.search(r'<input[^>]*id="spam-greylisting-enabled-value"[^>]* disabled', page)
    answer = browser.post("/ui/antispam/filtering", **{"spam.greylisting.enabled": "true"})
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "spam.greylisting.enabled" not in [key for key, _ in _staged_items(world)]


def test_the_area_form_refuses_a_read_only_user_and_an_unknown_area(world: ApiWorld) -> None:
    viewer = Browser(world, "viewer")
    refused = viewer.post("/ui/antispam/filtering", **{"spam.greylisting.enabled": "true"})
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _staged_items(world) == []
    assert Browser(world).post("/ui/antispam/nonsense", key="x").status_code == HTTPStatus.NOT_FOUND


def test_administration_creates_a_user_with_reauthentication(world: ApiWorld) -> None:
    browser = Browser(world)
    created = browser.post(
        "/ui/administration/users", name="newuser", password=CREDENTIAL, role="read_only", reauth_password=LOGIN
    )
    assert created.status_code == HTTPStatus.OK
    assert "newuser" in created.text
    assert "newuser" in json.loads(created.headers["HX-Trigger"])["dms-toast"]["text"]
    assert "ui-notification-success" not in created.text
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
    assert local_number(None) == "n/a"
    assert local_number(True) == "n/a"
    assert str(local_number(1234567.5)) == '<span class="local-number" data-number="1234567.5">1234567.5</span>'
    rate = str(local_number(0.1234, fraction=1, percent=True))
    assert 'data-number="0.1234"' in rate
    assert 'data-number-style="percent"' in rate
    assert 'data-fraction="1"' in rate
    assert rate.endswith(">12.3 %</span>")


def test_antispam_shows_the_availability_of_each_setting_and_disables_an_unsupported_one(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    page = Browser(world).get("/ui/antispam").text
    assert 'id="spam-greylisting-enabled-availability"' not in page

    world.adapter.set_capability(Capability.START_SETTINGS, Availability.UNAVAILABLE)
    world.services.detector.detect()
    world.refresh()
    blocked = Browser(world).get("/ui/antispam").text
    assert "<span>Not supported</span>" in blocked
    assert 'aria-describedby="spam-greylisting-enabled-availability"' in blocked


def test_staged_alias_is_announced_as_a_toast_and_not_rendered_inline(world: ApiWorld) -> None:
    answer = Browser(world).post(
        "/ui/aliases/set", source="info@example.org", kind="address", targets="anna@example.org"
    )

    assert answer.status_code == HTTPStatus.OK
    triggers = json.loads(answer.headers["HX-Trigger"])
    assert triggers["pending-changed"] is True
    assert triggers["dms-toast"]["kind"] == "success"
    assert triggers["dms-toast"]["title"] == "Staged"
    assert "ui-notification-success" not in answer.text


def test_every_writing_view_route_refuses_a_signed_in_request_without_the_csrf_token(world: ApiWorld) -> None:
    modules = [
        importlib.import_module(f"{web_views.__name__}.{info.name}")
        for info in pkgutil.iter_modules(web_views.__path__)
    ]
    paths = sorted(
        {
            "/ui" + route.path
            for module in modules
            if hasattr(module, "router")
            for route in module.router.routes
            if route.methods & {"POST", "PUT", "PATCH", "DELETE"}
        }
    )
    assert "/ui/changes/deviations/adopt" in paths
    browser = Browser(world)
    for path in paths:
        concrete = path.replace("{change_set_id}", "1").replace("{group}", "x").replace("{area}", "x")
        for headers in (
            {"Origin": ORIGIN},
            {"Origin": "https://evil.example", CSRF_HEADER: browser.client.cookies.get("dms_csrf", "")},
        ):
            refused = browser.client.post(concrete, headers=headers)
            assert (concrete, refused.status_code) == (concrete, HTTPStatus.FORBIDDEN)


def test_administration_data_tab_applies_a_step_and_resets_after_the_password(world: ApiWorld) -> None:
    browser = Browser(world)
    page = browser.get("/ui/administration").text
    assert 'id="admin-data-pane"' in page
    assert 'name="confirm" value="yes"' in page
    applied = browser.post("/ui/administration/data/retention", target="login_attempts", days="90")
    assert applied.status_code == HTTPStatus.OK
    assert world.rows("SELECT value FROM settings_values WHERE key = 'retention.login_attempts.days'") == [
        {"value": "90"}
    ]
    refused = browser.post("/ui/administration/data/retention", target="dashboard_metrics", days="7")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    wrong = browser.post(
        "/ui/administration/data/reset", target="login_attempts", confirm="yes", reauth_password=WRONG_CREDENTIAL
    )
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.rows("SELECT 1 FROM login_attempts") != []
    audit_before = world.rows("SELECT COUNT(*) AS n FROM audit_log")[0]["n"]
    done = browser.post("/ui/administration/data/reset", target="login_attempts", confirm="yes", reauth_password=LOGIN)
    assert done.status_code == HTTPStatus.OK
    assert world.rows("SELECT 1 FROM login_attempts") == []
    assert world.rows("SELECT COUNT(*) AS n FROM audit_log")[0]["n"] > audit_before


def test_administration_data_tab_is_hidden_and_refused_without_the_settings_permission(world: ApiWorld) -> None:
    viewer = Browser(world, "viewer")
    assert 'id="admin-data-pane"' not in viewer.get("/ui/administration").text
    answer = viewer.post("/ui/administration/data/retention", target="login_attempts", days="30")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.rows("SELECT 1 FROM settings_values WHERE key = 'retention.login_attempts.days'") == []


def test_administration_data_reset_is_refused_for_the_operator_and_keeps_the_data(world: ApiWorld) -> None:
    operator = Browser(world, "operator")
    assert 'id="admin-data-pane"' not in operator.get("/ui/administration").text
    kept = world.rows("SELECT COUNT(*) AS n FROM login_attempts")[0]["n"]
    assert kept > 0
    answer = operator.post(
        "/ui/administration/data/reset", target="login_attempts", confirm="yes", reauth_password=LOGIN
    )
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.rows("SELECT COUNT(*) AS n FROM login_attempts")[0]["n"] == kept


def _about_with(world: ApiWorld, answers: dict[Subject, bytes | Exception], *, refresh: bool, **headers: str) -> str:
    def transport(url: str, _agent: str, /) -> bytes:
        subject = Subject.MANAGER if "/Gill-Bates/dms-manager/" in url else Subject.DMS
        answer = answers[subject]
        if isinstance(answer, Exception):
            raise answer
        return answer

    check = UpdateCheckService(lambda: __version__, lambda: "17.0.0", transport=transport)
    world.services.update_check = check
    if refresh:
        check.refresh(force=True)
    return Browser(world).get("/ui/about", **headers).text


def test_about_shows_analyzing_while_the_update_check_has_not_run_and_polls(world: ApiWorld) -> None:
    html = _about_with(world, {}, refresh=False)
    assert html.count("ui-status-analyzing") == ABOUT_SUBJECTS
    assert "Up to date" not in html and ">Correct<" not in html
    assert 'hx-get="/ui/about?pending=1"' in html and "data-pending-refresh" in html
    assert 'rel="noopener noreferrer"' in html


def test_about_is_unknown_after_the_bounded_refreshes_and_never_up_to_date(world: ApiWorld) -> None:
    world.services.update_check = UpdateCheckService(lambda: __version__, lambda: "17.0.0", transport=lambda *_: b"")
    html = Browser(world).get(f"/ui/about?pending={REFRESH_LIMIT}").text
    assert REASON_REFRESH_EXHAUSTED in html
    assert "ui-status-analyzing" not in html and "data-pending-refresh" not in html
    assert html.count("<span>Unknown</span>") >= ABOUT_SUBJECTS


def test_about_without_a_release_is_unknown_with_the_reason_and_dms_stays_information_only(world: ApiWorld) -> None:
    dms = json.dumps(
        {
            "tag_name": "v99.0.0",
            "html_url": "https://github.com/docker-mailserver/docker-mailserver/releases/tag/v99.0.0",
        }
    ).encode()
    html = _about_with(world, {Subject.MANAGER: ReleaseNotFoundError(404), Subject.DMS: dms}, refresh=True)
    assert REASON_NO_MANAGER_RELEASE in html
    assert "data-pending-refresh" not in html
    assert "<span>Unknown</span>" in html and "<span>Information</span>" in html
    assert "does not mean an upgrade is safe" in html
    assert "99.0.0" in html and "Action required" not in html
    assert 'href="https://github.com/docker-mailserver/docker-mailserver/releases/tag/v99.0.0"' in html


def test_about_offers_a_newer_manager_release_and_no_write_action(world: ApiWorld) -> None:
    release = json.dumps(
        {"tag_name": "v99.0.0", "html_url": "https://github.com/Gill-Bates/dms-manager/releases/tag/v99.0.0"}
    ).encode()
    html = _about_with(world, {Subject.MANAGER: release, Subject.DMS: release}, refresh=True)
    assert "Action required" in html
    body = html[html.index('id="view-body"') :].split("</main>")[0]
    assert "<form" not in body and "<button" not in body
    assert Browser(world).post("/ui/about").status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.METHOD_NOT_ALLOWED)


def test_about_without_a_wired_update_check_is_unknown_and_open_to_a_read_only_user(world: ApiWorld) -> None:
    world.services.update_check = None
    html = Browser(world, "viewer").get("/ui/about").text
    assert "The update check is not running in this deployment." in html
    assert "ui-status-analyzing" not in html
    assert 'href="/ui/about"' in html


_MAILBOX_MIXED_WORDS = ("Not supported", "Unreadable", "Outdated", "Not ready to save", "No mailboxes.")


def _staged_keys(world: ApiWorld) -> list[str]:
    return [row["logical_key"] for row in world.rows("SELECT logical_key FROM change_items ORDER BY id")]


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_mailboxes_page_shows_the_shared_notice_in_both_tabs_when_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = Browser(world).get("/ui/mailboxes").text
    notice = page[page.index('id="mailboxes-connection-notice"') :].split("</div>")[0]
    assert f'aria-label="{title}"' in notice
    assert f"<span>{badge}</span>" in notice
    assert reason in notice
    assert 'href="/ui/system?tab=services"' in notice
    quota = page[page.index('id="quota"') :]
    assert f'aria-label="{title}"' in quota
    assert "anna@example.org" not in page
    for word in _MAILBOX_MIXED_WORDS:
        assert word not in page


def test_mailboxes_notice_keeps_the_setup_call_to_action_off_the_page(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    signal = connection(ReadinessFacts(setup_offered=True, adapter_selected=True, dms_reachable=False))
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    page = Browser(world).get("/ui/mailboxes").text
    notice = page.split('id="mailboxes-connection-notice"', 1)[1].split("</div>")[0]
    assert "Start setup" not in notice
    assert signal.next_step not in notice
    assert "/ui/system?tab=services" not in notice


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_mailbox_write_controls_are_disabled_and_the_server_refuses_every_post(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    _without_connection(world, monkeypatch, case)
    browser = Browser(world)
    page = browser.get("/ui/mailboxes").text
    button = re.search(r"<button[^>]*>\s*(?:<span[^>]*>[^<]*</span>)?\s*Create mailbox</button>", page)
    assert button is not None
    assert "disabled" in button.group(0)
    assert 'aria-describedby="mailboxes-connection-notice"' in button.group(0)
    assert 'href="/ui/mailboxes/new"' not in page
    assert 'id="remove-mailbox-dialog"' not in page
    posts = {
        "/ui/mailboxes/create": {"address": "carl@example.org", "password": CREDENTIAL},
        "/ui/mailboxes/quota": {"address": "anna@example.org", "quota_mib": "5"},
        "/ui/mailboxes/password": {"address": "anna@example.org", "password": CREDENTIAL},
        "/ui/mailboxes/remove": {"address": "anna@example.org", "confirm_address": "anna@example.org"},
    }
    for url, fields in posts.items():
        answer = browser.post(url, **fields)
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, url
        assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["kind"] == "error"
    assert _staged_keys(world) == []


def test_the_mailbox_quota_fragment_shows_the_notice_without_polling(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason, title, _badge = _without_connection(world, monkeypatch, "not_connected")
    answer = Browser(world).get("/ui/mailboxes/quota-usage")
    assert answer.status_code == HTTPStatus.OK
    assert f'aria-label="{title}"' in answer.text
    assert reason in answer.text
    assert "hx-" not in answer.text


def test_a_failed_mailbox_read_with_a_confirmed_version_is_unknown_with_its_reason_and_no_notice(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(*_args: object) -> object:
        raise DmsUnavailableError("interface_unreachable", "The mailbox list could not be read")

    monkeypatch.setattr(world.services.views, "mailboxes", failing)
    page = Browser(world).get("/ui/mailboxes").text
    assert "The mailbox list could not be read" in page
    assert "<span>Unknown</span>" in page
    assert "Mail server not connected" not in page
    assert 'id="mailboxes-connection-notice"' not in page
    assert 'href="/ui/mailboxes/new"' in page


def test_the_connected_mailbox_page_keeps_its_list_and_controls(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/mailboxes").text
    assert "anna@example.org" in page
    assert 'href="/ui/mailboxes/new"' in page
    assert 'id="remove-mailbox-dialog"' in page
    assert "mailboxes-connection-notice" not in page


def test_the_system_tab_comes_from_the_url_and_the_server_renders_only_its_panel(world: ApiWorld) -> None:
    browser = Browser(world)
    for tab, own, others in (
        ("overview", "Versions and compatibility", ("Service switches", 'id="backup-title"')),
        ("services", 'id="services-running"', ("Versions and compatibility", 'id="backup-title"')),
    ):
        page = browser.get(f"/ui/system?tab={tab}").text
        assert own in page and not any(other in page for other in others), tab
        selected = re.findall(r'<a class="nav-link active" id="([a-z]+)-tab"[^>]*aria-selected="true"', page)
        assert selected == [tab]
        assert page.count('role="tabpanel"') == 1 and f'aria-labelledby="{tab}-tab"' in page
    for value in ("", "unknown", "BACKUP"):
        assert 'id="overview-tab"' in browser.get(f"/ui/system?tab={value}").text
        assert re.search(r'id="overview-tab"[^>]*aria-selected="true"', browser.get(f"/ui/system?tab={value}").text)


def test_the_system_notice_refreshes_itself_while_pending_and_not_when_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    signal = connection(ReadinessFacts(adapter_selected=True, version_confirmed=True, dms_pending=True))
    with monkeypatch.context() as patch:
        patch.setattr(world.services, "dms_connection", lambda: signal)
        for attempt in (0, 7):
            page = browser.get(f"/ui/system?pending={attempt}").text
            notice = page[page.index('id="system-connection-notice"') :].split(">", 1)[0]
            assert f'hx-get="/ui/system?tab=overview&amp;pending={attempt + 1}"' in notice
            assert 'hx-select="#system-connection-notice"' in notice
        spent = browser.get("/ui/system?pending=24").text
        assert 'id="system-connection-notice">' in spent
    assert "system-connection-notice" not in browser.get("/ui/system").text


@pytest.mark.parametrize(
    ("path", "block"),
    [
        ("/ui/queue", "queue-connection-notice"),
        ("/ui/domains", "domains-connection-notice"),
        ("/ui/mailboxes", "mailboxes-connection-notice"),
        ("/ui/aliases", "aliases-connection-notice"),
        ("/ui/antispam", "antispam-connection-notice"),
        ("/ui/system/mail-server", "mail-server-connection-notice"),
    ],
)
def test_the_other_connection_notices_refresh_themselves_while_pending_only(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str, block: str
) -> None:
    browser = Browser(world)
    signal = connection(ReadinessFacts(adapter_selected=True, version_confirmed=True, dms_pending=True))
    with monkeypatch.context() as patch:
        patch.setattr(world.services, "dms_connection", lambda: signal)
        for attempt in (0, 7):
            page = browser.get(f"{path}?pending={attempt}").text
            notice = page[page.index(f'id="{block}"') :].split(">", 1)[0]
            assert f"pending={attempt + 1}" in notice and f'hx-select="#{block}"' in notice, (path, attempt)
        spent = browser.get(f"{path}?pending=24").text
        assert f'id="{block}">' in spent
    assert f'id="{block}" data-pending-refresh' not in browser.get(path).text


def test_backup_lives_in_the_administration_page_and_not_in_the_system_navigation(world: ApiWorld) -> None:
    browser = Browser(world)
    assert 'id="backup-title"' in browser.get("/ui/administration").text
    system = browser.get("/ui/system?tab=backup").text
    assert 'id="backup-tab"' not in system and 'id="backup-title"' not in system
    assert 'id="overview-tab"' in system
    nav = re.findall(r'href="(/ui/[^"]+)"', browser.get("/ui/dashboard").text)
    assert "/ui/system?tab=backup" not in nav and "/ui/administration" in nav


def test_the_former_services_route_is_gone_without_a_redirect(world: ApiWorld) -> None:
    answer = Browser(world).client.get("/ui/system/services", follow_redirects=False)
    assert answer.status_code == HTTPStatus.METHOD_NOT_ALLOWED
    assert "location" not in answer.headers


def test_the_areas_link_to_the_service_switches_with_the_observed_state(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    world.adapter.state.operational["postgrey"] = "active"
    world.refresh()
    browser = Browser(world)
    for path, name in (
        ("/ui/antispam", "postgrey"),
        ("/ui/system/mail-server", "srs"),
        ("/ui/system/mail-server", "clamav"),
    ):
        page = browser.get(path).text
        note = re.search(rf'<p[^>]*data-service-state="{name}">(.*?)</p>', page, re.DOTALL)
        assert note is not None, name
        assert f'href="/ui/system?tab=services#service-{name}"' in note.group(1)
        assert "service:" in note.group(1)
    assert 'id="service-postgrey"' in browser.get("/ui/system?tab=services").text
