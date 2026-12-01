#!/usr/bin/env python3
#
# tests/web/test_onboarding_activation_routes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The activation routes of the setup page and the take-over of a setup session started by another administrator."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from app.auth.roles import Role
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER
from app.services.onboarding_activation import ActivationOptions, ActivationService
from app.services.onboarding_progress import LOGIN_PROMPT
from app.services.onboarding_verification import DeploymentObservation, ProbeError, ProbeTarget
from app.services.tls_probe import CertificateInfo
from tests.api.support import LOGIN, ORIGIN, ApiWorld, build_world
from tests.web.test_onboarding import POSTMASTER_CREDENTIAL, SETUP, attach, to_step
from tests.web.test_views import Browser

if TYPE_CHECKING:
    from pathlib import Path

    from httpx2 import Response
ACTIVATE = f"{SETUP}/activate"
PROGRESS = f"{SETUP}/activation/progress"
RETRY = f"{SETUP}/activation/retry"
LOGIN_CHECK = f"{SETUP}/activation/postmaster-login"


@pytest.fixture
def world(tmp_path: Path) -> ApiWorld:
    built = build_world(users={"operator": Role.OPERATOR})
    onboarding = attach(built)
    services = built.services
    services.activation = ActivationService(
        services.database,
        services.auth,
        services.audit_log,
        onboarding,
        ActivationOptions(artifact_dir=tmp_path, tls_dir=tmp_path / "tls"),
    )
    return built


def test_without_the_service_the_activation_routes_are_refused() -> None:
    built = build_world()
    attach(built)
    browser = Browser(built)
    assert browser.post(ACTIVATE).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert browser.get(PROGRESS).status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_the_abolished_activation_routes_are_gone(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    for route in ("confirm", "activation/generate", "activation/verify", "activation/restore"):
        assert browser.post(f"{SETUP}/{route}").status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.METHOD_NOT_ALLOWED)


def test_after_the_primary_action_the_page_is_the_guided_progress(world: ApiWorld) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    assert browser.post(ACTIVATE).status_code == HTTPStatus.OK
    for page in (browser.get(SETUP).text, browser.get(f"{SETUP}/step").text):
        assert "data-activation-panel" in page
        assert "data-activation-started" in page
        for item in (
            "configuration_written",
            "mail_server_reachable",
            "tls_configuration",
            "postmaster_authentication",
        ):
            assert f'data-item="{item}"' in page
        assert "Checks in progress..." in page
        assert "Show technical details" in page
        assert "Mail server running" in page
        assert "Ready for public production" in page
        assert 'href="/ui/dashboard"' in page
        assert "data-activate>" not in page
        for abolished in ("reported_applied", "activate-dms", "I ran the activation command", "Restore previous"):
            assert abolished not in page


def test_a_failed_write_keeps_the_progress_page_with_a_retry(world: ApiWorld, tmp_path: Path) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    (tmp_path / "start").write_text("in the way")
    assert browser.post(ACTIVATE).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    page = browser.get(SETUP).text
    assert "data-activation-started" in page
    assert "data-activation-retry" in page
    assert "Set up and start the mail server" not in page


def test_a_take_over_replaces_the_session_of_the_other_administrator(world: ApiWorld) -> None:
    to_step(Browser(world), "tls")
    world.services.database.execute("UPDATE app_users SET role = 'administrator' WHERE name = 'operator'")
    other = Browser(world, "operator")
    assert "already in progress" in other.get(SETUP).text
    taken = other.post(f"{SETUP}/take-over")
    assert taken.status_code == HTTPStatus.OK
    assert 'name="hostname"' in taken.text or "Step" in taken.text


# Sensitive setup routes keep session, CSRF, origin, role and API-key restrictions without a password prompt.
SENSITIVE_ROUTES = [
    f"{SETUP}/recovery/export",
    ACTIVATE,
    RETRY,
    f"{SETUP}/take-over",
    LOGIN_CHECK,
]
JSON_ROUTES = {ACTIVATE, RETRY}
_FORM = {"content-type": "application/x-www-form-urlencoded", "Origin": ORIGIN}


def at_summary(world: ApiWorld) -> Browser:
    browser = Browser(world)
    to_step(browser, "summary")
    return browser


