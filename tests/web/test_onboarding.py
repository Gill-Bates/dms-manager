#!/usr/bin/env python3
#
# tests/web/test_onboarding.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The onboarding wizard pages: offer, step forms, field errors, recovery export, summary and honest activation text."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.version_declaration import SHIPPED_RELEASE, Declaration
from app.auth.roles import Role
from app.security.crypto import EncryptionKey, KeyRing, generate_key_text
from app.services.onboarding import OnboardingOptions, OnboardingService
from app.services.onboarding_profile import assess_profile
from app.web.views import onboarding as onboarding_view
from tests.api.support import LOGIN, ORIGIN, ApiWorld, build_world
from tests.web.test_views import OTHER_CREDENTIAL, Browser

SETUP = "/ui/setup"
HOST = "mail.mailhost-acme.org"
DOMAIN = "mailhost-acme.org"
POSTMASTER = f"postmaster@{DOMAIN}"
POSTMASTER_CREDENTIAL = "Pm-secret-Passw0rd-9"
RING = KeyRing(EncryptionKey.from_text(generate_key_text()), ())


def attach(world: ApiWorld, state: str = "fresh") -> OnboardingService:
    services = world.services
    service = OnboardingService(services.database, services.auth, services.audit_log, lambda: state).with_options(
        OnboardingOptions(key_ring=lambda: RING)
    )
    services.onboarding = service
    return service


@pytest.fixture
def world() -> ApiWorld:
    built = build_world(users={"operator": Role.OPERATOR})
    attach(built)
    return built


def identity_fields(**changes: str) -> dict[str, str]:
    fields = {
        "hostname": HOST,
        "mail_domain": DOMAIN,
        "postmaster_password": POSTMASTER_CREDENTIAL,
    }
    return {**fields, **changes}


def to_step(browser: Browser, step: str) -> None:
    assert browser.get(SETUP).status_code == HTTPStatus.OK
    actions = {
        "version": lambda: browser.post(f"{SETUP}/version"),
        "identity": lambda: browser.post(f"{SETUP}/identity", **identity_fields()),
        "tls": lambda: browser.post(f"{SETUP}/tls", mode="self_signed"),
        "profile": lambda: browser.post(f"{SETUP}/profile"),
        "recovery": lambda: browser.post(f"{SETUP}/recovery/export"),
        "recovery_confirm": lambda: browser.post(f"{SETUP}/recovery/confirm"),
    }
    reached = {
        "version": (),
        "identity": ("version",),
        "tls": ("version", "identity"),
        "profile": ("version", "identity", "tls"),
        "recovery": ("version", "identity", "tls", "profile"),
        "summary": ("version", "identity", "tls", "profile", "recovery", "recovery_confirm"),
    }
    for name in reached[step]:
        assert actions[name]().status_code == HTTPStatus.OK


def test_the_page_needs_a_session(world: ApiWorld) -> None:
    answer = TestClient(world.app, base_url=ORIGIN).get(SETUP, follow_redirects=False)
    assert answer.status_code == HTTPStatus.SEE_OTHER
    assert answer.headers["location"] == "/ui/login"


def test_without_the_service_the_wizard_is_not_offered() -> None:
    answer = Browser(build_world()).get(SETUP)
    assert answer.status_code == HTTPStatus.OK
    assert "Setup is not available" in answer.text
    assert 'name="hostname"' not in answer.text


@pytest.mark.parametrize("state", ["existing", "complete"])
def test_an_existing_installation_gets_no_wizard(state: str) -> None:
    built = build_world()
    attach(built, state)
    browser = Browser(built)
    page = browser.get(SETUP)
    assert "Setup is not available" in page.text
    assert 'name="hostname"' not in page.text
    refused = browser.post(f"{SETUP}/identity", **identity_fields())
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "not offered" in json.loads(refused.headers["HX-Trigger"])["dms-toast"]["text"]
    assert "not offered" not in refused.text


def test_the_first_step_checks_the_dms_version_without_input(world: ApiWorld) -> None:
    page = Browser(world).get(SETUP).text
    assert "Step 1 of 7" in page
    assert "Does the DMS version match the DMS Manager?" in page
    assert SHIPPED_RELEASE.version in page
    assert SHIPPED_RELEASE.digest in page
    assert "Declared, not measured" in page
    assert re.search(r"Running container</dt><dd>\s*<span class=\"ui-status ui-status-neutral\"><span>Unknown<", page)
    assert re.search(
        r"Adapter in this manager</dt><dd>\s*<span class=\"ui-status ui-status-success\"><span>Correct<", page
    )
    assert not re.search(r'<button[^>]*type="submit"[^>]*disabled[^>]*>Continue', page)
    assert 'name="hostname"' not in page
    assert 'type="checkbox"' not in page.split("data-version-check")[1].split("</section>")[0]


