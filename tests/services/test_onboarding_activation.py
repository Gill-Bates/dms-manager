#!/usr/bin/env python3
#
# tests/services/test_onboarding_activation.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Wizard activation: initial provisioning, change set, external apply, rights, backup, audit, no faked success."""

from __future__ import annotations

import gc
import json
import logging
import weakref
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from passlib.hash import sha512_crypt

from app.adapters.formats import ACCOUNTS_FORMAT
from app.adapters.v17.start_set import v17_start_settings
from app.auth.roles import Role
from app.db.sqlite.repositories import DesiredStateRepository, SettingsRepository
from app.services.onboarding import OnboardingOptions, OnboardingService
from app.services.onboarding_activation import (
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
from app.services.ports import PermissionDeniedError
from app.services.staging import STATUS_STAGED
from app.services.tls_probe import CertificateInfo
from tests.auth.support import GOOD_LOGIN, World, build_world
from tests.services.doubles import build_staging
from tests.services.test_onboarding import DOMAIN, HOSTNAME, POSTMASTER_CREDENTIAL, identity
from tests.services.test_onboarding_tls import existing, issue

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


PRIVATE_MODE = 0o600


@dataclass
class Rig:
    world: World
    onboarding: OnboardingService
    activation: ActivationService
    directory: Path
    facts: dict[str, RunningFacts | None]

    @property
    def admin(self) -> Principal:
        return self.world.admin


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    world = build_world()
    onboarding = OnboardingService(world.database, world.auth, world.audit, lambda: "fresh", world.clock).with_options(
        OnboardingOptions(tls_dir=tmp_path / "tls")
    )
    facts: dict[str, RunningFacts | None] = {"now": None}
    CLOCK[0] = START
    activation = ActivationService(
        world.database,
        world.auth,
        world.audit,
        onboarding,
        ActivationOptions(
            tmp_path,
            staging=build_staging(world.database),
            probe=lambda: facts["now"],
            clock=world.clock,
            tls_dir=tmp_path / "tls",
            verification_time=lambda: CLOCK[0],
        ),
    )
    return Rig(world, onboarding, activation, tmp_path, facts)


def confirm(rig: Rig, tls: TlsInput | None = None) -> None:
    rig.onboarding.start(rig.admin)
    rig.onboarding.submit_identity(rig.admin, identity())
    rig.onboarding.submit_tls(rig.admin, tls or TlsInput(mode=TlsMode.SELF_SIGNED, acknowledge_untrusted=True))
    rig.onboarding.submit_profile(rig.admin)
    force = rig.onboarding._load()  # noqa: SLF001 - the recovery step needs the key ring, which is not under test here
    assert force is not None
    rig.onboarding._store({**force, "step": "confirmed"})  # noqa: SLF001


def expected_variables() -> dict[str, str]:
    return v17_start_settings(ssl_type="manual", postmaster=POSTMASTER, hostname=HOSTNAME)


def matching_facts() -> RunningFacts:
    return RunningFacts(variables=dict(expected_variables()), smtp=True, imap=True)


def values_dir(rig: Rig) -> Path:
    return rig.directory / "start"


def audit_results(rig: Rig, action: str) -> list[str]:
    return [row["result"] for row in rig.world.audit_rows(action)]


# --- initial provisioning ----------------------------------------------------------------------------------------


def test_initial_provisioning_writes_the_start_values_and_waits_for_the_external_apply(rig: Rig) -> None:
    confirm(rig)
    status = rig.activation.generate(rig.admin)
    written = {path.name: path.read_text() for path in values_dir(rig).iterdir()}
    assert written == expected_variables()
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert status.restart_required is True
    assert status.operation == "container_recreate"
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
    assert (rig.directory / "tls" / "privkey.pem").stat().st_mode & 0o777 == PRIVATE_MODE
    assert data.private_key_pem.get_secret_value().splitlines()[1] not in "".join(written.values())


def test_activation_refuses_when_the_taken_over_certificate_vanished(rig: Rig) -> None:
    confirm(rig, supplied_certificate())
    (rig.directory / "tls" / "privkey.pem").unlink()
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.ARTIFACT_UNWRITABLE
    assert not (values_dir(rig) / "OVERRIDE_HOSTNAME").exists()


def test_a_generated_file_alone_is_never_reported_as_applied(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    assert rig.activation.status(rig.admin).state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert rig.activation.verify(rig.admin).state is ActivationState.AWAITING_EXTERNAL_APPLY


def test_generating_before_the_confirmation_is_refused_and_writes_nothing(rig: Rig) -> None:
    rig.onboarding.start(rig.admin)
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.NOT_CONFIRMED
    assert not values_dir(rig).exists()


def test_an_unsafe_target_fails_without_touching_it_and_says_so(rig: Rig, tmp_path: Path) -> None:
    confirm(rig)
    outside = tmp_path / "elsewhere"
    outside.write_text("keep")
    values_dir(rig).mkdir()
    (values_dir(rig) / "OVERRIDE_HOSTNAME").symlink_to(outside)
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.admin)
    assert caught.value.code is ActivationErrorCode.ARTIFACT_UNWRITABLE
    assert outside.read_text() == "keep"
    assert rig.activation.status(rig.admin).state is ActivationState.FAILED
    assert audit_results(rig, "onboarding.activation.generate")[-1].startswith("failed")


# --- rights ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.OPERATOR.value, Role.READ_ONLY.value])
def test_a_user_without_the_rights_cannot_activate(rig: Rig, role: str) -> None:
    confirm(rig)
    rig.world.add_user("limited", role)
    with pytest.raises(PermissionDeniedError):
        rig.activation.generate(rig.world.login("limited"))
    assert not values_dir(rig).exists()
    assert "denied: permission" in audit_results(rig, "onboarding.activation.generate")


def test_a_second_user_cannot_activate_the_session_of_another(rig: Rig) -> None:
    confirm(rig)
    rig.world.add_user("second", Role.ADMINISTRATOR.value)
    with pytest.raises(ActivationError) as caught:
        rig.activation.generate(rig.world.login("second"))
    assert caught.value.code is ActivationErrorCode.NOT_CONFIRMED


# --- verification ------------------------------------------------------------------------------------------------


def test_verification_without_a_probe_never_succeeds(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert status.unknown


def test_an_unobservable_value_keeps_the_wait(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    facts = matching_facts()
    rig.facts["now"] = RunningFacts(variables=facts.variables, smtp=True, imap=None)
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert "imap" in status.unknown


def test_a_known_mismatch_inside_the_start_window_keeps_waiting(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    rig.facts["now"] = RunningFacts(
        variables={**expected_variables(), "OVERRIDE_HOSTNAME": "mx.other.de"}, smtp=True, imap=True
    )
    status = rig.activation.verify(rig.admin)
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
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
    assert audit_results(rig, "onboarding.activation.generate") == ["awaiting_external_apply"]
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
    assert not values_dir(rig).exists()


def test_a_start_parameter_change_is_staged_as_a_change_set_and_applies_nothing(rig: Rig) -> None:
    seed_snapshot(rig)
    view = rig.activation.stage_start_change(rig.admin, {"services.spamassassin.enabled": False})
    assert [item.logical_key for item in view.items] == ["services.spamassassin.enabled"]
    assert view.status == STATUS_STAGED
    assert not values_dir(rig).exists()
    assert audit_results(rig, "onboarding.activation.stage") == ["success"]


def test_staging_a_start_change_needs_the_rights(rig: Rig) -> None:
    rig.world.add_user("viewer", Role.READ_ONLY.value)
    with pytest.raises(PermissionDeniedError):
        rig.activation.stage_start_change(rig.world.login("viewer"), {"services.spamassassin.enabled": False})


# --- deployment verification and recovery -------------------------------------------------------------------------

DIGEST = "sha256:" + "c" * 64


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
        ActivationOptions(rig.directory, clock=rig.world.clock, tls_dir=rig.directory / "tls", **settings),  # type: ignore[arg-type]
    )


def test_a_fully_observed_deployment_confirms_the_activation_with_every_check_listed(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation()})
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.VERIFIED
    assert {check.name for check in status.checks} == set(CheckName)
    assert {check.result for check in status.checks} == {CheckResult.PASSED}


def test_a_check_that_cannot_be_observed_keeps_the_activation_unconfirmed(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation(imap=None, image_digest=None)})
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert {"imap", "image_digest"} <= set(status.unknown)
    assert status.mismatches == ()


def test_an_undeclared_digest_keeps_the_activation_unconfirmed(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation()}, declared_digest=None)
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert "image_digest" in status.unknown