def _nothing_happened(world: ApiWorld, tmp_path: Path, answer: Response) -> None:
    assert not list(tmp_path.iterdir())
    assert "backup_key" not in answer.text
    assert not world.services.database.query_all("SELECT 1 FROM desired_state_snapshots")


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_sensitive_route_refuses_a_request_without_a_session(world: ApiWorld, tmp_path: Path, route: str) -> None:
    at_summary(world)
    anonymous = TestClient(world.app, base_url=ORIGIN, raise_server_exceptions=False)
    answer = anonymous.post(
        route, content="confirm_review=1", headers={**_FORM, "HX-Request": "true"}, follow_redirects=False
    )
    assert answer.status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.SEE_OTHER}
    _nothing_happened(world, tmp_path, answer)


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_sensitive_route_refuses_a_session_request_without_the_csrf_token(
    world: ApiWorld, tmp_path: Path, route: str
) -> None:
    browser = at_summary(world)
    answer = browser.client.post(route, content="confirm_review=1", headers={**_FORM, "HX-Request": "true"})
    assert answer.status_code == HTTPStatus.FORBIDDEN
    _nothing_happened(world, tmp_path, answer)


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_sensitive_route_refuses_a_foreign_origin(world: ApiWorld, tmp_path: Path, route: str) -> None:
    browser = at_summary(world)
    headers = {
        **_FORM,
        "Origin": "https://evil.example",
        "HX-Request": "true",
        CSRF_HEADER: browser.client.cookies.get(CSRF_COOKIE, ""),
    }
    answer = browser.client.post(route, content="confirm_review=1", headers=headers)
    assert answer.status_code == HTTPStatus.FORBIDDEN
    _nothing_happened(world, tmp_path, answer)


@pytest.mark.parametrize("role", [Role.OPERATOR.value, Role.READ_ONLY.value])
@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_role_without_the_rights_is_refused_on_every_sensitive_route(
    world: ApiWorld, tmp_path: Path, route: str, role: str
) -> None:
    at_summary(world)
    world.services.database.execute("UPDATE app_users SET role = ? WHERE name = 'operator'", (role,))
    answer = Browser(world, "operator").post(route, confirm_review="1")
    assert answer.status_code == (HTTPStatus.FORBIDDEN if route in JSON_ROUTES else HTTPStatus.UNPROCESSABLE_ENTITY)
    assert "Not authorized" in answer.text or route in JSON_ROUTES
    _nothing_happened(world, tmp_path, answer)


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_an_api_key_cannot_use_a_sensitive_route(world: ApiWorld, tmp_path: Path, route: str) -> None:
    at_summary(world)
    admin = world.services.auth.authenticate_session(
        world.services.auth.login("root", LOGIN, source_ip="127.0.0.1").token
    )
    created = world.services.auth.create_api_key(admin, Role.ADMINISTRATOR, label="setup", reauth_password=LOGIN)
    client = TestClient(world.app, base_url=ORIGIN, raise_server_exceptions=False)
    headers = {**_FORM, "HX-Request": "true", "Authorization": f"Bearer {created.plaintext}"}
    answer = client.post(route, content="confirm_review=1", headers=headers, follow_redirects=False)
    assert answer.status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.SEE_OTHER}
    _nothing_happened(world, tmp_path, answer)


def test_the_primary_action_writes_the_files_and_reports_the_ordered_checklist(world: ApiWorld, tmp_path: Path) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    done = browser.post(ACTIVATE)
    assert done.status_code == HTTPStatus.OK
    body = done.json()
    assert [(item["name"], item["state"]) for item in body["items"]] == [
        ("configuration_written", "passed"),
        ("mail_server_reachable", "checking"),
        ("tls_configuration", "pending"),
        ("postmaster_authentication", "pending"),
    ]
    assert body["phase"] == "checking"
    assert body["error"] is None
    assert body["technical"] is None
    assert body["mail_server_running"] is False
    assert body["production_ready"] is False
    assert (tmp_path / "start" / "POSTMASTER_ADDRESS").is_file()
    polled = browser.get(PROGRESS)
    assert polled.status_code == HTTPStatus.OK
    assert polled.json()["finished"] is False
    assert polled.headers["cache-control"] == "no-store"