def test_an_unsupported_dms_version_fails_disables_continue_and_refuses_the_next_step(world: ApiWorld) -> None:
    service = world.services.onboarding
    assert service is not None
    declared = Declaration("16.0.0", "sha256:" + "a" * 64)
    service.with_options(OnboardingOptions(key_ring=lambda: RING, declaration=lambda: declared))
    browser = Browser(world)
    page = browser.get(SETUP).text
    assert re.search(
        r"Adapter in this manager</dt><dd>\s*<span class=\"ui-status ui-status-danger\"><span>Failed<", page
    )
    assert "not a verified combination" in page
    assert re.search(r'<button[^>]*type="submit"[^>]*disabled[^>]*>Continue', page)
    refused = browser.post(f"{SETUP}/version")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Step 1 of 7" in refused.text
    skipped = browser.post(f"{SETUP}/identity", **identity_fields())
    assert skipped.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Step 1 of 7" in skipped.text


def test_the_second_step_is_a_labelled_form_with_a_progress_list(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "identity")
    page = browser.get(SETUP).text
    for name in ("hostname", "mail_domain", "postmaster_password"):
        assert f'name="{name}"' in page
        assert f'for="identity-{name}"' in page
    assert 'name="postmaster_address"' not in page
    assert "Postmaster address (fixed)" in page
    assert 'aria-current="step"' in page
    assert "Step 2 of 7" in page
    assert 'type="password"' in page
    assert 'name="confirmed_real_values"' not in page
    assert 'name="reauth_password"' not in page
    assert "wizard-status" not in page and "Not production ready" not in page
    assert POSTMASTER_CREDENTIAL not in page


def test_validation_errors_are_shown_per_field_and_keep_the_input_but_not_the_password(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "identity")
    answer = browser.post(f"{SETUP}/identity", **identity_fields(hostname="mail.example.org"))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert 'aria-invalid="true"' in answer.text
    assert 'value="mail.example.org"' in answer.text
    assert POSTMASTER_CREDENTIAL not in answer.text
    assert LOGIN not in answer.text


SUGGESTION_HINT = "Suggested from the host name of this server"


def host_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str | None) -> None:
    path = tmp_path / "hostname"
    if text is not None:
        path.write_text(text, encoding="ascii")
    monkeypatch.setenv("DMS_MANAGER_HOST_HOSTNAME_FILE", str(path))