def test_a_probe_that_cannot_reach_the_service_is_unknown_and_audited(rig: Rig) -> None:
    confirm(rig)
    holder: dict[str, object] = {"now": ProbeError("connection refused")}
    service = deep_service(rig, holder)
    service.generate(rig.admin)
    status = service.verify(rig.admin)
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert "service_available" in status.unknown
    assert audit_results(rig, "onboarding.activation.verify") == ["awaiting_external_apply"]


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
    assert service.verify(rig.admin).state is ActivationState.AWAITING_EXTERNAL_APPLY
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
    assert again.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert again.mismatches == ()
    assert service.verify(rig.admin).state is ActivationState.VERIFIED


def test_restoring_removes_the_written_start_values(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    status = rig.activation.restore_previous(rig.admin)
    assert list(values_dir(rig).iterdir()) == []
    assert status.restart_required is True
    assert audit_results(rig, "onboarding.activation.restore") == ["restored"]
    assert status.state is ActivationState.RESTORED


def test_restoring_needs_the_rights_and_a_generation(rig: Rig) -> None:
    confirm(rig)
    with pytest.raises(ActivationError) as caught:
        rig.activation.restore_previous(rig.admin)
    assert caught.value.code is ActivationErrorCode.NOT_GENERATED
    rig.activation.generate(rig.admin)
    assert values_dir(rig).is_dir()
    rig.world.add_user("limited", Role.OPERATOR.value)
    with pytest.raises(PermissionDeniedError):
        rig.activation.restore_previous(rig.world.login("limited"))


def test_a_restored_activation_cannot_be_verified_against_the_replaced_target(rig: Rig) -> None:
    confirm(rig)
    service = deep_service(rig, {"now": deep_observation()})
    service.generate(rig.admin)
    service.restore_previous(rig.admin)
    with pytest.raises(ActivationError) as caught:
        service.verify(rig.admin)
    assert caught.value.code is ActivationErrorCode.NOT_GENERATED


def test_the_wizard_password_logs_in_to_the_written_postmaster_account(rig: Rig) -> None:
    confirm(rig)
    rig.activation.generate(rig.admin)
    accounts = ACCOUNTS_FORMAT.parse((rig.directory / "postfix-accounts.cf").read_text()).entries
    assert [entry.address for entry in accounts] == [POSTMASTER]
    stored = accounts[0].password_hash.removeprefix("{SHA512-CRYPT}")
    assert sha512_crypt.verify(POSTMASTER_CREDENTIAL, stored)


# --- automatic activation and progress -----------------------------------------------------------------------------


def at_summary(rig: Rig) -> None:
    confirm(rig)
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
    progress = rig.activation.progress(rig.admin)
    assert progress.mail_server.value == "not_configured"
    assert set(stage_states(progress).values()) == {"pending"}
    assert progress.finished is False
    assert progress.production_ready is False


def test_a_deployment_that_passes_every_measured_check_is_running_but_not_production_ready(rig: Rig) -> None:
    at_summary(rig)
    service = deep_service(
        rig, {"now": deep_observation()}, not_measured=frozenset({CheckName.VERSION, CheckName.IMAGE_DIGEST})
    )
    service.activate(rig.admin)
    progress = service.progress(rig.admin)
    assert progress.finished is True
    assert progress.mail_server_running is True
    assert progress.production_ready is False
    assert any("not publicly trusted" in blocker for blocker in progress.production_blockers)
    assert set(progress.not_measured) == {"version", "image_digest"}
    assert "version" not in {check.name.value for check in progress.checks}


def test_a_hostname_mismatch_is_named_with_cause_value_and_correction_after_the_window(rig: Rig) -> None:
    at_summary(rig)
    holder: dict[str, object] = {"now": deep_observation(variables={"OVERRIDE_HOSTNAME": "mail.other.de"})}
    service = deep_service(rig, holder, not_measured=frozenset({CheckName.VERSION, CheckName.IMAGE_DIGEST}))
    service.activate(rig.admin)
    assert stage_states(service.progress(rig.admin))["services_checked"] == "running"
    late()
    progress = service.progress(rig.admin)
    assert progress.failed_stage is not None
    assert progress.failed_stage.value == "services_checked"
    problem = progress.stages[2].problems[0]
    assert "'mail.other.de'" in problem.cause
    assert HOSTNAME in problem.cause
    assert problem.value == HOSTNAME
    assert "hostname" in problem.correction
    assert any("docker compose up -d" in line for line in problem.technical)
    assert "docker compose" not in problem.correction


def test_a_server_that_never_answers_fails_the_starting_stage_with_the_endpoint(rig: Rig) -> None:
    at_summary(rig)
    down = deep_observation(running=False, smtp=False, imap=False, variables={})
    service = deep_service(rig, {"now": down}, endpoint="mailserver")
    service.activate(rig.admin)
    late()
    progress = service.progress(rig.admin)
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
    assert service.progress(rig.admin).failed_stage is not None
    holder["now"] = deep_observation()
    progress = service.retry(rig.admin)
    assert progress.finished is True


def test_an_unwritable_target_fails_the_first_stage_and_a_retry_writes_after_the_fix(rig: Rig) -> None:
    at_summary(rig)
    blocker = rig.directory / "start"
    blocker.write_text("not a directory")
    with pytest.raises(ActivationError) as caught:
        rig.activation.activate(rig.admin)
    assert caught.value.code is ActivationErrorCode.ARTIFACT_UNWRITABLE
    assert caught.value.value == str(rig.directory)
    assert caught.value.correction
    failed = rig.activation.progress(rig.admin)
    assert failed.failed_stage is not None
    assert failed.failed_stage.value == "configuration_written"
    blocker.unlink()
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
    ).with_options(OnboardingOptions(tls_dir=rig.directory / "tls"))
    return ActivationService(
        rig.world.database,
        rig.world.auth,
        rig.world.audit,
        onboarding,
        ActivationOptions(
            rig.directory,
            clock=rig.world.clock,
            tls_dir=rig.directory / "tls",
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
    first = service.progress(rig.admin)
    assert first.login_needed
    assert not first.finished
    late()
    after_window = service.progress(rig.admin)
    status = service.verify(rig.admin)
    assert after_window.login_needed
    assert not after_window.finished
    assert status.state is ActivationState.AWAITING_EXTERNAL_APPLY
    assert "auth_accepted" in status.unknown
    assert service.login_needed(rig.admin)


def test_a_correct_password_verifies_once_and_is_not_asked_for_again(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.VERIFIED
    assert service.status(rig.admin).state is ActivationState.VERIFIED
    late()
    again = service.progress(rig.admin)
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
        assert service.progress(rig.admin).login_needed
    assert service.check_postmaster_login(rig.admin, typed) is outcome
    late()
    assert service.status(rig.admin).state is not ActivationState.VERIFIED
    assert service.status(rig.admin).state is not ActivationState.FAILED
    assert service.login_needed(rig.admin) is asked_again
    assert not service.progress(rig.admin).finished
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
        repr(service.progress(rig.admin)),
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
        progress = service.progress(rig.admin)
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
    progress = service.progress(rig.admin)
    assert progress.finished
    assert progress.phase.value == "succeeded"
    assert set(item_states(progress).values()) == {"passed"}
    assert service.status(rig.admin).state is ActivationState.VERIFIED


def test_partly_reachable_services_keep_every_later_check_pending_without_a_message(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(imap=False, smtp=True, postmaster_exists=None, login_accepted=None))
    service = counting_service(rig, probe)
    service.activate(rig.admin)
    progress = service.progress(rig.admin)
    assert item_states(progress)["mail_server_reachable"] == "waiting"
    assert item_states(progress)["tls_configuration"] == "pending"
    assert item_states(progress)["postmaster_authentication"] == "pending"
    assert problem_free(progress)
    probe.observation = deep_observation()
    at(10)
    assert service.progress(rig.admin).finished


def test_measurements_follow_the_start_window_and_not_the_polling_rate(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=300.0)
    service.activate(rig.admin)
    assert probe.calls == 1
    for second in (1, 2.5, 4):
        at(second)
        service.progress(rig.admin)
    assert probe.calls == 1
    at(5)
    service.progress(rig.admin)
    assert probe.calls == TWO_CALLS
    at(8)
    service.progress(rig.admin)
    assert probe.calls == TWO_CALLS
    at(12.5)
    service.progress(rig.admin)
    assert probe.calls == THREE_CALLS


def test_a_server_that_never_answers_times_out_once_and_a_retry_proves_again_with_a_counted_window(rig: Rig) -> None:
    at_summary(rig)
    probe = CountingProbe(deep_observation(**DOWN))
    service = counting_service(rig, probe, grace_seconds=100.0, endpoint="mailserver")
    service.activate(rig.admin)
    at(99)
    assert problem_free(service.progress(rig.admin))
    at(101)
    timed_out = service.progress(rig.admin)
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
    assert service.progress(rig.admin).timed_out
    assert probe.calls == calls
    probe.observation = deep_observation()
    at(200)
    again = service.retry(rig.admin)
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
    assert service.progress(rig.admin).timed_out


def test_a_retry_does_not_keep_an_earlier_login_proof(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.VERIFIED
    probe.mode = "down"
    late()
    assert service.progress(rig.admin).phase.value == "action_required"
    service.retry(rig.admin)
    assert stored_record(rig)["login_proven"] is False


def test_a_certificate_for_another_host_waits_in_the_window_and_then_names_one_precise_problem(rig: Rig) -> None:
    at_summary(rig)
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    other = CertificateInfo(("mail.other.de",), now - timedelta(days=1), now + timedelta(days=60))
    probe = CountingProbe(deep_observation(smtp_certificate=other, imap_certificate=other))
    service = counting_service(rig, probe, grace_seconds=100.0)
    service.activate(rig.admin)
    inside = service.progress(rig.admin)
    assert item_states(inside) == {
        "configuration_written": "passed",
        "mail_server_reachable": "passed",
        "tls_configuration": "waiting",
        "postmaster_authentication": "pending",
    }
    assert problem_free(inside)
    at(101)
    failed = service.progress(rig.admin)
    assert item_states(failed)["tls_configuration"] == "failed"
    assert item_states(failed)["postmaster_authentication"] == "pending"
    problems = [item.problem for item in failed.items if item.problem]
    assert len(problems) == 1
    assert "certificate" in problems[0].cause
    assert problems[0].value == HOSTNAME
    assert any("tls_hostname" in line for line in problems[0].technical)


def test_the_password_prompt_appears_only_once_the_server_is_ready_and_then_with_the_exact_text(rig: Rig) -> None:
    service, probe = activated_then_restarted(rig, LoginProbe("down"))
    waiting = service.progress(rig.admin)
    assert not waiting.login_needed
    assert not service.login_needed(rig.admin)
    assert waiting.message == ""
    probe.mode = "up"
    at(10)
    ready = service.progress(rig.admin)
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
    progress = service.progress(rig.admin)
    assert progress.login_needed
    assert not progress.finished
    problems = [item.problem for item in progress.items if item.problem]
    assert [problem.cause for problem in problems] == ["The mail server refused the postmaster password"]
    assert WRONG_TYPED not in repr(progress)


def test_a_server_that_accepts_a_wrong_password_is_a_precise_failure_and_never_verified(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    at(10)
    service.progress(rig.admin)
    probe = CountingProbe(deep_observation(wrong_login_rejected=False))
    service = deep_service(rig, {"now": None}, deployment_probe=probe)
    assert service.check_postmaster_login(rig.admin, POSTMASTER_CREDENTIAL) is LoginOutcome.REJECTION_FAILED
    assert service.status(rig.admin).state is not ActivationState.VERIFIED
    assert not service.progress(rig.admin).finished
    assert POSTMASTER_CREDENTIAL not in repr(service.progress(rig.admin))


def test_the_wizard_password_in_memory_is_used_without_a_prompt_and_only_counts_with_proven_imaps(rig: Rig) -> None:
    at_summary(rig)
    seen: list[bool] = []

    def probe(target: ProbeTarget) -> DeploymentObservation:
        seen.append(target.postmaster_password is not None)
        return deep_observation(imap=False, smtp=True)

    service = deep_service(rig, {"now": None}, deployment_probe=probe, not_measured=NO_MEASURED)
    service.activate(rig.admin)
    waiting = service.progress(rig.admin)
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
    service = counting_service(rig, probe, grace_seconds=300.0)
    service.activate(rig.admin)
    at(20)
    before = service.progress(rig.admin)
    restarted = counting_service(rig, probe, grace_seconds=300.0)
    at(25)
    after = restarted.progress(rig.admin)
    assert after.version == before.version
    assert before.window_remaining_seconds == GRACE - 20
    assert after.window_remaining_seconds == GRACE - 25
    assert item_states(after) == item_states(before)
    assert after.error is None
    probe.observation = deep_observation()
    at(40)
    assert restarted.progress(rig.admin).version != before.version


def test_the_main_error_is_one_item_and_a_refused_typed_password_is_not_a_retry(rig: Rig) -> None:
    service, _ = activated_then_restarted(rig)
    assert service.check_postmaster_login(rig.admin, WRONG_TYPED) is LoginOutcome.REFUSED
    refused = service.progress(rig.admin)
    assert refused.error is not None
    assert refused.error.name.value == "postmaster_authentication"
    assert not refused.retryable
    assert refused.window_remaining_seconds is None
    problem = refused.error.problem
    assert problem is not None
    assert "docker" not in " ".join((problem.cause, problem.correction))