def test_activating_before_the_summary_names_cause_value_and_correction(world: ApiWorld) -> None:
    browser = Browser(world)
    answer = browser.post(ACTIVATE)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    error = answer.json()["error"]
    assert error["cause"]
    assert error["value"]
    assert "summary" in error["correction"]


def test_a_failed_write_is_reported_and_retried_through_the_routes(world: ApiWorld, tmp_path: Path) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    (tmp_path / "start").write_text("in the way")
    refused = browser.post(ACTIVATE)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert refused.json()["error"]["value"] == str(tmp_path)
    failed = browser.get(PROGRESS).json()
    assert failed["items"][0]["state"] == "failed"
    assert failed["phase"] == "action_required"
    assert failed["error"]["item"] == "configuration_written"
    assert failed["error"]["retry_sensible"] is True
    (tmp_path / "start").unlink()
    assert browser.post(RETRY).json()["items"][0]["state"] == "passed"


def test_the_progress_routes_need_the_rights(world: ApiWorld) -> None:
    to_step(Browser(world), "summary")
    assert Browser(world, "operator").get(PROGRESS).status_code == HTTPStatus.FORBIDDEN
    assert Browser(world, "operator").post(ACTIVATE).status_code == HTTPStatus.FORBIDDEN


def test_the_sensitive_setup_routes_need_a_session_and_no_password_confirmation(world: ApiWorld) -> None:
    browser = Browser(world)
    assert browser.get(SETUP).status_code == HTTPStatus.OK
    early_export = browser.post(f"{SETUP}/recovery/export")
    assert early_export.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert 'name="password"' not in early_export.text
    early_activation = browser.post(ACTIVATE)
    assert early_activation.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "step_up" not in early_activation.json()["error"]
    assert browser.post(f"{SETUP}/step-up", password=LOGIN).status_code == HTTPStatus.NOT_FOUND


# --- restart with the postmaster password lost -------------------------------------------------------------------
DIGEST = "sha256:" + "d" * 64
TYPED = "Typed-again-Pm-Passw0rd"


def database_bytes(world: ApiWorld, directory: Path) -> bytes:
    """Every row of the database as it is stored, taken as a backup copy."""
    target = directory / "copy.db"
    world.services.database.online_backup(target)
    return target.read_bytes()


class WebProbe:
    """Answers like the real probe: the login checks follow the password; the rest of DMS is healthy."""

    def __init__(self) -> None:
        self.mode = "up"

    def __call__(self, target: ProbeTarget) -> DeploymentObservation:
        if self.mode == "error":
            raise ProbeError
        now = datetime.now(UTC)
        cert = CertificateInfo((target.hostname,), now - timedelta(days=1), now + timedelta(days=30))
        login: dict[str, bool | None] = {
            "postmaster_exists": None,
            "login_accepted": None,
            "wrong_login_rejected": None,
        }
        if self.mode == "down":
            pass  # the real probe attempts no login while IMAPS does not answer
        elif target.postmaster_password == POSTMASTER_CREDENTIAL:
            login = {"postmaster_exists": True, "login_accepted": True, "wrong_login_rejected": True}
        elif target.postmaster_password is not None:
            login["login_accepted"] = False
        down = self.mode == "down"
        return DeploymentObservation(
            running=not down,
            version="17.0.0",
            image_digest=DIGEST,
            smtp=not down,
            imap=not down,
            smtp_certificate=cert,
            imap_certificate=cert,
            variables={"OVERRIDE_HOSTNAME": target.hostname},
            **login,
        )


@pytest.fixture
def restarted_world(tmp_path: Path) -> tuple[ApiWorld, WebProbe, Browser]:
    """The wizard was activated, then the manager restarted: new service objects, same data, no plaintext password."""
    built = build_world(users={"operator": Role.OPERATOR})
    first = attach(built)
    services = built.services
    probe = WebProbe()
    probe.mode = "down"  # the mail server is still starting when the manager restarts
    moment = [datetime.now(UTC)]
    options = ActivationOptions(
        artifact_dir=tmp_path,
        tls_dir=tmp_path / "tls",
        deployment_probe=probe,
        declared_version="17.0.0",
        declared_digest=DIGEST,
        verification_time=lambda: moment[0],
    )
    services.activation = ActivationService(services.database, services.auth, services.audit_log, first, options)
    browser = Browser(built)
    to_step(browser, "summary")
    assert browser.post(ACTIVATE).status_code == HTTPStatus.OK
    services.activation = ActivationService(
        services.database, services.auth, services.audit_log, attach(built), options
    )
    probe.mode = "up"
    moment[0] += timedelta(seconds=10)
    # The prompt follows a measurement that proved the server ready, so one poll comes first.
    assert browser.get(PROGRESS).status_code == HTTPStatus.OK
    return built, probe, browser