def test_the_host_name_field_is_prefilled_with_the_server_name_on_the_first_display(
    world: ApiWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_file(tmp_path, monkeypatch, "Mail.Suggested-Acme.org\n")
    browser = Browser(world)
    to_step(browser, "identity")
    page = browser.get(SETUP).text
    assert 'value="mail.suggested-acme.org"' in page
    assert SUGGESTION_HINT in page
    assert " readonly" not in page


def test_a_different_posted_host_name_wins_over_the_suggestion_and_is_stored(
    world: ApiWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_file(tmp_path, monkeypatch, "mail.suggested-acme.org\n")
    browser = Browser(world)
    to_step(browser, "identity")
    assert browser.post(f"{SETUP}/identity", **identity_fields()).status_code == HTTPStatus.OK
    page = browser.get(SETUP).text
    assert f"Setting up {HOST} for" in page
    assert "mail.suggested-acme.org" not in page


@pytest.mark.parametrize("posted", ["mail.example.org", ""])
def test_a_refused_or_cleared_host_name_is_redisplayed_and_not_replaced_by_the_suggestion(
    world: ApiWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posted: str
) -> None:
    host_file(tmp_path, monkeypatch, "mail.suggested-acme.org\n")
    browser = Browser(world)
    to_step(browser, "identity")
    answer = browser.post(f"{SETUP}/identity", **identity_fields(hostname=posted))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "mail.suggested-acme.org" not in answer.text
    assert SUGGESTION_HINT not in answer.text
    assert f'value="{posted}"' in answer.text


@pytest.mark.parametrize("text", [None, "mailhost\n", "mail.example.org\n"])
def test_no_suggestion_when_the_host_name_file_gives_no_valid_name(
    world: ApiWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str | None
) -> None:
    host_file(tmp_path, monkeypatch, text)
    browser = Browser(world)
    to_step(browser, "identity")
    page = browser.get(SETUP).text
    assert SUGGESTION_HINT not in page
    assert re.search(r'name="hostname"[^>]*value=""', page)


def test_a_valid_identity_leads_to_the_tls_step_with_the_untrusted_warning(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "identity")
    answer = browser.post(f"{SETUP}/identity", **identity_fields())
    assert answer.status_code == HTTPStatus.OK
    assert "Step 3 of 7" in answer.text
    for mode in ("self_signed", "existing", "external"):
        assert f'value="{mode}"' in answer.text
    assert "local test" in answer.text.lower()
    assert POSTMASTER_CREDENTIAL not in answer.text


def test_a_posted_postmaster_address_is_ignored_and_the_derived_one_is_stored(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "identity")
    fields = identity_fields(postmaster_address="admin@other-domain.de")
    assert browser.post(f"{SETUP}/identity", **fields).status_code == HTTPStatus.OK
    browser.post(f"{SETUP}/tls", mode="self_signed")
    browser.post(f"{SETUP}/profile")
    browser.post(f"{SETUP}/recovery/export")
    browser.post(f"{SETUP}/recovery/confirm")
    page = browser.get(SETUP).text
    assert POSTMASTER in page
    assert "other-domain.de" not in page


def test_self_signed_tls_continues_without_an_acknowledgement_and_the_step_shows_the_warning(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "tls")
    step = browser.get(SETUP).text
    assert "acknowledge_untrusted" not in step
    assert "will not trust it" in step
    accepted = browser.post(f"{SETUP}/tls", mode="self_signed")
    assert accepted.status_code == HTTPStatus.OK
    assert "Step 4 of 7" in accepted.text


def test_an_invalid_certificate_is_a_field_error_and_the_key_is_not_echoed(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "tls")
    answer = browser.post(
        f"{SETUP}/tls", mode="existing", certificate_pem="not a certificate", private_key_pem="SECRET-KEY-TEXT"
    )
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "SECRET-KEY-TEXT" not in answer.text
    assert 'name="certificate_pem"' in answer.text


def _managed_state(world: ApiWorld) -> tuple[object, ...]:
    settings = world.rows("SELECT * FROM settings_values WHERE key NOT LIKE 'onboarding.%'")
    return (
        assess_profile(world.services.matrix),
        settings,
        world.rows("SELECT * FROM desired_state_snapshots"),
        world.rows("SELECT * FROM change_sets"),
        world.rows("SELECT * FROM change_items"),
    )


def test_the_baseline_step_shows_the_summary_without_variables_and_continues_without_acknowledgement(
    world: ApiWorld,
) -> None:
    browser = Browser(world)
    to_step(browser, "profile")
    before = _managed_state(world)
    page = browser.get(SETUP).text
    assert "Mail server baseline" in page
    assert "SMTP, IMAP and TLS" in page
    assert "Optional services" not in page
    for gone in ("ENABLE_", "RSPAMD_", "<table", "<caption", "acknowledge", "not proven", "Not proven", "checkbox"):
        assert gone not in page
    advanced = browser.post(f"{SETUP}/profile")
    assert advanced.status_code == HTTPStatus.OK
    assert _managed_state(world) == before
    assert "Recovery package" in advanced.text


def test_recovery_export_downloads_the_package_once_confirmed(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "recovery")
    page = browser.get(SETUP).text
    assert "Step 5 of 7" in page
    exported = browser.post(f"{SETUP}/recovery/export")
    assert exported.status_code == HTTPStatus.OK
    assert exported.headers["content-disposition"].startswith("attachment; filename=")
    assert "no-store" in exported.headers["cache-control"]
    assert '"backup_key"' in exported.text
    assert "dms-manager-recovery-package" in exported.text


def test_the_recovery_step_continues_only_after_the_export(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "recovery")
    assert re.search(r'<button[^>]*type="submit"[^>]*disabled[^>]*>Continue', browser.get(SETUP).text)
    refused = browser.post(f"{SETUP}/recovery/confirm")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "export the recovery package first" in refused.text
    browser.post(f"{SETUP}/recovery/export")
    assert not re.search(r'<button[^>]*type="submit"[^>]*disabled[^>]*>Continue', browser.get(SETUP).text)
    assert "Step 6 of 7" in browser.post(f"{SETUP}/recovery/confirm").text


def test_the_summary_shows_overview_checks_warnings_effects_and_no_secrets(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    page = browser.get(SETUP).text
    assert HOST in page
    assert POSTMASTER in page
    for heading in ("Configuration overview", "Checks"):
        assert heading in page
    assert "Security warnings" not in page
    assert POSTMASTER_CREDENTIAL not in page
    assert "{SHA512-CRYPT}" not in page
    assert page.count("Set up and start the mail server") == 1
    assert "data-activate" in page
    for abolished in ("confirm_review", "reported_applied", "activate-dms", "on the host"):
        assert abolished not in page


def test_cancel_drops_the_input_and_the_wizard_restarts_at_step_one(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "tls")
    answer = browser.post(f"{SETUP}/cancel")
    assert answer.status_code == HTTPStatus.OK
    assert "Step 1 of 7" in answer.text
    assert HOST not in browser.get(SETUP).text


def test_a_new_browser_session_of_the_same_user_resumes_at_the_stored_step(world: ApiWorld) -> None:
    to_step(Browser(world), "profile")
    resumed = Browser(world).get(SETUP).text
    assert "Step 4 of 7" in resumed
    assert HOST in resumed


def test_a_second_user_sees_the_active_session_and_needs_the_take_over_confirmation(world: ApiWorld) -> None:
    to_step(Browser(world), "tls")
    world.services.database.execute("UPDATE app_users SET role = 'administrator' WHERE name = 'operator'")
    other = Browser(world, "operator")
    page = other.get(SETUP)
    assert "already in progress" in page.text
    assert 'name="hostname"' not in page.text


def test_a_role_without_the_rights_is_refused(world: ApiWorld) -> None:
    answer = Browser(world, "operator").get(SETUP)
    assert "not authorized" in answer.text.lower()
    assert 'name="hostname"' not in answer.text


def test_password_and_key_fields_are_never_prefilled_or_autocompleted(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "tls")
    page = browser.get(SETUP).text
    assert POSTMASTER_CREDENTIAL not in page
    assert OTHER_CREDENTIAL not in page
    sensitive = [
        tag
        for tag in re.findall(r"<(?:input|textarea)\b[^>]*>", page)
        if 'type="password"' in tag or re.search(r'name="[^"]*(?:password|key)[^"]*"', tag)
    ]
    assert sensitive
    for tag in sensitive:
        assert not re.search(r'\bvalue="[^"]+"', tag), tag
        assert re.search(r'autocomplete="(?:off|new-password)"', tag), tag


def test_the_dialog_route_is_gone_and_the_page_has_no_dialog(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "tls")
    assert browser.get(f"{SETUP}/dialog").status_code == HTTPStatus.NOT_FOUND
    page = browser.get(SETUP).text
    assert "<dialog" not in page
    assert "data-setup-dialog" not in page
    assert "Resume setup" not in page


def test_the_dashboard_links_to_the_setup_page_only(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/dashboard").text
    assert 'href="/ui/setup"' in page
    assert "data-setup-open" not in page


def test_the_progress_rail_follows_the_server_step(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "tls")
    page = browser.get(SETUP).text
    assert page.count('id="wizard-step"') == 1
    assert 'data-state="done"' in page
    assert page.count('aria-current="step"') == 1
    assert page.count('data-state="current"') == 1


def test_the_setup_page_is_excluded_from_htmx_history(world: ApiWorld) -> None:
    page = Browser(world).get(SETUP).text
    body = re.search(r'<div\b[^>]*id="view-body"[^>]*>', page)
    assert body is not None
    assert 'hx-history="false"' in body.group()
    assert 'data-state="todo"' in page


@pytest.mark.parametrize("asset", ["/static/js/onboarding.js", "/static/css/onboarding.css"])
def test_the_page_assets_are_served_and_the_page_loads_them(world: ApiWorld, asset: str) -> None:
    browser = Browser(world)
    assert browser.get(asset).status_code == HTTPStatus.OK
    assert asset in browser.get(SETUP).text


def test_a_dms_abort_before_the_wizard_is_shown_in_the_wizard(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onboarding_view, "probe_failure", lambda: (True, "DMS aborted at 12:00: Invalid value <b>"))
    page = Browser(world).get(SETUP).text
    assert page.count('id="wizard-step"') == 1
    assert "The mail server stopped." in page
    assert "DMS aborted at 12:00: Invalid value &lt;b&gt;" in page


def test_the_wizard_shows_no_failure_notice_without_an_abort(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(onboarding_view, "probe_failure", lambda: (True, None))
    page = Browser(world).get(SETUP).text
    assert "The mail server stopped." not in page
    assert "state is unknown" not in page


def test_the_wizard_shows_an_unknown_state_when_the_executor_does_not_answer(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(onboarding_view, "probe_failure", lambda: (False, None))
    page = Browser(world).get(SETUP).text
    assert "The mail server state is unknown." in page
    assert "The mail server stopped." not in page
