#!/usr/bin/env python3
#
# tests/services/test_onboarding_activation.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Wizard activation: initial provisioning, change set, external apply, rights, backup, audit, no faked success."""

from __future__ import annotations

import asyncio
import gc
import inspect
import json
import logging
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from passlib.hash import sha512_crypt

from app.adapters.formats import ACCOUNTS_FORMAT
from app.adapters.v17.start_set import v17_start_settings
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.api.events import EventBus, LiveEvent, StreamTiming, format_frame, stream_frames
from app.auth.roles import Role
from app.container import Services
from app.db.sqlite.repositories import DesiredStateRepository, SettingsRepository
from app.services.notifications import ChangeNotifications
from app.services.onboarding import OnboardingError, OnboardingErrorCode, OnboardingOptions, OnboardingService
from app.services.onboarding_activation import (
    ACTIVATION_EVENT,
    MONITOR_ACTOR,
    ActivationError,
    ActivationErrorCode,
    ActivationOptions,
    ActivationService,
    ActivationState,
    LoginOutcome,
    RunningFacts,
)
from app.services.onboarding_tls import TlsInput, TlsMode
from app.services.onboarding_verification import (
    CheckName,
    CheckResult,
    DeploymentObservation,
    ProbeError,
    ProbeTarget,
)
from app.services.ports import Actor, PermissionDeniedError
from app.services.staging import STATUS_STAGED
from app.services.tls_probe import CertificateInfo
from tests.auth.support import GOOD_LOGIN, World, build_world
from tests.executor_world import ExecutorWorld
from tests.services.doubles import build_staging
from tests.services.test_onboarding import DOMAIN, HOSTNAME, POSTMASTER_CREDENTIAL, identity
from tests.services.test_onboarding_tls import ca_file, existing, issue

if TYPE_CHECKING:
    from pathlib import Path

    from app.auth.service import Principal
    from app.services.onboarding_progress import ActivationProgress

POSTMASTER = f"postmaster@{DOMAIN}"
START = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
CLOCK = [START]


def late() -> None:
    """Move past the start window, in which a missing or differing value only means the server is still starting."""
    CLOCK[0] = START + timedelta(hours=1)


PRIVATE_MODE = 0o400


@dataclass
class Rig:
    world: World
    onboarding: OnboardingService
    activation: ActivationService
    directory: Path
    executor: ExecutorWorld
    facts: dict[str, RunningFacts | None]
    starting_points: list[str] = field(default_factory=list)
    refusal: list[str | None] = field(default_factory=lambda: [None])

    @property
    def admin(self) -> Principal:
        return self.world.admin


@pytest.fixture
def rig(executor_world: ExecutorWorld) -> Rig:
    world = build_world()
    onboarding = OnboardingService(world.database, world.auth, world.audit, lambda: "fresh", world.clock).with_options(
        OnboardingOptions()
    )
    facts: dict[str, RunningFacts | None] = {"now": None}
    CLOCK[0] = START
    calls: list[str] = []
    refusal: list[str | None] = [None]

    def starting_point(_actor: object, address: str, _recorder: str | None = None) -> str | None:
        calls.append(address)
        return refusal[0]

    activation = ActivationService(
        world.database,
        world.auth,
        world.audit,
        onboarding,
        ActivationOptions(
            executor_world.paths.managed_dir,
            staging=build_staging(world.database),
            probe=lambda: facts["now"],
            clock=world.clock,
            tls_dir=executor_world.paths.tls_dir,
            verification_time=lambda: CLOCK[0],
            on_verified=starting_point,
        ),
    )
    return Rig(world, onboarding, activation, executor_world.paths.managed_dir, executor_world, facts, calls, refusal)


def observe(service: ActivationService, principal: Principal) -> ActivationProgress:
    """One step of the activation monitor, then the read-only progress a browser would load."""
    service.advance()
    return service.progress(principal)


def confirm(rig: Rig, tls: TlsInput | None = None) -> None:
    rig.onboarding.start(rig.admin)
    rig.onboarding.submit_identity(rig.admin, identity())
    rig.onboarding.submit_tls(rig.admin, tls or TlsInput(mode=TlsMode.SELF_SIGNED))
    record = rig.onboarding._load()  # noqa: SLF001 - the recovery step needs the key ring, which is not under test here
    assert record is not None
    rig.onboarding._store({**record, "step": "confirmed"})  # noqa: SLF001


def expected_variables() -> dict[str, str]:
    return v17_start_settings(ssl_type="manual", postmaster=POSTMASTER, hostname=HOSTNAME)


def matching_facts() -> RunningFacts:
    return RunningFacts(variables=dict(expected_variables()), smtp=True, imap=True)


def values_dir(rig: Rig) -> Path:
    return rig.executor.paths.active


def audit_results(rig: Rig, action: str) -> list[str]:
    return [row["result"] for row in rig.world.audit_rows(action)]


# --- initial provisioning ----------------------------------------------------------------------------------------


def test_initial_provisioning_writes_the_start_values_and_waits_for_the_start(rig: Rig) -> None:
    confirm(rig)
    status = rig.activation.generate(rig.admin)
    written = {path.name: path.read_text() for path in values_dir(rig).iterdir()}
    assert written == expected_variables()
    assert status.state is ActivationState.STARTING
    assert status.restart_required is True
    assert status.operation == "start-dms"
    assert rig.executor.link.setup_marker.is_file()
    assert rig.onboarding.offer().offered
    assert rig.onboarding.progress(rig.admin).step.value == "confirmed"
    assert DesiredStateRepository(rig.world.database).latest() is None