def test_after_a_restart_the_setup_page_asks_for_the_postmaster_password_and_is_not_verified(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    _, _, browser = restarted_world
    for page in (browser.get(SETUP).text, browser.get(f"{SETUP}/step").text):
        assert "data-login-prompt" in page
        assert LOGIN_PROMPT in page
        assert 'type="password"' in page
        assert "Verified" not in page
    progress = browser.get(PROGRESS).json()
    assert progress["login_needed"] is True
    assert progress["finished"] is False
    assert progress["production_ready"] is False
    assert progress["mail_server_running"] is False


@pytest.mark.parametrize(
    ("mode", "typed", "title"),
    [
        ("up", "wrong-typed-secret", "Authentication check failed"),
        ("down", POSTMASTER_CREDENTIAL, "Mail server not reachable"),
        ("error", POSTMASTER_CREDENTIAL, "Check could not run"),
    ],
)
def test_a_failed_login_check_shows_its_own_state_keeps_the_prompt_and_never_says_verified(
    restarted_world: tuple[ApiWorld, WebProbe, Browser], tmp_path: Path, mode: str, typed: str, title: str
) -> None:
    world, probe, browser = restarted_world
    probe.mode = mode
    answer = browser.post(LOGIN_CHECK, postmaster_password=typed)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert title in answer.text
    if mode == "up":
        assert "Trying again makes sense" in answer.text
    assert "data-login-prompt" in answer.text
    assert typed not in answer.text
    assert "Verified" not in answer.text
    assert browser.get(PROGRESS).json()["finished"] is False
    assert typed.encode() not in database_bytes(world, tmp_path)


def test_the_correct_password_gives_verified_and_the_prompt_goes_away(
    restarted_world: tuple[ApiWorld, WebProbe, Browser], tmp_path: Path
) -> None:
    world, _, browser = restarted_world
    answer = browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL)
    assert answer.status_code == HTTPStatus.OK
    assert "The postmaster login works" in answer.text
    assert "data-login-prompt" not in answer.text
    assert POSTMASTER_CREDENTIAL not in answer.text
    assert browser.get(PROGRESS).json()["finished"] is True
    assert "data-login-prompt" not in browser.get(f"{SETUP}/step").text
    assert POSTMASTER_CREDENTIAL.encode() not in database_bytes(world, tmp_path)


