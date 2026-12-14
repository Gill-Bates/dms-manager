#!/usr/bin/env python3
#
# tests/web/test_onboarding_activation_routes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The activation routes of the setup page and the take-over of a setup session started by another administrator."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.v17 import MANAGED_FILES
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.auth.roles import Role
from app.container import STARTING_POINT_ATTEMPTS, STARTING_POINT_PAUSE, create_starting_point
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER
from app.services.drift import PERMISSION_DECIDE, DriftError
from app.services.onboarding_activation import ACTIVATION_EVENT, ActivationOptions, ActivationService
from app.services.onboarding_progress import LOGIN_PROMPT
from app.services.onboarding_verification import DeploymentObservation, ProbeError, ProbeTarget
from app.services.ports import Actor, PermissionDeniedError
from app.services.tls_probe import CertificateInfo
from tests.api.support import LOGIN, ORIGIN, ApiWorld, build_world
from tests.executor_world import ExecutorWorld
from tests.web.test_onboarding import POSTMASTER_CREDENTIAL, SETUP, attach, to_step
from tests.web.test_views import Browser

if TYPE_CHECKING:
    from pathlib import Path

    from httpx2 import Response
ACTIVATE = f"{SETUP}/activate"
PROGRESS = f"{SETUP}/activation/progress"
RETRY = f"{SETUP}/activation/retry"
LOGIN_CHECK = f"{SETUP}/activation/postmaster-login"
WRONG_CREDENTIAL = "Not-The-Postmaster-1!"


def monitored(browser: Browser) -> Response:
    """One activation monitor step, then the read-only progress the page loads on the event-stream hint."""
    activation = browser.world.services.activation
    assert activation is not None
    activation.advance()
    return browser.get(PROGRESS)


def _toast(answer: Response) -> dict[str, str]:
    return json.loads(answer.headers["HX-Trigger"])["dms-toast"]


pytestmark = pytest.mark.usefixtures("executor_world")