def supplied_certificate() -> TlsInput:
    authority = issue("Test Root CA", ca=True, valid=(timedelta(days=-4), timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(timedelta(days=-4), timedelta(days=90)))
    return existing(leaf, authority)


def test_an_existing_certificate_is_activated_and_the_start_set_points_at_it(rig: Rig) -> None:
    data = supplied_certificate()
    confirm(rig, data)
    rig.activation.generate(rig.admin)
    written = {path.name: path.read_text() for path in values_dir(rig).iterdir()}
    assert written["SSL_TYPE"] == "manual"
    assert written["SSL_CERT_PATH"] == "/etc/dms-certs/fullchain.pem"
    assert written["SSL_KEY_PATH"] == "/etc/dms-certs/privkey.pem"
    assert (rig.executor.paths.tls_dir / "privkey.pem").stat().st_mode & 0o777 == PRIVATE_MODE
    assert data.private_key_pem.get_secret_value().splitlines()[1] not in "".join(written.values())


def test_activation_refuses_when_the_taken_over_certificate_vanished(rig: Rig) -> None:
    confirm(rig, supplied_certificate())
    (rig.executor.paths.tls_dir / "privkey.pem").unlink()
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.ARTIFACT_UNWRITABLE
    assert not (values_dir(rig) / "OVERRIDE_HOSTNAME").exists()


def test_a_generated_file_alone_is_never_reported_as_applied(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    assert rig.activation.status(rig.admin).state is ActivationState.STARTING
    assert rig.activation.verify(rig.admin).state is ActivationState.STARTING


def test_generating_before_the_confirmation_is_refused_and_writes_nothing(rig: Rig) -> None:
    rig.onboarding.start(rig.admin)
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.NOT_CONFIRMED
    assert not any(values_dir(rig).iterdir())


def test_an_unsafe_target_fails_without_touching_it_and_says_so(rig: Rig, tmp_path: Path) -> None:
    confirm(rig)
    outside = tmp_path / "elsewhere"
    outside.write_text("keep")
    (rig.directory / "postfix-accounts.cf").unlink()
    (rig.directory / "postfix-accounts.cf").symlink_to(outside)
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.ARTIFACT_UNWRITABLE
    assert outside.read_text() == "keep"
    assert rig.activation.status(rig.admin).state is ActivationState.FAILED
    assert audit_results(rig, "onboarding.activation.generate")[-1].startswith("failed")


def test_a_matching_declared_release_lets_the_activation_start(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": None}, declared_version=SHIPPED_RELEASE.version)
    assert service.generate(rig.admin).state is ActivationState.STARTING
    assert (values_dir(rig) / "OVERRIDE_HOSTNAME").exists()


@pytest.mark.parametrize(
    ("options", "named"),
    [
        ({"declared_version": "16.9.9"}, ("16.9.9", SHIPPED_RELEASE.version)),
        ({"declared_digest": "sha256:" + "d" * 64}, ("d" * 64, SHIPPED_RELEASE.digest)),
        ({"declared_digest": None}, ("digest none", SHIPPED_RELEASE.digest)),
    ],
)
def test_a_mismatching_declared_release_stops_before_any_start_file_is_written(
    rig: Rig, options: dict[str, object], named: tuple[str, str]
) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": None}, **options)
    with pytest.raises(ActivationError) as caught:
        service.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.VERSION_MISMATCH
    assert all(part in caught.value.cause for part in named)
    assert not any(values_dir(rig).iterdir())
    assert not rig.executor.link.setup_marker.exists()
    assert service.status(rig.admin).state is ActivationState.FAILED
    failing = service.progress(rig.admin).error
    assert failing is not None
    problem = failing.problem
    assert problem is not None
    assert all(part in problem.cause for part in named)


# --- rights ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.OPERATOR.value, Role.READ_ONLY.value])
def test_a_user_without_the_rights_cannot_activate(rig: Rig, role: str) -> None:
    confirm(rig)
    rig.world.add_user("limited", role)
    with pytest.raises(PermissionDeniedError):
        rig.activation.generate(rig.world.login("limited"))
    assert not any(values_dir(rig).iterdir())
    assert "denied: permission" in audit_results(rig, "onboarding.activation.generate")


def test_a_second_user_cannot_activate_the_session_of_another(rig: Rig) -> None:
    confirm(rig)
    rig.world.add_user("second", Role.ADMINISTRATOR.value)
    with pytest.raises(OnboardingError) as caught:
        rig.activation.generate(rig.world.login("second"))
    assert caught.value.code is OnboardingErrorCode.NOT_OWNER


@pytest.mark.parametrize("action", ["retry", "verify", "postmaster_login"])
def test_activation_mutations_require_the_onboarding_owner(rig: Rig, action: str) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.world.add_user("second", Role.ADMINISTRATOR.value)
    before = stored_record(rig)
    other = rig.world.login("second")

    with pytest.raises(OnboardingError) as caught:
        if action == "retry":
            rig.activation.retry(other)
        elif action == "verify":
            rig.activation.verify(other)
        else:
            rig.activation.check_postmaster_login(other, POSTMASTER_CREDENTIAL)

    assert caught.value.code is OnboardingErrorCode.NOT_OWNER
    assert stored_record(rig) == before


def test_activation_owner_check_follows_explicit_onboarding_takeover(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.world.add_user("second", Role.ADMINISTRATOR.value)
    other = rig.world.login("second")
    rig.world.clock.advance(minutes=31)
    rig.onboarding.take_over(other)

    with pytest.raises(OnboardingError) as caught:
        rig.activation.retry(rig.admin)

    assert caught.value.code is OnboardingErrorCode.NOT_OWNER
    assert rig.activation.retry(other).phase.value == "checking"


def test_activation_owner_is_still_required_if_a_snapshot_appears_during_the_wizard(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    seed_snapshot(rig)
    rig.world.add_user("second", Role.ADMINISTRATOR.value)

    with pytest.raises(OnboardingError) as caught:
        rig.activation.verify(rig.world.login("second"))

    assert caught.value.code is OnboardingErrorCode.NOT_OWNER


# --- verification ------------------------------------------------------------------------------------------------


def test_verification_without_a_probe_never_succeeds(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.STARTING
    assert status.unknown


def test_an_unobservable_value_keeps_the_wait(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    facts = matching_facts()
    rig.facts["now"] = RunningFacts(variables=facts.variables, smtp=True, imap=None)
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.STARTING
    assert "imap" in status.unknown


def test_a_known_mismatch_inside_the_start_window_keeps_waiting(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = RunningFacts(
        variables={**expected_variables(), "OVERRIDE_HOSTNAME": "mx.other.de"}, smtp=True, imap=True
    )
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.STARTING
    assert "OVERRIDE_HOSTNAME" in status.mismatches


def test_a_mismatch_after_the_start_window_fails_and_names_the_variable(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = RunningFacts(
        variables={**expected_variables(), "OVERRIDE_HOSTNAME": "mx.other.de"}, smtp=True, imap=True
    )
    late()
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.FAILED
    assert status.mismatches == ("OVERRIDE_HOSTNAME",)


def test_a_service_that_does_not_answer_is_a_failure_after_the_start_window(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = RunningFacts(variables=expected_variables(), smtp=False, imap=True)
    late()
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.FAILED
    assert "smtp" in status.mismatches


def test_only_the_observed_running_configuration_marks_the_activation_verified(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = matching_facts()
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.VERIFIED
    assert DesiredStateRepository(rig.world.database).latest() is None
    assert rig.activation.status(rig.admin).state is ActivationState.VERIFIED


def test_retry_refuses_to_reset_a_verified_activation(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = matching_facts()
    rig.activation.verify(rig.admin)
    before = rig.activation.status(rig.admin)

    with pytest.raises(ActivationError) as caught:
        rig.activation.retry(rig.admin)

    assert caught.value.code is ActivationErrorCode.ALREADY_VERIFIED
    assert rig.activation.status(rig.admin) == before


def test_a_verified_activation_creates_the_starting_point_without_another_wizard_request(rig: Rig) -> None:
    calls = rig.starting_points
    confirm(rig)
    rig.activation.generate(rig.admin)
    assert calls == []
    rig.facts["now"] = matching_facts()
    rig.activation.verify(rig.admin)
    assert calls == [POSTMASTER]
    observe(rig.activation, rig.admin)
    observe(rig.activation, rig.admin)
    assert calls == [POSTMASTER]  # the transition fires once; later reads create nothing
    assert rig.activation.starting_point_refusal(rig.admin) is None


def test_a_refused_starting_point_is_stored_audited_and_not_retried_by_polling(rig: Rig) -> None:
    calls = rig.starting_points
    rig.refusal[0] = "foreign_configuration"
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = matching_facts()
    rig.activation.verify(rig.admin)
    observe(rig.activation, rig.admin)
    assert calls == [POSTMASTER]
    assert rig.activation.starting_point_refusal(rig.admin) == "foreign_configuration"
    assert "refused: foreign_configuration" in audit_results(rig, "onboarding.activation.starting_point")
    rig.world.add_user("limited", Role.READ_ONLY.value)
    with pytest.raises(PermissionDeniedError):
        rig.activation.starting_point_refusal(rig.world.login("limited"))


def test_concurrent_verify_and_login_checks_never_measure_at_the_same_time(rig: Rig) -> None:
    confirm(rig)
    entered = threading.Event()
    release = threading.Event()
    overlap = threading.Event()
    lock = threading.Lock()
    running = {"now": 0, "peak": 0}

    def probe(_target: ProbeTarget) -> DeploymentObservation:
        with lock:
            running["now"] += 1
            running["peak"] = max(running["peak"], running["now"])
            if running["now"] > 1:
                overlap.set()
        entered.set()
        release.wait(timeout=5)
        with lock:
            running["now"] -= 1
        return deep_observation()

    service = deep_service(rig, {"now": None}, deployment_probe=probe)
    service.generate(rig.admin)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(service.verify, rig.admin)
        assert entered.wait(timeout=5)
        others = [
            pool.submit(service.verify, rig.admin),
            pool.submit(service.check_postmaster_login, rig.admin, POSTMASTER_CREDENTIAL),
        ]
        overlap.wait(timeout=0.5)  # deliberate window: gives a second probe the chance to overlap the first
        release.set()
        for future in [first, *others]:
            future.result(timeout=10)
    assert running["peak"] == 1


def test_stale_monitor_measurement_cannot_overwrite_a_newer_worker_result(rig: Rig) -> None:
    at_summary(rig)
    entered = threading.Event()
    release = threading.Event()

    def stale_probe(_target: ProbeTarget) -> DeploymentObservation:
        entered.set()
        assert release.wait(timeout=5)
        return deep_observation(**DOWN)

    stale_worker = deep_service(rig, {"now": None}, deployment_probe=stale_probe, not_measured=NO_MEASURED)
    current_worker = counting_service(rig, CountingProbe(deep_observation()))
    stale_worker.activate(rig.admin)

    with ThreadPoolExecutor(max_workers=1) as pool:
        stale = pool.submit(stale_worker.advance)
        assert entered.wait(timeout=5)
        at(31)
        assert current_worker.advance() is True
        release.set()
        stale.result(timeout=10)

    assert stored_record(rig)["state"] == ActivationState.VERIFIED.value
    assert current_worker.status(rig.admin).state is ActivationState.VERIFIED


def test_a_stale_postmaster_login_result_does_not_replace_a_retry(rig: Rig) -> None:
    at_summary(rig)
    entered = threading.Event()
    release = threading.Event()

    def stale_probe(_target: ProbeTarget) -> DeploymentObservation:
        entered.set()
        assert release.wait(timeout=5)
        return deep_observation()

    stale_worker = deep_service(rig, {"now": None}, deployment_probe=stale_probe, not_measured=NO_MEASURED)
    current_worker = counting_service(rig, CountingProbe(deep_observation(**DOWN)))
    stale_worker.activate(rig.admin)

    with ThreadPoolExecutor(max_workers=1) as pool:
        stale = pool.submit(stale_worker.check_postmaster_login, rig.admin, POSTMASTER_CREDENTIAL)
        assert entered.wait(timeout=5)
        current_worker.retry(rig.admin)
        release.set()
        assert stale.result(timeout=10) is LoginOutcome.NOT_MEASURED

    record = stored_record(rig)
    assert record["state"] == ActivationState.STARTING.value
    assert record["login_proven"] is False


def test_verification_needs_a_generated_artifact(rig: Rig) -> None:
    confirm(rig)
    rig.facts["now"] = matching_facts()
    with pytest.raises(ActivationError) as caught:
        rig.activation.verify(rig.admin)
    assert caught.value.code is ActivationErrorCode.NOT_GENERATED


# --- audit and secrets -------------------------------------------------------------------------------------------


def test_every_step_is_audited_and_no_secret_is_stored(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = matching_facts()
    rig.activation.verify(rig.admin)
    assert audit_results(rig, "onboarding.activation.generate") == ["starting"]
    assert audit_results(rig, "onboarding.activation.verify") == ["verified"]
    stored = json.dumps(
        [dict(row) for row in rig.world.database.query_all("SELECT * FROM settings_values")], default=str
    ) + json.dumps(rig.world.audit_rows(), default=str)
    assert "Correct horse" not in stored
    assert GOOD_LOGIN not in stored.replace("onboarding", "")


# --- change set --------------------------------------------------------------------------------------------------


def seed_snapshot(rig: Rig) -> None:
    DesiredStateRepository(rig.world.database, rig.world.clock).append(
        "bootstrap", "root", {"values": {}, "unknown": []}, base_revision=None
    )


def test_with_an_existing_snapshot_initial_provisioning_is_not_allowed(rig: Rig) -> None:
    confirm(rig)
    seed_snapshot(rig)
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.USE_CHANGE_SET
    assert not any(values_dir(rig).iterdir())


def test_a_start_parameter_change_is_staged_as_a_change_set_and_applies_nothing(rig: Rig) -> None:
    seed_snapshot(rig)
    view = rig.activation.stage_start_change(rig.admin, {"services.clamav.enabled": True})
    assert [item.logical_key for item in view.items] == ["services.clamav.enabled"]
    assert view.status == STATUS_STAGED
    assert not any(values_dir(rig).iterdir())
    assert audit_results(rig, "onboarding.activation.stage") == ["success"]


def test_staging_a_start_change_needs_the_rights(rig: Rig) -> None:
    rig.world.add_user("viewer", Role.READ_ONLY.value)
    with pytest.raises(PermissionDeniedError):
        rig.activation.stage_start_change(rig.world.login("viewer"), {"services.clamav.enabled": True})


# --- deployment verification and recovery -------------------------------------------------------------------------

DIGEST = SHIPPED_RELEASE.digest


def deep_observation(**changes: object) -> DeploymentObservation:
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    cert = CertificateInfo((HOSTNAME,), now - timedelta(days=1), now + timedelta(days=60))
    values: dict[str, object] = {
        "running": True,
        "version": "17.0.0",
        "image_digest": DIGEST,
        "smtp": True,
        "imap": True,
        "postmaster_exists": True,
        "login_accepted": True,
        "wrong_login_rejected": True,
        "smtp_certificate": cert,
        "imap_certificate": cert,
        "variables": dict(expected_variables()),
    }
    values.update(changes)
    return DeploymentObservation(**values)  # type: ignore[arg-type]


def deep_service(rig: Rig, holder: dict[str, object], **options: object) -> ActivationService:
    def probe(_target: ProbeTarget) -> DeploymentObservation | None:
        value = holder["now"]
        if isinstance(value, Exception):
            raise value
        return value  # type: ignore[return-value]

    settings: dict[str, object] = {
        "deployment_probe": probe,
        "declared_version": "17.0.0",
        "declared_digest": DIGEST,
        "verification_time": lambda: CLOCK[0],
    }
    settings.update(options)
    return ActivationService(
        rig.world.database,
        rig.world.auth,
        rig.world.audit,
        rig.onboarding,
        ActivationOptions(rig.directory, clock=rig.world.clock, tls_dir=rig.executor.paths.tls_dir, **settings),  # type: ignore[arg-type]
    )


def test_a_fully_observed_deployment_confirms_the_activation_with_every_check_listed(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation()})
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.VERIFIED
    assert {check.name for check in status.checks} == set(CheckName)
    assert {check.result for check in status.checks} == {CheckResult.PASSED}


def test_the_wizard_checks_wait_for_the_executor_to_report_dms_running(rig: Rig) -> None:
    confirm(rig)
    executor: dict[str, object] = {"state": {"dms_running": False}}
    calls: list[int] = []

    def probe(_target: ProbeTarget) -> DeploymentObservation:
        calls.append(1)
        return deep_observation()

    service = deep_service(rig, {"now": None}, deployment_probe=probe, dms_state=lambda: executor["state"])
    service.generate(rig.admin)
    assert service.verify(rig.admin).state is ActivationState.STARTING
    assert calls == []
    executor["state"] = None
    assert service.verify(rig.admin).state is ActivationState.STARTING
    assert calls == []
    executor["state"] = {"dms_running": True}
    assert service.verify(rig.admin).state is ActivationState.VERIFIED
    assert calls


def test_a_failure_state_of_the_executor_fails_the_activation_with_the_abort_text(rig: Rig) -> None:
    confirm(rig)
    failure = {"time": "2026-12-12T10:00:00Z", "message": "config invalid"}
    service = deep_service(
        rig,
        {"now": None},
        deployment_probe=lambda _target: deep_observation(),
        dms_state=lambda: {"dms_running": False, "failure_state": failure},
    )
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.FAILED
    assert status.message == "DMS aborted at 2026-12-12T10:00:00Z: config invalid"


def test_a_check_that_cannot_be_observed_keeps_the_activation_unconfirmed(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation(imap=None, image_digest=None)})
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.STARTING
    assert {"imap", "image_digest"} <= set(status.unknown)
    assert status.mismatches == ()


def test_a_probe_that_cannot_reach_the_service_is_unknown_and_audited(rig: Rig) -> None:
    confirm(rig)
    holder: dict[str, object] = {"now": ProbeError("connection refused")}
    service = deep_service(rig, holder)
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.STARTING
    assert "service_available" in status.unknown
    assert audit_results(rig, "onboarding.activation.verify") == ["starting"]


@pytest.mark.parametrize(
    ("changes", "failed"),
    [
        ({"running": False}, "service_available"),
        ({"login_accepted": False}, "auth_accepted"),
        ({"wrong_login_rejected": False}, "auth_rejected"),
        ({"postmaster_exists": False}, "postmaster"),
        ({"version": "16.0.0"}, "version"),
    ],
)
def test_a_failed_dms_start_or_check_fails_the_activation_after_the_start_window(
    rig: Rig, changes: dict[str, object], failed: str
) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation(**changes)})
    service.generate(rig.admin)
    assert service.verify(rig.admin).state is ActivationState.STARTING
    late()
    status = service.verify(rig.admin)
    assert status.state is ActivationState.FAILED
    assert failed in status.mismatches


def test_a_confirmed_activation_does_not_stay_confirmed_when_the_service_later_fails(rig: Rig) -> None:
    confirm(rig)
    holder: dict[str, object] = {"now": deep_observation()}
    service = deep_service(rig, holder)
    service.generate(rig.admin)
    assert service.verify(rig.admin).state is ActivationState.VERIFIED
    holder["now"] = deep_observation(running=False)
    assert service.verify(rig.admin).state is ActivationState.FAILED


def test_an_interrupted_apply_restarts_cleanly(rig: Rig) -> None:
    confirm(rig)
    holder: dict[str, object] = {"now": deep_observation(variables={"OVERRIDE_HOSTNAME": "mx.old-domain.de"})}
    service = deep_service(rig, holder)
    service.generate(rig.admin)
    late()
    assert service.verify(rig.admin).state is ActivationState.FAILED
    holder["now"] = deep_observation()
    CLOCK[0] = START
    again = service.generate(rig.admin)
    assert again.state is ActivationState.STARTING
    assert again.mismatches == ()
    assert service.verify(rig.admin).state is ActivationState.VERIFIED


def test_the_wizard_password_logs_in_to_the_written_postmaster_account(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    accounts = ACCOUNTS_FORMAT.parse((rig.directory / "postfix-accounts.cf").read_text()).entries
    assert [entry.address for entry in accounts] == [POSTMASTER]
    stored = accounts[0].password_hash.removeprefix("{SHA512-CRYPT}")
    assert sha512_crypt.verify(POSTMASTER_CREDENTIAL, stored)


# --- automatic activation and progress -----------------------------------------------------------------------------


def at_summary(rig: Rig, tls: TlsInput | None = None) -> None:
    confirm(rig, tls)
    record = rig.onboarding._load()  # noqa: SLF001 - the recovery step needs the key ring, which is not under test here
    assert record is not None
    rig.onboarding._store({**record, "step": "summary"})  # noqa: SLF001


def stage_states(progress: ActivationProgress) -> dict[str, str]:
    return {stage.name.value: stage.state.value for stage in progress.stages}


def test_the_primary_action_confirms_the_summary_and_writes_the_files(rig: Rig) -> None:
    at_summary(rig)
    progress = rig.activation.activate(rig.admin)
    assert (values_dir(rig) / "POSTMASTER_ADDRESS").read_text() == POSTMASTER
    assert stage_states(progress) == {
        "configuration_written": "succeeded",
        "mail_server_starting": "running",
        "services_checked": "pending",
    }
    assert progress.mail_server.value == "starting"
    assert audit_results(rig, "onboarding.confirm") == ["success"]


def test_activating_twice_does_not_rewrite_or_restart_the_window(rig: Rig) -> None:
    at_summary(rig)
    rig.activation.activate(rig.admin)
    first = rig.activation._load()["written_at"]  # noqa: SLF001
    CLOCK[0] = START + timedelta(seconds=30)
    rig.activation.activate(rig.admin)
    assert rig.activation._load()["written_at"] == first  # noqa: SLF001


def test_before_the_wizard_the_progress_says_nothing_is_configured(rig: Rig) -> None:
    progress = observe(rig.activation, rig.admin)
    assert progress.mail_server.value == "not_configured"
    assert set(stage_states(progress).values()) == {"pending"}
    assert progress.finished is False
    assert progress.production_ready is False


def test_trusted_tls_does_not_make_unmeasured_deployment_production_ready(rig: Rig) -> None:
    authority = issue("Test Root CA", ca=True, valid=(timedelta(days=-2), timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(timedelta(days=-2), timedelta(days=90)))
    rig.onboarding.with_options(OnboardingOptions(tls_trust_cafile=ca_file(rig.directory, authority)))
    trusted_tls = existing(leaf, authority)
    at_summary(rig, trusted_tls)
    assert rig.onboarding.progress(rig.admin).tls.production_ready is True
    service = deep_service(
        rig, {"now": deep_observation()}, not_measured=frozenset({CheckName.VERSION, CheckName.IMAGE_DIGEST})
    )
    service.activate(rig.admin)
    progress = observe(service, rig.admin)
    assert progress.finished is True
    assert progress.mail_server_running is True
    assert progress.production_ready is False
    assert any("required deployment checks were not measured" in blocker for blocker in progress.production_blockers)
    assert set(progress.not_measured) == {"version", "image_digest"}
    assert "version" not in {check.name.value for check in progress.checks}


def test_a_hostname_mismatch_is_named_with_cause_value_and_correction_after_the_window(rig: Rig) -> None:
    at_summary(rig)
    holder: dict[str, object] = {"now": deep_observation(variables={"OVERRIDE_HOSTNAME": "mail.other.de"})}
    service = deep_service(rig, holder, not_measured=frozenset({CheckName.VERSION, CheckName.IMAGE_DIGEST}))
    service.activate(rig.admin)
    assert stage_states(observe(service, rig.admin))["services_checked"] == "running"
    late()
    progress = observe(service, rig.admin)
    assert progress.failed_stage is not None
    assert progress.failed_stage.value == "services_checked"
    problem = progress.stages[2].problems[0]
    assert "'mail.other.de'" in problem.cause
    assert HOSTNAME in problem.cause
    assert problem.value == HOSTNAME
    assert "hostname" in problem.correction
    assert not any("docker compose" in line for line in problem.technical)
    assert "docker compose" not in problem.correction


def test_a_server_that_never_answers_fails_the_starting_stage_with_the_endpoint(rig: Rig) -> None:
    at_summary(rig)
    down = deep_observation(running=False, smtp=False, imap=False, variables={})
    service = deep_service(rig, {"now": down}, endpoint="mailserver")
    service.activate(rig.admin)
    late()
    progress = observe(service, rig.admin)
    assert stage_states(progress) == {
        "configuration_written": "succeeded",
        "mail_server_starting": "failed",
        "services_checked": "pending",
    }
    assert any(problem.value == "mailserver:25 and 993" for problem in progress.stages[1].problems)
    assert progress.mail_server.value == "failed"
    assert progress.retryable is True


def test_a_retry_after_a_failure_measures_again_with_a_fresh_window(rig: Rig) -> None:
    at_summary(rig)
    holder: dict[str, object] = {"now": deep_observation(running=False, smtp=False, imap=False)}
    service = deep_service(rig, holder)
    service.activate(rig.admin)
    late()
    assert observe(service, rig.admin).failed_stage is not None
    holder["now"] = deep_observation()
    service.retry(rig.admin)
    progress = observe(service, rig.admin)
    assert progress.finished is True


def test_an_unwritable_target_fails_the_first_stage_and_a_retry_writes_after_the_fix(rig: Rig) -> None:
    at_summary(rig)
    blocker = rig.directory / "postfix-accounts.cf"
    blocker.unlink()
    blocker.symlink_to(rig.directory / "elsewhere")
    with pytest.raises(ActivationError) as caught:
        rig.activation.activate(rig.admin)
    assert caught.value.code is ActivationErrorCode.ARTIFACT_UNWRITABLE
    assert caught.value.value == str(rig.directory)
    assert caught.value.correction
    failed = observe(rig.activation, rig.admin)
    assert failed.failed_stage is not None
    assert failed.failed_stage.value == "configuration_written"
    blocker.unlink()
    blocker.touch(mode=0o640)
    assert stage_states(rig.activation.retry(rig.admin))["configuration_written"] == "succeeded"


def test_every_refusal_names_cause_value_and_correction(rig: Rig) -> None:
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    error = caught.value
    assert error.cause
    assert error.value
    assert error.correction
    assert str(error) == f"{error.cause} ({error.value}). {error.correction}"


def test_a_user_without_the_rights_cannot_poll_or_retry(rig: Rig) -> None:
    rig.world.add_user("viewer", Role.READ_ONLY.value)
    viewer = rig.world.login("viewer")
    with pytest.raises(PermissionDeniedError):
        rig.activation.progress(viewer)
    with pytest.raises(PermissionDeniedError):
        rig.activation.retry(viewer)


def test_only_setup_administrators_may_follow_activation_events(rig: Rig) -> None:
    rig.world.add_user("operator", Role.OPERATOR.value)
    rig.world.add_user("viewer", Role.READ_ONLY.value)

    assert rig.activation.may_follow(rig.admin.actor)
    assert not rig.activation.may_follow(rig.world.login("operator").actor)
    assert not rig.activation.may_follow(rig.world.login("viewer").actor)


@pytest.mark.parametrize("missing", ["settings.manage", "changeset.apply"])
def test_following_activation_needs_both_permissions_and_not_the_baseline_permission(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    held: set[str] = set()

    def require(actor: object, permission: str) -> None:
        held.add(permission)
        if permission == missing:
            raise PermissionDeniedError(str(actor), permission)

    monkeypatch.setattr(rig.activation, "_auth", SimpleNamespace(require=require))
    assert not rig.activation.may_follow(rig.admin.actor)
    assert "reconciliation.decide" not in held
    monkeypatch.undo()
    assert rig.activation.may_follow(rig.admin.actor)


def test_a_role_change_during_an_open_stream_stops_the_activation_hint(rig: Rig) -> None:
    user_id = rig.world.add_user("ops", Role.OPERATOR.value)
    actor = rig.world.login("ops").actor
    bus = EventBus()

    async def session_valid() -> bool:
        return True

    async def may_follow() -> bool:
        return rig.activation.may_follow(actor)

    def set_role(role: Role) -> None:
        rig.world.auth.set_user_role(rig.admin, user_id, role, reauth_password=GOOD_LOGIN)

    async def scenario() -> tuple[list[str], list[str]]:
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(
            subscription,
            session_valid,
            version="test",
            timing=StreamTiming(recheck_seconds=0),
            audiences={"onboarding.activation": may_follow},
        )
        try:
            await asyncio.wait_for(anext(stream), 2)
            set_role(Role.ADMINISTRATOR)
            bus.publish(LiveEvent("onboarding.activation"))
            granted = [await asyncio.wait_for(anext(stream), 2)]
            set_role(Role.READ_ONLY)
            bus.publish(LiveEvent("onboarding.activation"))
            bus.publish(LiveEvent("queue.changed"))
            revoked = [await asyncio.wait_for(anext(stream), 2)]
        finally:
            await stream.aclose()
        return granted, revoked

    granted, revoked = asyncio.run(scenario())
    assert granted == [format_frame("onboarding.activation", {})]
    assert revoked == [format_frame("queue.changed", {})]


# --- restart with the plaintext postmaster password lost ---------------------------------------------------------
TYPED = "Typed-again-Postmaster-Pass"
WRONG_TYPED = "Wrong-typed-secret-4711"


@dataclass
class LoginProbe:
    """A probe that answers like the real one: the login checks follow the password it was given."""

    mode: str = "up"
    targets: list[weakref.ReferenceType[ProbeTarget]] = field(default_factory=list)

    def __call__(self, target: ProbeTarget) -> DeploymentObservation:
        self.targets.append(weakref.ref(target))
        if self.mode == "error":
            raise ProbeError
        if self.mode == "down":
            return deep_observation(
                running=False,
                smtp=False,
                imap=False,
                postmaster_exists=None,
                login_accepted=None,
                wrong_login_rejected=None,
            )
        unknown = {"postmaster_exists": None, "login_accepted": None, "wrong_login_rejected": None}
        if target.postmaster_password is None:
            return deep_observation(**unknown)
        if target.postmaster_password == POSTMASTER_CREDENTIAL:
            return deep_observation()
        return deep_observation(**{**unknown, "login_accepted": False})


def restarted(rig: Rig, probe: LoginProbe) -> ActivationService:
    """A manager restart: new service objects on the same data, so no plaintext password is left in memory."""
    onboarding = OnboardingService(
        rig.world.database, rig.world.auth, rig.world.audit, lambda: "fresh", rig.world.clock
    ).with_options(OnboardingOptions())
    return ActivationService(
        rig.world.database,
        rig.world.auth,
        rig.world.audit,
        onboarding,
        ActivationOptions(
            rig.directory,
            clock=rig.world.clock,
            tls_dir=rig.executor.paths.tls_dir,
            deployment_probe=probe,
            declared_version="17.0.0",
            declared_digest=DIGEST,
            verification_time=lambda: CLOCK[0],
        ),
    )


def activated_then_restarted(rig: Rig, probe: LoginProbe | None = None) -> tuple[ActivationService, LoginProbe]:
    confirm(rig)
    before = deep_service(rig, {"now": deep_observation(login_accepted=None)})
    before.generate(rig.admin)
    probe = probe or LoginProbe()
    return restarted(rig, probe), probe


def test_after_a_restart_the_lost_password_is_asked_for_and_nothing_counts_as_verified(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    first = observe(service, rig.admin)
    assert first.login_needed
    assert not first.finished
    late()
    after_window = observe(service, rig.admin)
    status = service.verify(rig.admin)
    assert after_window.login_needed
    assert not after_window.finished
    assert status.state is ActivationState.STARTING
    assert "auth_accepted" in status.unknown
    assert service.login_needed(rig.admin)


def test_a_correct_password_verifies_once_and_is_not_asked_for_again(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.VERIFIED
    assert service.status(rig.admin).state is ActivationState.VERIFIED
    late()
    again = observe(service, rig.admin)
    assert not again.login_needed
    assert again.finished
    assert service.verify(rig.admin).state is ActivationState.VERIFIED
    assert probe.targets


@pytest.mark.parametrize(
    ("mode", "typed", "outcome", "asked_again"),
    [
        ("up", WRONG_TYPED, LoginOutcome.REFUSED, True),
        ("down", POSTMASTER_CREDENTIAL, LoginOutcome.UNREACHABLE, False),
        ("error", POSTMASTER_CREDENTIAL, LoginOutcome.PROBE_ERROR, False),
    ],
)
def test_a_refused_unreachable_or_failed_check_is_a_distinct_state_and_never_verified(
    rig: Rig, mode: str, typed: str, outcome: LoginOutcome, asked_again: bool
) -> None:
    service, _ = activated_then_restarted(rig, LoginProbe(mode))
    if asked_again:
        assert observe(service, rig.admin).login_needed
    assert service.check_postmaster_login(rig.admin, typed) is outcome
    late()
    assert service.status(rig.admin).state is not ActivationState.VERIFIED
    assert service.status(rig.admin).state is not ActivationState.FAILED
    assert service.login_needed(rig.admin) is asked_again
    assert not observe(service, rig.admin).finished
    assert audit_results(rig, "onboarding.activation.postmaster_login") == [outcome.value]


def test_the_login_check_needs_no_password_confirmation_of_the_session(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    fresh_session = rig.world.login("root")
    assert service.check_postmaster_login(fresh_session, POSTMASTER_CREDENTIAL) is LoginOutcome.VERIFIED
    assert service.status(rig.admin).state is ActivationState.VERIFIED


def test_the_login_check_needs_an_activation_that_was_written(rig: Rig) -> None:
    confirm(rig)
    with pytest.raises(ActivationError) as caught:
        restarted(rig, LoginProbe()).check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL)
    assert caught.value.code is ActivationErrorCode.NOT_GENERATED


def database_bytes(rig: Rig) -> bytes:
    """Every row of the database as it is stored, taken as a backup copy."""
    target = rig.directory / "copy.db"
    rig.world.database.online_backup(target)
    return target.read_bytes()


@pytest.mark.parametrize("mode", ["up", "down", "error"])
def test_the_typed_password_is_neither_kept_nor_written_anywhere(
    rig: Rig, caplog: pytest.LogCaptureFixture, mode: str
) -> None:
    service, probe = activated_then_restarted(rig, LoginProbe(mode))
    caplog.set_level(logging.DEBUG)
    service.check_postmaster_login(rig.admin, TYPED)
    gc.collect()
    assert probe.targets
    assert all(reference() is None for reference in probe.targets)
    kept = repr(vars(service))
    stored = database_bytes(rig).decode(errors="replace")
    written = "".join(path.read_text(errors="replace") for path in rig.directory.rglob("*") if path.is_file())
    for place in (
        kept,
        stored,
        caplog.text,
        written,
        repr(service.status(rig.admin)),
        repr(observe(service, rig.admin)),
    ):
        assert TYPED not in place
        assert WRONG_TYPED not in place


# --- state machine: order, waiting, timing, timeout, retry ---------------------------------------------------------
NO_MEASURED = frozenset({CheckName.VERSION, CheckName.IMAGE_DIGEST})
DOWN = {"running": False, "smtp": False, "imap": False}
TWO_CALLS = 2
THREE_CALLS = 3


def at(seconds: float) -> None:
    CLOCK[0] = START + timedelta(seconds=seconds)


def item_states(progress: ActivationProgress) -> dict[str, str]:
    return {item.name.value: item.state.value for item in progress.items}


def problem_free(progress: ActivationProgress) -> bool:
    return all(item.problem is None for item in progress.items) and not any(stage.problems for stage in progress.stages)


def stored_record(rig: Rig) -> dict[str, Any]:
    record = SettingsRepository(rig.world.database, rig.world.clock).get("onboarding.activation")
    assert isinstance(record, dict)
    return record


class CountingProbe:
    """Injected probe that follows a mutable observation and counts the measurements."""

    def __init__(self, observation: DeploymentObservation) -> None:
        self.observation = observation
        self.calls = 0

    def __call__(self, _target: ProbeTarget) -> DeploymentObservation:
        self.calls += 1
        return self.observation


def counting_service(rig: Rig, probe: CountingProbe, **options: object) -> ActivationService:
    return deep_service(rig, {"now": None}, deployment_probe=probe, not_measured=NO_MEASURED, **options)


def test_a_delayed_start_stays_calm_in_order_and_ends_verified_automatically(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(
        deep_observation(**DOWN, postmaster_exists=None, login_accepted=None, wrong_login_rejected=None)
    )
    service = counting_service(rig, probe)
    service.activate(rig.admin)
    for second in (0, 6, 20, 60):
        at(second)
        progress = observe(service, rig.admin)
        assert item_states(progress) == {
            "configuration_written": "passed",
            "mail_server_reachable": "waiting",
            "tls_configuration": "pending",
            "postmaster_authentication": "pending",
        }
        assert progress.phase.value == "checking"
        assert problem_free(progress)
        assert not progress.login_needed
    probe.observation = deep_observation()
    at(120)
    progress = observe(service, rig.admin)
    assert progress.finished
    assert progress.phase.value == "succeeded"
    assert set(item_states(progress).values()) == {"passed"}
    assert service.status(rig.admin).state is ActivationState.VERIFIED


def test_partly_reachable_services_keep_every_later_check_pending_without_a_message(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(imap=False, smtp=True, postmaster_exists=None, login_accepted=None))
    service = counting_service(rig, probe)
    service.activate(rig.admin)
    progress = observe(service, rig.admin)
    assert item_states(progress)["mail_server_reachable"] == "waiting"
    assert item_states(progress)["tls_configuration"] == "pending"
    assert item_states(progress)["postmaster_authentication"] == "pending"
    assert problem_free(progress)
    probe.observation = deep_observation()
    at(10)
    assert observe(service, rig.admin).finished


def test_measurements_follow_the_start_window_and_not_the_polling_rate(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=300.0)
    service.activate(rig.admin)
    assert probe.calls == 0
    service.advance()
    assert probe.calls == 1
    for second in (1, 2.5, 4):
        at(second)
        observe(service, rig.admin)
    assert probe.calls == 1
    at(5)
    observe(service, rig.admin)
    assert probe.calls == TWO_CALLS
    at(8)
    observe(service, rig.admin)
    assert probe.calls == TWO_CALLS
    at(12.5)
    observe(service, rig.admin)
    assert probe.calls == THREE_CALLS


def test_a_server_that_never_answers_times_out_once_and_a_retry_proves_again_with_a_counted_window(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=100.0, endpoint="mailserver")
    service.activate(rig.admin)
    at(99)
    assert problem_free(observe(service, rig.admin))
    at(101)
    timed_out = observe(service, rig.admin)
    assert timed_out.timed_out
    assert timed_out.phase.value == "action_required"
    assert timed_out.retryable
    problems = [item.problem for item in timed_out.items if item.problem]
    assert len(problems) == 1
    assert "100 seconds" not in problems[0].cause
    assert problems[0].value == "mailserver:25 and 993"
    assert any("docker compose ps" in line for line in problems[0].technical)
    assert "docker" not in problems[0].correction
    calls = probe.calls
    at(150)
    assert observe(service, rig.admin).timed_out
    assert probe.calls == calls
    probe.observation = deep_observation()
    at(200)
    service.retry(rig.admin)
    again = observe(service, rig.admin)
    assert again.finished
    record = stored_record(rig)
    assert record["retries"] == 1
    assert record["window_started_at"] == CLOCK[0].isoformat()


def test_a_retry_inside_the_window_measures_again_without_a_new_window(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=100.0)
    service.activate(rig.admin)
    started = stored_record(rig)["window_started_at"]
    at(50)
    progress = service.retry(rig.admin)
    assert not progress.timed_out
    record = stored_record(rig)
    assert record["window_started_at"] == started
    assert record["retries"] == 0
    at(101)
    assert observe(service, rig.admin).timed_out


def test_a_retry_does_not_keep_an_earlier_login_proof(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.VERIFIED
    probe.mode = "down"
    late()
    service.verify(rig.admin)
    assert service.progress(rig.admin).phase.value == "action_required"
    service.retry(rig.admin)
    assert stored_record(rig)["login_proven"] is False


def test_an_earlier_login_proof_is_not_shown_as_a_current_result_while_imaps_is_unreachable(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.VERIFIED
    probe.mode = "down"
    status = service.verify(rig.admin)
    assert status.state is not ActivationState.VERIFIED
    assert {"auth_accepted", "auth_rejected", "postmaster"} <= set(status.unknown)


def test_a_certificate_for_another_host_waits_in_the_window_and_then_names_one_precise_problem(rig: Rig) -> None:
    at_summary(rig)
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    other = CertificateInfo(("mail.other.de",), now - timedelta(days=1), now + timedelta(days=60))
    probe = CountingProbe(deep_observation(smtp_certificate=other, imap_certificate=other))
    service = counting_service(rig, probe, grace_seconds=100.0)
    service.activate(rig.admin)
    inside = observe(service, rig.admin)
    assert item_states(inside) == {
        "configuration_written": "passed",
        "mail_server_reachable": "passed",
        "tls_configuration": "waiting",
        "postmaster_authentication": "pending",
    }
    assert problem_free(inside)
    at(101)
    failed = observe(service, rig.admin)
    assert item_states(failed)["tls_configuration"] == "failed"
    assert item_states(failed)["postmaster_authentication"] == "pending"
    problems = [item.problem for item in failed.items if item.problem]
    assert len(problems) == 1
    assert "certificate" in problems[0].cause
    assert problems[0].value == HOSTNAME
    assert any("tls_hostname" in line for line in problems[0].technical)


def test_a_start_parameter_mismatch_never_asks_the_operator_to_run_host_commands(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(
        deep_observation(variables={**expected_variables(), "OVERRIDE_HOSTNAME": "other.example.org"})
    )
    service = counting_service(rig, probe, grace_seconds=100.0)
    service.activate(rig.admin)
    at(101)
    failed = observe(service, rig.admin)
    problems = [item.problem for item in failed.items if item.problem]
    assert problems
    for problem in problems:
        text = " ".join((problem.cause, problem.correction, *problem.technical)).lower()
        assert "docker" not in text
        assert "restart" not in text


def test_the_password_prompt_appears_only_once_the_server_is_ready_and_then_with_the_exact_text(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig, LoginProbe("down"))
    waiting = observe(service, rig.admin)
    assert not waiting.login_needed
    assert not service.login_needed(rig.admin)
    assert waiting.message == ""
    probe.mode = "up"
    at(10)
    ready = observe(service, rig.admin)
    assert ready.login_needed
    assert item_states(ready)["postmaster_authentication"] == "action_required"
    assert ready.phase.value == "action_required"
    assert ready.message == (
        "The mail server is ready for its final authentication check. Enter the postmaster password once to continue."
    )
    assert not ready.retryable


def test_a_refused_typed_password_is_one_precise_message_and_the_prompt_stays(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, WRONG_TYPED) is LoginOutcome.REFUSED
    progress = observe(service, rig.admin)
    assert progress.login_needed
    assert not progress.finished
    problems = [item.problem for item in progress.items if item.problem]
    assert [problem.cause for problem in problems] == ["The mail server refused the postmaster password"]
    assert WRONG_TYPED not in repr(progress)


def test_a_server_that_accepts_a_wrong_password_is_a_precise_failure_and_never_verified(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    at(10)
    observe(service, rig.admin)
    probe = CountingProbe(deep_observation(wrong_login_rejected=False))
    service = deep_service(rig, {"now": None}, deployment_probe=probe)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.REJECTION_FAILED
    assert service.status(rig.admin).state is not ActivationState.VERIFIED
    assert not observe(service, rig.admin).finished
    assert POSTMASTER_CREDENTIAL not in repr(observe(service, rig.admin))


def test_the_wizard_password_in_memory_is_used_without_a_prompt_and_only_counts_with_proven_imaps(rig: Rig) -> None:
    at_summary(rig)
    seen: list[bool] = []

    def probe(target: ProbeTarget) -> DeploymentObservation:
        seen.append(target.postmaster_password is not None)
        return deep_observation(imap=False, smtp=True)

    service = deep_service(rig, {"now": None}, deployment_probe=probe, not_measured=NO_MEASURED)
    service.activate(rig.admin)
    waiting = observe(service, rig.admin)
    assert seen == [True]
    assert not waiting.login_needed
    assert item_states(waiting)["mail_server_reachable"] == "waiting"
    assert item_states(waiting)["postmaster_authentication"] == "pending"
    assert problem_free(waiting)
    assert "auth_accepted" not in {check.name.value for check in waiting.checks if check.result.value == "passed"}


GRACE = 300


def test_the_progress_marker_and_window_follow_server_state_across_a_restart(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=float(GRACE))
    service.activate(rig.admin)
    at(20)
    before = observe(service, rig.admin)
    reloaded = counting_service(rig, probe, grace_seconds=float(GRACE))
    at(25)
    after = observe(reloaded, rig.admin)
    assert after.version == before.version
    assert before.window_remaining_seconds == GRACE - 20
    assert after.window_remaining_seconds == GRACE - 25
    assert item_states(after) == item_states(before)
    assert after.error is None
    probe.observation = deep_observation()
    at(40)
    assert observe(reloaded, rig.admin).version != before.version


def test_the_main_error_is_one_item_and_a_refused_typed_password_is_not_a_retry(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, WRONG_TYPED) is LoginOutcome.REFUSED
    refused = observe(service, rig.admin)
    assert refused.error is not None
    assert refused.error.name.value == "postmaster_authentication"
    assert not refused.retryable
    assert refused.window_remaining_seconds is None
    problem = refused.error.problem
    assert problem is not None
    assert "docker" not in " ".join((problem.cause, problem.correction))


class GatedProbe(CountingProbe):
    """A measurement that holds until the test releases it, so a second caller meets it in flight."""

    def __init__(self, observation: DeploymentObservation) -> None:
        super().__init__(observation)
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, target: ProbeTarget) -> DeploymentObservation:
        self.entered.set()
        assert self.release.wait(5)
        return super().__call__(target)


def monitored_service(rig: Rig, probe: CountingProbe) -> ActivationService:
    def starting_point(_actor: object, address: str, _recorder: str | None = None) -> str | None:
        rig.starting_points.append(address)
        return None

    return counting_service(rig, probe, on_verified=starting_point)


def test_a_progress_read_with_a_due_measurement_probes_nothing_and_writes_nothing(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = monitored_service(rig, probe)
    service.activate(rig.admin)
    service.advance()
    probe.observation = deep_observation()
    at(60)
    record, audit = stored_record(rig), rig.world.audit_rows()
    for _ in range(3):
        progress = service.progress(rig.admin)
    assert not progress.finished
    assert probe.calls == 1
    assert stored_record(rig) == record
    assert rig.world.audit_rows() == audit
    assert rig.starting_points == []
    assert DesiredStateRepository(rig.world.database, rig.world.clock).latest() is None


def test_the_monitor_finishes_the_authorized_activation_once_and_audits_itself_apart(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation())
    service = monitored_service(rig, probe)
    service.activate(rig.admin)
    assert service.advance() is True
    at(60)
    assert service.advance() is False
    assert service.progress(rig.admin).finished
    assert rig.starting_points == [POSTMASTER]
    started = rig.world.audit_rows("onboarding.activation.generate")
    assert {row["actor"] for row in started} == {rig.admin.name}
    measured = rig.world.audit_rows("onboarding.activation.measure")
    assert [(row["actor"], row["source_ip"]) for row in measured] == [(MONITOR_ACTOR, None)]
    assert measured[0]["result"] == f"verified; authorized by {rig.admin.name}"
    assert stored_record(rig)["authorized_by"]["name"] == rig.admin.name


def test_the_monitor_passes_its_recorder_and_a_refused_baseline_is_a_visible_blocker(
    rig: Rig,
) -> None:
    seen: list[tuple[str, str | None]] = []

    def starting_point(actor: Actor, _address: str, recorder: str | None = None) -> str | None:
        seen.append((actor.name, recorder))
        return "permission_denied"

    at_summary(rig)
    service = counting_service(rig, CountingProbe(deep_observation()), on_verified=starting_point)
    service.activate(rig.admin)
    before = service.progress(rig.admin)
    assert service.advance() is True
    assert seen == [(rig.admin.name, MONITOR_ACTOR)]
    after = service.progress(rig.admin)
    assert after.version != before.version
    assert not after.production_ready
    assert any("No starting point was saved" in blocker for blocker in after.production_blockers)
    (row,) = rig.world.audit_rows("onboarding.activation.starting_point")
    assert (row["actor"], row["result"]) == (
        MONITOR_ACTOR,
        f"refused: permission_denied; authorized by {rig.admin.name}",
    )


def test_an_incomplete_reading_refusal_is_retried_on_the_next_check_and_cleared_on_success(rig: Rig) -> None:
    answers = iter(["actual_incomplete", "actual_incomplete", None])

    def starting_point(_actor: object, _address: str, _recorder: str | None = None) -> str | None:
        return next(answers)

    at_summary(rig)
    service = counting_service(rig, CountingProbe(deep_observation()), on_verified=starting_point)
    service.activate(rig.admin)
    service.advance()
    assert service.starting_point_refusal(rig.admin) == "actual_incomplete"
    service.verify(rig.admin)
    assert service.starting_point_refusal(rig.admin) == "actual_incomplete"
    assert len(rig.world.audit_rows("onboarding.activation.starting_point")) == 1
    service.verify(rig.admin)
    assert service.starting_point_refusal(rig.admin) is None


def test_a_final_refusal_is_not_retried(rig: Rig) -> None:
    calls: list[str] = []

    def starting_point(_actor: object, _address: str, _recorder: str | None = None) -> str | None:
        calls.append("try")
        return "foreign_configuration"

    at_summary(rig)
    service = counting_service(rig, CountingProbe(deep_observation()), on_verified=starting_point)
    service.activate(rig.admin)
    service.advance()
    service.verify(rig.admin)
    assert calls == ["try"]


def test_activation_stream_hints_never_include_probe_or_stored_data(rig: Rig) -> None:
    at_summary(rig)
    hash_marker = "stored-hash-sentinel"
    check_detail = "probe-check-detail-sentinel"
    observation = deep_observation(variables={**expected_variables(), "OVERRIDE_HOSTNAME": check_detail})
    service = counting_service(rig, CountingProbe(observation))
    service.activate(rig.admin)
    record = stored_record(rig)
    record["hash_sentinel"] = hash_marker
    SettingsRepository(rig.world.database, rig.world.clock).set("onboarding.activation", record)

    bus = EventBus()
    notifications = ChangeNotifications()
    notifications.bind(lambda name: bus.publish(LiveEvent(name)))
    services = SimpleNamespace(activation=service, notifications=notifications)

    async def session_valid() -> bool:
        return True

    async def may_follow() -> bool:
        return True

    async def scenario() -> str:
        subscription = bus.subscribe()
        assert subscription is not None
        stream = stream_frames(
            subscription,
            session_valid,
            version="test",
            audiences={"onboarding.activation": may_follow},
        )
        await anext(stream)
        stop = asyncio.Event()
        monitor = asyncio.create_task(Services.run_activation_monitor(services, stop))
        try:
            return await asyncio.wait_for(anext(stream), 2)
        finally:
            stop.set()
            await monitor
            await stream.aclose()

    frame = asyncio.run(scenario())
    assert frame == format_frame("onboarding.activation", {})
    assert all(value not in frame for value in (POSTMASTER_CREDENTIAL, hash_marker, check_detail))
    parameters = inspect.signature(ChangeNotifications.emit).parameters
    assert tuple(parameters) == ("self", "names")
    assert parameters["names"].kind is inspect.Parameter.VAR_POSITIONAL


def test_after_a_restart_the_monitor_resumes_but_waits_for_the_missing_postmaster_password(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    monitored_service(rig, probe).activate(rig.admin)
    restarted = monitored_service(rig, probe)
    probe.observation = deep_observation(login_accepted=None, wrong_login_rejected=None)
    restarted.advance()
    assert probe.calls == 1
    progress = restarted.progress(rig.admin)
    assert progress.login_needed
    assert not progress.finished
    assert rig.starting_points == []


def test_an_activation_without_a_recorded_authorization_is_not_continued(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation())
    service = monitored_service(rig, probe)
    service.activate(rig.admin)
    unauthorized = {key: value for key, value in stored_record(rig).items() if key != "authorized_by"}
    SettingsRepository(rig.world.database, rig.world.clock).set("onboarding.activation", unauthorized)
    assert service.advance() is False
    assert probe.calls == 0
    assert rig.world.audit_rows("onboarding.activation.measure") == []


def test_the_monitor_fails_an_expired_window_once_and_then_measures_no_more(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=100.0)
    service.activate(rig.admin)
    at(101)
    assert service.advance() is True
    assert service.progress(rig.admin).timed_out
    at(500)
    assert service.advance() is False
    assert probe.calls == 1
    assert [row["result"] for row in rig.world.audit_rows("onboarding.activation.measure")] == [
        f"failed; authorized by {rig.admin.name}"
    ]


def test_a_monitor_announcement_tracks_visible_checks_before_the_activation_state_changes(rig: Rig) -> None:
    at_summary(rig)
    observation = deep_observation(login_accepted=None, wrong_login_rejected=None)
    probe = CountingProbe(observation)
    service = counting_service(rig, probe)
    service.activate(rig.admin)

    assert service.advance() is True
    assert service.status(rig.admin).state is ActivationState.STARTING
    assert not service.progress(rig.admin).finished
    assert rig.world.audit_rows("onboarding.activation.measure") == []


def test_every_single_visible_progress_change_is_announced_and_an_unchanged_measurement_is_not(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe)
    service.activate(rig.admin)
    no_login = {"postmaster_exists": None, "login_accepted": None, "wrong_login_rejected": None}
    steps = [
        (DOWN, True),
        (DOWN, False),
        ({"running": True, "smtp": True, "imap": False, **no_login}, False),
        ({**no_login}, True),
        ({**no_login}, False),
        ({}, True),
    ]
    for index, (changes, announced) in enumerate(steps):
        probe.observation = deep_observation(**changes)
        at(index * 40)
        seen = service.progress(rig.admin).version
        assert service.advance() is announced
        assert (service.progress(rig.admin).version != seen) is announced
    assert service.status(rig.admin).state is ActivationState.VERIFIED


def test_monitoring_stops_after_the_final_waiting_measurement(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig)
    service.advance()
    assert len(probe.targets) == 1
    at(GRACE)

    service.advance()
    assert len(probe.targets) == TWO_CALLS
    assert stored_record(rig)["probe"]["final"] is True
    assert service.progress(rig.admin).login_needed

    at(GRACE + 600)
    service.retry(rig.admin)
    service.advance()
    assert len(probe.targets) == THREE_CALLS
    assert stored_record(rig)["probe"]["final"] is True
    at(GRACE + 1200)
    assert service.advance() is False
    assert len(probe.targets) == THREE_CALLS


def test_the_monitor_paces_probes_inside_the_window_runs_one_final_one_and_then_stops(rig: Rig) -> None:
    at_summary(rig)
    window = 100
    measured_at: list[int] = []
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=float(window))
    service.activate(rig.admin)
    ticks = window * TWO_CALLS
    for second in range(ticks):
        at(second)
        before = probe.calls
        service.advance()
        if probe.calls != before:
            measured_at.append(second)
    assert 1 < len(measured_at) < window // TWO_CALLS
    assert measured_at[-1] >= window > measured_at[-2]
    assert stored_record(rig)["probe"]["final"] is True
    assert service.status(rig.admin).state is ActivationState.FAILED


def test_a_restart_inside_the_window_keeps_the_pacing_and_still_ends_with_one_final_measurement(rig: Rig) -> None:
    at_summary(rig)
    window = 100
    probe = CountingProbe(deep_observation(**DOWN))
    counting_service(rig, probe, grace_seconds=float(window)).activate(rig.admin)
    restarted_service = counting_service(rig, probe, grace_seconds=float(window))
    assert restarted_service.advance() is True
    assert probe.calls == 1
    at(1)
    assert counting_service(rig, probe, grace_seconds=float(window)).advance() is False
    assert probe.calls == 1
    at(window)
    resumed = counting_service(rig, probe, grace_seconds=float(window))
    assert resumed.advance() is True
    assert probe.calls == TWO_CALLS
    assert stored_record(rig)["probe"]["final"] is True
    at(window * TWO_CALLS)
    assert resumed.advance() is False
    assert probe.calls == TWO_CALLS


def test_a_verified_activation_is_not_measured_again_by_the_monitor(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation())
    service = counting_service(rig, probe)
    service.activate(rig.admin)

    assert service.advance() is True
    assert service.status(rig.admin).state is ActivationState.VERIFIED
    at(GRACE + 600)
    assert service.advance() is False
    assert probe.calls == 1


@pytest.mark.parametrize("action", ["verify", "login"])
def test_each_verification_path_settles_the_starting_point_once_when_waiting_on_the_lock(
    rig: Rig, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_summary(rig)
    probe = GatedProbe(deep_observation())
    service = monitored_service(rig, probe)
    service.activate(rig.admin)
    waiter_loaded = threading.Event()
    release_waiter = threading.Event()
    original_get = SettingsRepository.get
    first_waiter_read = True

    def gated_get(repository: SettingsRepository, key: str) -> Any:
        nonlocal first_waiter_read
        value = original_get(repository, key)
        if (
            key == "onboarding.activation"
            and threading.current_thread().name.startswith("stale-verifier")
            and first_waiter_read
        ):
            first_waiter_read = False
            waiter_loaded.set()
            assert release_waiter.wait(timeout=5)
        return value

    monkeypatch.setattr(SettingsRepository, "get", gated_get)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="activation-monitor") as monitor_pool:
        monitor = monitor_pool.submit(service.advance)
        assert probe.entered.wait(timeout=5)
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stale-verifier") as waiter_pool:
            if action == "verify":
                waiter = waiter_pool.submit(service.verify, rig.admin)
            else:
                waiter = waiter_pool.submit(service.check_postmaster_login, rig.admin, POSTMASTER_CREDENTIAL)
            assert waiter_loaded.wait(timeout=5)
            probe.release.set()
            assert monitor.result(timeout=5) is True
            release_waiter.set()
            waiter.result(timeout=5)

    assert rig.starting_points == [POSTMASTER]


@pytest.mark.parametrize("second_worker", [False, True], ids=["parallel-tabs", "two-server-workers"])
def test_one_measurement_runs_while_tabs_read_and_another_worker_tries(rig: Rig, second_worker: bool) -> None:
    at_summary(rig)
    probe = GatedProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe)
    service.activate(rig.admin)
    other = counting_service(rig, probe) if second_worker else service
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(service.advance)
        assert probe.entered.wait(5)
        assert other.advance() is False
        reads = [service.progress(rig.admin) for _ in range(3)]
        probe.release.set()
        running.result(timeout=5)
    assert probe.calls == 1
    assert all(not read.finished for read in reads)


def test_the_monitor_loop_recovers_from_a_tick_error_and_announces_changed_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: list[bool | Exception] = [RuntimeError("temporary database error"), True, False]
    emitted: list[str] = []
    stop = asyncio.Event()

    def advance() -> bool:
        if len(answers) == 1:
            stop.set()
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    services = SimpleNamespace(
        activation=SimpleNamespace(advance=advance), notifications=SimpleNamespace(emit=emitted.append)
    )
    monkeypatch.setattr("app.container.ACTIVATION_MONITOR_SECONDS", 0.0)
    asyncio.run(Services.run_activation_monitor(services, stop))  # type: ignore[arg-type]
    assert emitted == [ACTIVATION_EVENT]