def test_the_dashboard_shows_verification_pending_and_links_to_the_setup_page_after_the_restart(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    _, _, browser = restarted_world
    page = browser.get("/ui/dashboard").text
    assert "overview-state-verification-pending" in page
    assert "overview-state-healthy" not in page
    assert 'href="/ui/setup"' in page
    assert "data-setup-open" not in page


GRACE = 120
TYPED = "not-the-password"
CONTRACT_KEYS = {
    "version",
    "phase",
    "timed_out",
    "finished",
    "retryable",
    "login_needed",
    "message",
    "window_remaining_seconds",
    "items",
    "error",
    "technical",
    "mail_server",
    "mail_server_running",
    "production_ready",
    "production_blockers",
    "advisories",
    "not_measured",
    "checks",
}


def _timed_world(tmp_path: Path, mode: str) -> tuple[ApiWorld, WebProbe, Browser, list[datetime], ActivationOptions]:
    built = build_world(users={"operator": Role.OPERATOR})
    probe = WebProbe()
    probe.mode = mode
    moment = [datetime.now(UTC)]
    options = ActivationOptions(
        artifact_dir=tmp_path,
        tls_dir=tmp_path / "tls",
        deployment_probe=probe,
        declared_version="17.0.0",
        declared_digest=DIGEST,
        verification_time=lambda: moment[0],
        grace_seconds=float(GRACE),
    )
    services = built.services
    services.activation = ActivationService(
        services.database, services.auth, services.audit_log, attach(built), options
    )
    browser = Browser(built)
    to_step(browser, "summary")
    assert browser.post(ACTIVATE).status_code == HTTPStatus.OK
    return built, probe, browser, moment, options


def _restart(built: ApiWorld, options: ActivationOptions) -> None:
    services = built.services
    services.activation = ActivationService(
        services.database, services.auth, services.audit_log, attach(built), options
    )


def test_a_starting_server_is_one_calm_contract_without_an_error(tmp_path: Path) -> None:
    _, _, browser, moment, _ = _timed_world(tmp_path, "down")
    moment[0] += timedelta(seconds=5)
    body = browser.get(PROGRESS).json()
    assert set(body) == CONTRACT_KEYS
    assert body["phase"] == "checking"
    assert [item["state"] for item in body["items"]] == ["passed", "waiting", "pending", "pending"]
    assert [item["label"] for item in body["items"]][:2] == ["Configuration written", "Mail server reachable"]
    assert body["items"][1]["detail"]
    assert body["error"] is None
    assert body["technical"] is None
    assert body["retryable"] is False
    assert 0 < body["window_remaining_seconds"] <= GRACE


def test_the_version_changes_only_with_what_the_admin_sees(tmp_path: Path) -> None:
    _, probe, browser, moment, _ = _timed_world(tmp_path, "down")
    versions = []
    for _ in range(3):
        moment[0] += timedelta(seconds=10)
        body = browser.get(PROGRESS).json()
        versions.append((body["version"], body["window_remaining_seconds"]))
    assert len({version for version, _ in versions}) == 1
    assert len({remaining for _, remaining in versions}) == len(versions)
    probe.mode = "up"
    moment[0] += timedelta(seconds=60)
    assert browser.get(PROGRESS).json()["version"] != versions[0][0]


def test_a_timeout_is_one_main_error_and_the_diagnostics_stay_in_the_technical_block(tmp_path: Path) -> None:
    _, _, browser, moment, _ = _timed_world(tmp_path, "down")
    moment[0] += timedelta(seconds=GRACE + 1)
    body = browser.get(PROGRESS).json()
    assert body["phase"] == "action_required"
    assert body["timed_out"] is True
    assert body["retryable"] is True
    assert body["window_remaining_seconds"] is None
    error = body["error"]
    assert error["item"] == "mail_server_reachable"
    assert error["retry_sensible"] is True
    assert error["cause"]
    assert error["value"]
    assert error["correction"]
    main = " ".join(str(error[key]) for key in ("cause", "value", "correction")) + body["message"]
    assert "docker" not in main
    assert any("docker compose ps" in line for line in body["technical"]["lines"])
    assert sum(item["state"] == "failed" for item in body["items"]) == 1


def test_a_reload_during_setup_rebuilds_the_same_progress_from_the_server_state(tmp_path: Path) -> None:
    built, probe, browser, moment, options = _timed_world(tmp_path, "down")
    moment[0] += timedelta(seconds=5)
    before = browser.get(PROGRESS).json()
    _restart(built, options)
    reloaded = Browser(built).get(PROGRESS).json()
    assert reloaded["items"] == before["items"]
    assert reloaded["version"] == before["version"]
    assert reloaded["phase"] == "checking"
    assert reloaded["error"] is None
    assert reloaded["window_remaining_seconds"] == before["window_remaining_seconds"]
    probe.mode = "up"
    moment[0] += timedelta(seconds=30)
    ready = Browser(built).get(PROGRESS).json()
    assert [item["state"] for item in ready["items"]] == ["passed", "passed", "passed", "action_required"]
    assert ready["phase"] == "action_required"
    assert ready["login_needed"] is True
    assert ready["window_remaining_seconds"] is None
    assert ready["error"] is None
    again = Browser(built).get(PROGRESS).json()
    assert again["version"] == ready["version"]


def test_the_contract_never_carries_a_password(restarted_world: tuple[ApiWorld, WebProbe, Browser]) -> None:
    _, _, browser = restarted_world
    wrong = browser.post(LOGIN_CHECK, postmaster_password=TYPED)
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    polled = browser.get(PROGRESS)
    assert TYPED not in polled.text
    assert POSTMASTER_CREDENTIAL not in polled.text
    assert polled.json()["login_needed"] is True