@pytest.fixture
def world(executor_world: ExecutorWorld) -> ApiWorld:
    built = build_world(users={"operator": Role.OPERATOR})
    onboarding = attach(built)
    services = built.services
    services.activation = ActivationService(
        services.database,
        services.auth,
        services.audit_log,
        onboarding,
        ActivationOptions(artifact_dir=executor_world.paths.managed_dir, tls_dir=executor_world.paths.tls_dir),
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
        assert 'href="/ui/dashboard"' in page
        assert "data-activate>" not in page
        for abolished in ("reported_applied", "activate-dms", "I ran the activation command", "Restore previous"):
            assert abolished not in page


def _hints(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    emitted: list[str] = []
    monkeypatch.setattr(world.services.notifications, "emit", lambda *names: emitted.extend(names))
    return emitted


def test_activating_announces_one_hint_and_a_repeated_activation_announces_nothing(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted = _hints(world, monkeypatch)
    browser = at_summary(world)
    assert browser.post(ACTIVATE).status_code == HTTPStatus.OK
    assert emitted == [ACTIVATION_EVENT]
    emitted.clear()
    assert browser.post(ACTIVATE).status_code == HTTPStatus.OK
    assert emitted == []


def test_a_refused_activation_post_announces_nothing(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    emitted = _hints(world, monkeypatch)
    early = Browser(world)
    assert early.get(SETUP).status_code == HTTPStatus.OK
    assert early.post(ACTIVATE).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert early.post(RETRY).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert early.post(LOGIN_CHECK, postmaster_password=WRONG_CREDENTIAL).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    operator = Browser(world, "operator")
    for route in (ACTIVATE, RETRY):
        assert operator.post(route).status_code == HTTPStatus.FORBIDDEN
    refused = operator.post(LOGIN_CHECK, postmaster_password=WRONG_CREDENTIAL)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert emitted == []


def test_a_retry_announces_a_hint_only_when_it_changes_what_is_shown(
    restarted_world: tuple[ApiWorld, WebProbe, Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, browser = restarted_world
    emitted = _hints(world, monkeypatch)
    assert browser.post(RETRY).status_code == HTTPStatus.OK
    assert emitted == [ACTIVATION_EVENT]
    emitted.clear()
    assert browser.post(RETRY).status_code == HTTPStatus.OK
    assert emitted == []


def test_a_login_check_announces_a_hint_only_for_a_visible_change(
    restarted_world: tuple[ApiWorld, WebProbe, Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, browser = restarted_world
    emitted = _hints(world, monkeypatch)
    wrong = browser.post(LOGIN_CHECK, postmaster_password=WRONG_CREDENTIAL)
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    emitted.clear()
    again = browser.post(LOGIN_CHECK, postmaster_password=WRONG_CREDENTIAL)
    assert again.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert emitted == []
    assert browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL).status_code == HTTPStatus.OK
    assert emitted.count(ACTIVATION_EVENT) == 1
    emitted.clear()
    browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL)
    assert ACTIVATION_EVENT not in emitted


def test_a_failed_write_keeps_the_progress_page_with_a_retry(world: ApiWorld, executor_world: ExecutorWorld) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    accounts = executor_world.paths.managed_dir / "postfix-accounts.cf"
    accounts.unlink()
    accounts.symlink_to(executor_world.root / "elsewhere")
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
    assert "Step 1 of 5" in taken.text
    assert "wizard-identity" in taken.text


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


def _nothing_happened(world: ApiWorld, executor_world: ExecutorWorld, answer: Response) -> None:
    managed = executor_world.paths.managed_dir
    files = [path for path in managed.iterdir() if path.is_file()]
    assert sorted(path.name for path in files) == sorted(MANAGED_FILES)
    assert not any(path.read_bytes() for path in files)
    assert "backup_key" not in answer.text
    assert not world.services.database.query_all("SELECT 1 FROM desired_state_snapshots")


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_sensitive_route_refuses_a_request_without_a_session(
    world: ApiWorld, executor_world: ExecutorWorld, route: str
) -> None:
    at_summary(world)
    anonymous = TestClient(world.app, base_url=ORIGIN, raise_server_exceptions=False)
    answer = anonymous.post(
        route, content="confirm_review=1", headers={**_FORM, "HX-Request": "true"}, follow_redirects=False
    )
    assert answer.status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.SEE_OTHER}
    _nothing_happened(world, executor_world, answer)


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_sensitive_route_refuses_a_session_request_without_the_csrf_token(
    world: ApiWorld, executor_world: ExecutorWorld, route: str
) -> None:
    browser = at_summary(world)
    answer = browser.client.post(route, content="confirm_review=1", headers={**_FORM, "HX-Request": "true"})
    assert answer.status_code == HTTPStatus.FORBIDDEN
    _nothing_happened(world, executor_world, answer)


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_sensitive_route_refuses_a_foreign_origin(world: ApiWorld, executor_world: ExecutorWorld, route: str) -> None:
    browser = at_summary(world)
    headers = {
        **_FORM,
        "Origin": "https://evil.example",
        "HX-Request": "true",
        CSRF_HEADER: browser.client.cookies.get(CSRF_COOKIE, ""),
    }
    answer = browser.client.post(route, content="confirm_review=1", headers=headers)
    assert answer.status_code == HTTPStatus.FORBIDDEN
    _nothing_happened(world, executor_world, answer)


@pytest.mark.parametrize("role", [Role.OPERATOR.value, Role.READ_ONLY.value])
@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_a_role_without_the_rights_is_refused_on_every_sensitive_route(
    world: ApiWorld, executor_world: ExecutorWorld, route: str, role: str
) -> None:
    at_summary(world)
    world.services.database.execute("UPDATE app_users SET role = ? WHERE name = 'operator'", (role,))
    answer = Browser(world, "operator").post(route, confirm_review="1")
    assert answer.status_code == (HTTPStatus.FORBIDDEN if route in JSON_ROUTES else HTTPStatus.UNPROCESSABLE_ENTITY)
    if route not in JSON_ROUTES:
        assert _toast(answer)["title"] == "Not authorized"
    _nothing_happened(world, executor_world, answer)


@pytest.mark.parametrize("route", SENSITIVE_ROUTES)
def test_an_api_key_cannot_use_a_sensitive_route(world: ApiWorld, executor_world: ExecutorWorld, route: str) -> None:
    at_summary(world)
    admin = world.services.auth.authenticate_session(
        world.services.auth.login("root", LOGIN, source_ip="127.0.0.1").token
    )
    created = world.services.auth.create_api_key(admin, Role.ADMINISTRATOR, label="setup", reauth_password=LOGIN)
    client = TestClient(world.app, base_url=ORIGIN, raise_server_exceptions=False)
    headers = {**_FORM, "HX-Request": "true", "Authorization": f"Bearer {created.plaintext}"}
    answer = client.post(route, content="confirm_review=1", headers=headers, follow_redirects=False)
    assert answer.status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.SEE_OTHER}
    _nothing_happened(world, executor_world, answer)


def test_the_primary_action_writes_the_files_and_reports_the_ordered_checklist(
    world: ApiWorld, executor_world: ExecutorWorld
) -> None:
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
    assert (executor_world.paths.active / "POSTMASTER_ADDRESS").is_file()
    polled = monitored(browser)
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


def test_a_failed_write_is_reported_and_retried_through_the_routes(
    world: ApiWorld, executor_world: ExecutorWorld
) -> None:
    browser = Browser(world)
    to_step(browser, "summary")
    accounts = executor_world.paths.managed_dir / "postfix-accounts.cf"
    accounts.unlink()
    accounts.symlink_to(executor_world.root / "elsewhere")
    refused = browser.post(ACTIVATE)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert refused.json()["error"]["value"] == str(executor_world.paths.managed_dir)
    failed = monitored(browser).json()
    assert failed["items"][0]["state"] == "failed"
    assert failed["phase"] == "action_required"
    assert failed["error"]["item"] == "configuration_written"
    assert failed["error"]["retry_sensible"] is True
    accounts.unlink()
    accounts.touch(mode=0o640)
    assert browser.post(RETRY).json()["items"][0]["state"] == "passed"


def test_the_progress_routes_need_the_rights(world: ApiWorld) -> None:
    to_step(Browser(world), "summary")
    assert monitored(Browser(world, "operator")).status_code == HTTPStatus.FORBIDDEN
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
DIGEST = SHIPPED_RELEASE.digest


def database_bytes(world: ApiWorld, directory: Path) -> bytes:
    """Every row of the database as it is stored, taken as a backup copy."""
    target = directory / "copy.db"
    world.services.database.online_backup(target)
    return target.read_bytes()


class WebProbe:
    """Answers like the real probe: the login checks follow the password; the rest of DMS is healthy."""

    def __init__(self) -> None:
        self.mode = "up"
        self.calls = 0

    def __call__(self, target: ProbeTarget) -> DeploymentObservation:
        self.calls += 1
        if self.mode == "error":
            raise ProbeError
        now = datetime.now(UTC)
        cert = CertificateInfo((target.hostname,), now - timedelta(days=1), now + timedelta(days=30))
        login: dict[str, bool | None] = {
            "postmaster_exists": None,
            "login_accepted": None,
            "wrong_login_rejected": None,
        }
        down = self.mode == "down"
        if down:
            pass  # the real probe attempts no login while IMAPS does not answer
        elif target.postmaster_password == POSTMASTER_CREDENTIAL:
            login = {"postmaster_exists": True, "login_accepted": True, "wrong_login_rejected": True}
        elif target.postmaster_password is not None:
            login["login_accepted"] = False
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
def restarted_world(executor_world: ExecutorWorld) -> tuple[ApiWorld, WebProbe, Browser]:
    """The wizard was activated, then the manager restarted: new service objects, same data, no plaintext password."""
    managed, tls_dir = executor_world.paths.managed_dir, executor_world.paths.tls_dir
    built = build_world(users={"operator": Role.OPERATOR})
    first = attach(built)
    services = built.services
    probe = WebProbe()
    probe.mode = "down"  # the mail server is still starting when the manager restarts
    moment = [datetime.now(UTC)]
    options = ActivationOptions(
        artifact_dir=managed,
        tls_dir=tls_dir,
        deployment_probe=probe,
        declared_version="17.0.0",
        declared_digest=DIGEST,
        verification_time=lambda: moment[0],
        on_verified=lambda actor, address, recorder: create_starting_point(services.drift, actor, address, recorder),
    )
    services.activation = ActivationService(services.database, services.auth, services.audit_log, first, options)
    browser = Browser(built)
    to_step(browser, "summary")
    assert browser.post(ACTIVATE).status_code == HTTPStatus.OK
    _restart(built, options)
    probe.mode = "up"
    moment[0] += timedelta(seconds=10)
    # The prompt follows a measurement that proved the server ready, so one poll comes first.
    assert monitored(browser).status_code == HTTPStatus.OK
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
    progress = monitored(browser).json()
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
    # A refusal is an error toast (422); an unreachable or failed check is a warning toast (200), never inline.
    assert answer.status_code == (HTTPStatus.UNPROCESSABLE_ENTITY if mode == "up" else HTTPStatus.OK)
    toast = _toast(answer)
    assert toast["title"] == title
    assert title not in answer.text
    if mode == "up":
        assert "Trying again makes sense" in toast["text"]
    assert "data-login-prompt" in answer.text
    assert typed not in answer.text
    assert "Verified" not in answer.text
    assert monitored(browser).json()["finished"] is False
    assert typed.encode() not in database_bytes(world, tmp_path)


def test_the_correct_password_gives_verified_and_the_prompt_goes_away(
    restarted_world: tuple[ApiWorld, WebProbe, Browser], tmp_path: Path
) -> None:
    world, _, browser = restarted_world
    answer = browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL)
    assert answer.status_code == HTTPStatus.OK
    toast = _toast(answer)
    assert (toast["kind"], toast["title"]) == ("success", "Verified")
    assert "The postmaster login works" not in answer.text
    assert "data-login-prompt" not in answer.text
    assert POSTMASTER_CREDENTIAL not in answer.text
    assert monitored(browser).json()["finished"] is True
    assert "data-login-prompt" not in browser.get(f"{SETUP}/step").text
    assert POSTMASTER_CREDENTIAL.encode() not in database_bytes(world, tmp_path)


def test_the_dashboard_shows_verification_pending_and_links_to_the_setup_page_after_the_restart(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    _, _, browser = restarted_world
    page = browser.get("/ui/dashboard").text
    assert 'data-overview-state="verification_pending"' in page
    assert 'data-overview-state="healthy"' not in page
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


def _timed_world(
    executor_world: ExecutorWorld, mode: str, *, baseline: bool = False
) -> tuple[ApiWorld, WebProbe, Browser, list[datetime], ActivationOptions]:
    managed, tls_dir = executor_world.paths.managed_dir, executor_world.paths.tls_dir
    built = build_world(users={"operator": Role.OPERATOR})
    probe = WebProbe()
    probe.mode = mode
    moment = [datetime.now(UTC)]
    options = ActivationOptions(
        artifact_dir=managed,
        tls_dir=tls_dir,
        deployment_probe=probe,
        declared_version="17.0.0",
        declared_digest=DIGEST,
        verification_time=lambda: moment[0],
        grace_seconds=float(GRACE),
    )
    services = built.services
    if baseline:
        options = replace(
            options,
            on_verified=lambda actor, address, recorder: create_starting_point(
                services.drift, actor, address, recorder
            ),
        )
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


def test_a_starting_server_is_one_calm_contract_without_an_error(executor_world: ExecutorWorld) -> None:
    _, _, browser, moment, _ = _timed_world(executor_world, "down")
    moment[0] += timedelta(seconds=5)
    body = monitored(browser).json()
    assert set(body) == CONTRACT_KEYS
    assert body["phase"] == "checking"
    assert [item["state"] for item in body["items"]] == ["passed", "waiting", "pending", "pending"]
    assert [item["label"] for item in body["items"]][:2] == ["Configuration written", "Mail server reachable"]
    assert body["items"][1]["detail"]
    assert body["error"] is None
    assert body["technical"] is None
    assert body["retryable"] is False
    assert 0 < body["window_remaining_seconds"] <= GRACE


def test_the_version_changes_only_with_what_the_admin_sees(executor_world: ExecutorWorld) -> None:
    _, probe, browser, moment, _ = _timed_world(executor_world, "down")
    versions = []
    for _ in range(3):
        moment[0] += timedelta(seconds=10)
        body = monitored(browser).json()
        versions.append((body["version"], body["window_remaining_seconds"]))
    assert len({version for version, _ in versions}) == 1
    assert len({remaining for _, remaining in versions}) == len(versions)
    probe.mode = "up"
    moment[0] += timedelta(seconds=60)
    assert monitored(browser).json()["version"] != versions[0][0]


def test_a_timeout_is_one_main_error_and_the_diagnostics_stay_in_the_technical_block(
    executor_world: ExecutorWorld,
) -> None:
    _, _, browser, moment, _ = _timed_world(executor_world, "down")
    moment[0] += timedelta(seconds=GRACE + 1)
    body = monitored(browser).json()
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


def test_a_reload_during_setup_rebuilds_the_same_progress_from_the_server_state(executor_world: ExecutorWorld) -> None:
    built, probe, browser, moment, options = _timed_world(executor_world, "down")
    moment[0] += timedelta(seconds=5)
    before = monitored(browser).json()
    _restart(built, options)
    reloaded = monitored(Browser(built)).json()
    assert reloaded["items"] == before["items"]
    assert reloaded["version"] == before["version"]
    assert reloaded["phase"] == "checking"
    assert reloaded["error"] is None
    assert reloaded["window_remaining_seconds"] == before["window_remaining_seconds"]
    probe.mode = "up"
    moment[0] += timedelta(seconds=30)
    ready = monitored(Browser(built)).json()
    assert [item["state"] for item in ready["items"]] == ["passed", "passed", "passed", "action_required"]
    assert ready["phase"] == "action_required"
    assert ready["login_needed"] is True
    assert ready["window_remaining_seconds"] is None
    assert ready["error"] is None
    again = monitored(Browser(built)).json()
    assert again["version"] == ready["version"]


def test_a_progress_read_with_a_due_measurement_probes_nothing_and_writes_nothing(
    executor_world: ExecutorWorld,
) -> None:
    world, probe, browser, moment, _ = _timed_world(executor_world, "down")
    world.services.activation.advance()
    probe.mode = "up"
    moment[0] += timedelta(seconds=60)
    calls = probe.calls
    stored = "SELECT key, value FROM settings_values"
    record, audit = world.rows(stored), world.rows("SELECT * FROM audit_log")
    for _ in range(3):
        answer = browser.get(PROGRESS)
        assert answer.status_code == HTTPStatus.OK
    assert answer.json()["finished"] is False
    assert probe.calls == calls
    assert world.rows(stored) == record
    assert world.rows("SELECT * FROM audit_log") == audit
    assert snapshot_rows(world) == []  # neither a starting point nor a baseline


def test_the_contract_never_carries_a_password(restarted_world: tuple[ApiWorld, WebProbe, Browser]) -> None:
    _, _, browser = restarted_world
    wrong = browser.post(LOGIN_CHECK, postmaster_password=TYPED)
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    polled = monitored(browser)
    assert TYPED not in polled.text
    assert POSTMASTER_CREDENTIAL not in polled.text
    assert polled.json()["login_needed"] is True


WRONG_TYPED = "wrong-typed-secret"


def snapshot_rows(world: ApiWorld) -> list[dict[str, object]]:
    return world.rows("SELECT origin, actor FROM desired_state_snapshots")


def test_a_verified_setup_creates_the_starting_point_and_changes_can_then_be_prepared(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    world, _, browser = restarted_world
    assert snapshot_rows(world) == []

    answer = browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL)

    assert answer.status_code == HTTPStatus.OK
    assert _toast(answer)["title"] == "Verified"
    assert snapshot_rows(world) == [{"origin": "bootstrap", "actor": "root"}]
    audit = world.rows("SELECT result, target FROM audit_log WHERE action = 'drift.bootstrap'")
    assert audit == [{"result": "success", "target": "onboarding"}]
    actor = world.services.auth.login("root", LOGIN).principal.actor
    change_set = world.services.staging.create_change_set(actor)
    world.services.staging.stage_change(actor, change_set.id, "spam.greylisting.enabled", True)
    package = world.services.engine.prepare(actor, change_set.id)
    assert package.preflight is not None
    assert "not_initialized" not in package.preflight.codes()
    assert monitored(browser).json()["finished"] is True
    assert monitored(browser).status_code == HTTPStatus.OK
    assert snapshot_rows(world) == [{"origin": "bootstrap", "actor": "root"}]  # a read adds no revision
    assert len(world.rows("SELECT id FROM audit_log WHERE action = 'drift.bootstrap'")) == 1


def test_a_setup_that_is_not_verified_creates_no_starting_point(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    world, _, browser = restarted_world
    browser.post(LOGIN_CHECK, postmaster_password=WRONG_TYPED)
    assert monitored(browser).status_code == HTTPStatus.OK
    assert snapshot_rows(world) == []


def test_foreign_mailboxes_keep_the_starting_point_out_and_the_wizard_answer_unchanged(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    world, _, browser = restarted_world
    world.adapter.state.mailboxes["eve@example.org"] = {"password_hash": "$6$x$y", "quota_bytes": None}

    answer = browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL)

    assert answer.status_code == HTTPStatus.OK
    assert _toast(answer)["title"] == "Verified"
    assert snapshot_rows(world) == []
    assert world.rows("SELECT id FROM audit_log WHERE action LIKE 'drift.bootstrap%'") == []
    admin = world.services.auth.login("root", LOGIN).principal
    assert world.services.activation.starting_point_refusal(admin) == "foreign_configuration"


def audit_of_baseline(world: ApiWorld) -> list[dict[str, object]]:
    return world.rows("SELECT actor, result, source_ip FROM audit_log WHERE action = 'drift.bootstrap'")


def test_the_automatic_baseline_is_audited_as_the_monitor_and_names_the_authorizing_administrator(
    executor_world: ExecutorWorld,
) -> None:
    world, _, browser, moment, _ = _timed_world(executor_world, "up", baseline=True)
    moment[0] += timedelta(seconds=10)
    assert monitored(browser).json()["finished"] is True
    assert snapshot_rows(world) == [{"origin": "bootstrap", "actor": "root"}]
    assert audit_of_baseline(world) == [
        {"actor": "system:activation-monitor", "result": "success; authorized by root", "source_ip": None}
    ]
    assert len(audit_of_baseline(world)) == 1


def test_a_baseline_written_by_an_administrator_action_keeps_the_administrator_attribution(
    restarted_world: tuple[ApiWorld, WebProbe, Browser],
) -> None:
    world, _, browser = restarted_world
    assert browser.post(LOGIN_CHECK, postmaster_password=POSTMASTER_CREDENTIAL).status_code == HTTPStatus.OK
    (row,) = audit_of_baseline(world)
    assert (row["actor"], row["result"]) == ("root", "success")


def test_a_missing_baseline_permission_is_refused_traceably_and_shown_as_a_blocker(
    executor_world: ExecutorWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, browser, moment, _ = _timed_world(executor_world, "up", baseline=True)
    auth = world.services.auth
    require = auth.require

    def without_decide(actor: Actor, permission: str) -> None:
        if permission == PERMISSION_DECIDE:
            raise PermissionDeniedError(actor.name, permission)
        require(actor, permission)

    monkeypatch.setattr(auth, "require", without_decide)
    moment[0] += timedelta(seconds=10)
    body = monitored(browser).json()
    assert body["finished"] is True
    assert body["production_ready"] is False
    assert any("No starting point was saved" in blocker for blocker in body["production_blockers"])
    assert snapshot_rows(world) == []
    assert audit_of_baseline(world) == [
        {"actor": "system:activation-monitor", "result": "denied; authorized by root", "source_ip": None}
    ]
    refusals = world.rows("SELECT actor, result FROM audit_log WHERE action = 'onboarding.activation.starting_point'")
    assert refusals == [
        {"actor": "system:activation-monitor", "result": "refused: permission_denied; authorized by root"}
    ]


def test_the_starting_point_reads_only_after_a_fresh_version_check() -> None:
    # On the test host the cached lock still said "unreachable" at verification, so every inventory read was refused.
    calls: list[str] = []

    class Drift:
        def initialize_after_onboarding(self, actor: Actor, mailboxes: set[str], *, recorder: str | None) -> None:
            assert (actor.name, mailboxes, recorder) == ("admin", {"postmaster@example.org"}, None)
            calls.append("initialize")

    def refresh() -> None:
        calls.append("refresh")

    actor = Actor("admin", "203.0.113.1")
    assert create_starting_point(Drift(), actor, "postmaster@example.org", refresh_version=refresh) is None  # type: ignore[arg-type]
    assert calls == ["refresh", "initialize"]


def test_a_failing_version_refresh_still_attempts_the_starting_point() -> None:
    calls: list[str] = []

    class Drift:
        def initialize_after_onboarding(self, actor: Actor, mailboxes: set[str], *, recorder: str | None) -> None:
            assert (actor.name, mailboxes, recorder) == ("admin", {"postmaster@example.org"}, None)
            calls.append("initialize")

    def refresh() -> None:
        message = "probe crashed"
        raise RuntimeError(message)

    actor = Actor("admin", "203.0.113.1")
    assert create_starting_point(Drift(), actor, "postmaster@example.org", refresh_version=refresh) is None  # type: ignore[arg-type]
    assert calls == ["initialize"]


def test_an_incomplete_reading_is_retried_after_a_fresh_version_check_with_a_growing_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    pauses: list[float] = []
    monkeypatch.setattr("app.container.time.sleep", pauses.append)

    class Drift:
        def initialize_after_onboarding(self, *_args: object, **_kwargs: object) -> None:
            calls.append("initialize")
            if calls.count("initialize") < STARTING_POINT_ATTEMPTS:
                raise DriftError("actual_incomplete", "the actual state is not fully readable")

    def refresh() -> None:
        calls.append("refresh")

    actor = Actor("admin", "203.0.113.1")
    result = create_starting_point(
        Drift(),  # type: ignore[arg-type]
        actor,
        "postmaster@example.org",
        refresh_version=refresh,
    )
    assert result is None
    assert calls == ["refresh", "initialize", "refresh", "initialize", "refresh", "initialize"]
    assert pauses == [STARTING_POINT_PAUSE, 2 * STARTING_POINT_PAUSE]


def test_a_persistently_incomplete_reading_is_refused_after_the_bounded_tries_and_other_codes_are_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.container.time.sleep", lambda _: None)
    attempts = {"actual_incomplete": 0, "foreign_configuration": 0}

    def drift(code: str) -> Any:
        class Drift:
            def initialize_after_onboarding(self, *_args: object, **_kwargs: object) -> None:
                attempts[code] += 1
                raise DriftError(code, "refused")

        return Drift()

    actor = Actor("admin", "203.0.113.1")
    assert create_starting_point(drift("actual_incomplete"), actor, "p@example.org") == ("actual_incomplete")
    assert create_starting_point(drift("foreign_configuration"), actor, "p@example.org") == ("foreign_configuration")
    assert attempts == {"actual_incomplete": STARTING_POINT_ATTEMPTS, "foreign_configuration": 1}
