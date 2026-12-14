#!/usr/bin/env python3
#
# tests/services/test_onboarding_steps.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Wizard steps TLS, profile and recovery package: order, confirmation duty and key protection."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.adapters.capability_matrix import Evidence, load_matrix
from app.auth.roles import Role
from app.auth.service import Principal
from app.security.crypto import EncryptionKey, KeyRing, generate_key_text
from app.services import onboarding as onboarding_module
from app.services.onboarding import (
    OnboardingError,
    OnboardingErrorCode,
    OnboardingOptions,
    OnboardingService,
    OnboardingStep,
)
from app.services.onboarding_tls import TlsAssessment, TlsInput, TlsMode
from tests.auth.support import World, build_world
from tests.executor_world import ExecutorWorld
from tests.services.test_onboarding import HOSTNAME, identity, second_admin
from tests.services.test_onboarding_tls import existing, issue

SELF_SIGNED = TlsInput(mode=TlsMode.SELF_SIGNED)
VALID_START = timedelta(days=-4)
PRIVATE_MODE, PUBLIC_MODE, CHAIN_LENGTH = 0o400, 0o644, 2
FILE_BITS = 0o777


@dataclass
class Rig:
    world: World
    service: OnboardingService
    ring: KeyRing
    admin: Principal
    tls: Path


@pytest.fixture
def rig(executor_world: ExecutorWorld) -> Rig:
    world = build_world()
    ring = KeyRing(EncryptionKey.from_text(generate_key_text()), (EncryptionKey.from_text(generate_key_text()),))
    service = OnboardingService(world.database, world.auth, world.audit, lambda: "fresh", world.clock).with_options(
        OnboardingOptions(key_ring=lambda: ring)
    )
    return Rig(world, service, ring, world.admin, executor_world.paths.tls_dir)


def to_tls(rig: Rig) -> None:
    rig.service.start(rig.admin)
    rig.service.submit_version(rig.admin)
    rig.service.submit_identity(rig.admin, identity())


def to_profile(rig: Rig) -> None:
    to_tls(rig)
    rig.service.submit_tls(rig.admin, SELF_SIGNED)


def to_recovery(rig: Rig) -> None:
    to_profile(rig)
    rig.service.submit_profile(rig.admin)


def stored_text(rig: Rig) -> str:
    settings = rig.world.database.query_all("SELECT * FROM settings_values")
    audit = rig.world.database.query_all("SELECT * FROM audit_log")
    return json.dumps([dict(row) for row in (*settings, *audit)], default=str)


# --- TLS step --------------------------------------------------------------------------------------------------


def test_the_tls_step_needs_the_identity_first(rig: Rig) -> None:
    rig.service.start(rig.admin)
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_tls(rig.admin, SELF_SIGNED)
    assert caught.value.code is OnboardingErrorCode.WRONG_STEP


def test_a_self_signed_choice_moves_on_and_is_marked_local_test_only(rig: Rig) -> None:
    to_tls(rig)
    progress = rig.service.submit_tls(rig.admin, SELF_SIGNED)
    assert progress.step is OnboardingStep.PROFILE
    assert progress.tls is not None
    assert (progress.tls.mode, progress.tls.trust) == ("self_signed", "local_test_only")
    assert progress.tls.production_ready is False
    assert progress.tls.warnings


def test_a_refused_certificate_changes_nothing_and_is_audited(rig: Rig) -> None:
    to_tls(rig)
    authority = issue("Test Root CA", ca=True, valid=(VALID_START, timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(timedelta(days=-100), timedelta(days=-3)))
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_tls(rig.admin, existing(leaf, authority))
    assert caught.value.code is OnboardingErrorCode.INVALID_INPUT
    assert "expired" in caught.value.problems["certificate_pem"]
    assert rig.service.progress(rig.admin).step is OnboardingStep.TLS
    assert rig.world.audit_rows("onboarding.tls")[-1]["result"] == "rejected: invalid_input"


def test_a_valid_certificate_keeps_only_its_fingerprint(rig: Rig) -> None:
    to_tls(rig)
    authority = issue("Test Root CA", ca=True, valid=(VALID_START, timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(VALID_START, timedelta(days=90)))
    progress = rig.service.submit_tls(rig.admin, existing(leaf, authority))
    assert progress.tls is not None
    assert progress.tls.fingerprint
    assert progress.tls.trust == "not_publicly_trusted"
    text = stored_text(rig) + repr(progress)
    assert "BEGIN" not in text
    assert leaf.key_pem.splitlines()[1] not in text


def test_the_external_mode_is_recorded_without_material(rig: Rig) -> None:
    to_tls(rig)
    progress = rig.service.submit_tls(rig.admin, TlsInput(mode=TlsMode.EXTERNAL))
    assert progress.tls is not None
    assert (progress.tls.mode, progress.tls.trust) == ("external", "unverified")
    assert "Externally managed" in progress.tls.warnings[0]
    assert not list(rig.tls.iterdir())


def test_the_self_signed_choice_writes_nothing_in_the_tls_step(rig: Rig) -> None:
    to_profile(rig)
    assert not list(rig.tls.iterdir())


def supplied(*, san: str = HOSTNAME) -> tuple[TlsInput, object]:
    authority = issue("Test Root CA", ca=True, valid=(VALID_START, timedelta(days=3650)))
    leaf = issue(HOSTNAME, authority, san=san, valid=(VALID_START, timedelta(days=90)))
    return existing(leaf, authority), leaf


def test_an_existing_certificate_is_installed_with_private_key_modes(rig: Rig) -> None:
    to_tls(rig)
    data, leaf = supplied()
    rig.service.submit_tls(rig.admin, data)
    key_file, chain_file = rig.tls / "privkey.pem", rig.tls / "fullchain.pem"
    assert chain_file.read_text().count("BEGIN CERTIFICATE") == CHAIN_LENGTH
    assert chain_file.stat().st_mode & FILE_BITS == PUBLIC_MODE
    assert key_file.stat().st_mode & FILE_BITS == PRIVATE_MODE
    assert "PRIVATE KEY" in key_file.read_text()
    assert leaf.pem.splitlines()[1] in chain_file.read_text()


def test_the_installed_key_never_reaches_the_database_the_audit_or_the_log(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    to_tls(rig)
    data, leaf = supplied()
    with caplog.at_level(logging.DEBUG):
        progress = rig.service.submit_tls(rig.admin, data)
    body = leaf.key_pem.splitlines()[1]
    assert body not in stored_text(rig) + repr(progress) + caplog.text + repr(data)
    assert "PRIVATE KEY" not in stored_text(rig) + caplog.text


@pytest.mark.parametrize("fault", ["key", "host", "expired"])
def test_a_refused_certificate_installs_nothing(rig: Rig, fault: str) -> None:
    to_tls(rig)
    if fault == "key":
        authority = issue("Test Root CA", ca=True, valid=(VALID_START, timedelta(days=3650)))
        leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(VALID_START, timedelta(days=90)))
        data = existing(leaf, authority, key=issue(HOSTNAME, authority, san=HOSTNAME))
    elif fault == "expired":
        authority = issue("Test Root CA", ca=True, valid=(VALID_START, timedelta(days=3650)))
        leaf = issue(HOSTNAME, authority, san=HOSTNAME, valid=(timedelta(days=-100), timedelta(days=-3)))
        data = existing(leaf, authority)
    else:
        data, _ = supplied(san="other.example.org")
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_tls(rig.admin, data)
    assert caught.value.code is OnboardingErrorCode.INVALID_INPUT
    assert not list(rig.tls.iterdir())


def test_a_blocked_tls_directory_refuses_the_step_and_keeps_it_open(rig: Rig) -> None:
    to_tls(rig)
    rig.tls.rmdir()
    rig.tls.symlink_to(rig.tls.parent)
    data, _ = supplied()
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_tls(rig.admin, data)
    assert "could not be installed" in caught.value.problems["mode"]
    assert rig.service.progress(rig.admin).step is OnboardingStep.TLS
    assert rig.world.audit_rows("onboarding.tls")[-1]["result"] == "rejected: install_failed"


def test_a_session_taken_over_during_the_tls_step_installs_no_certificate(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    to_tls(rig)
    other = second_admin(rig.world)
    real_assess = onboarding_module.assess_tls

    def assess_then_lose_the_session(
        data: TlsInput, hostname: str, *, now: datetime | None = None, trust_cafile: Path | None = None
    ) -> TlsAssessment:
        result = real_assess(data, hostname, now=now, trust_cafile=trust_cafile)
        rig.service.take_over(other)
        return result

    monkeypatch.setattr(onboarding_module, "assess_tls", assess_then_lose_the_session)
    data, _ = supplied()
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_tls(rig.admin, data)
    assert caught.value.code is OnboardingErrorCode.NOT_OWNER
    assert not list(rig.tls.iterdir())


def test_choosing_tls_again_resets_the_later_steps(rig: Rig) -> None:
    to_recovery(rig)
    rig.service.export_recovery(rig.admin)
    progress = rig.service.submit_tls(rig.admin, TlsInput(mode=TlsMode.EXTERNAL))
    assert progress.step is OnboardingStep.PROFILE
    assert progress.profile is None
    assert progress.recovery_exported is False


# --- profile step ----------------------------------------------------------------------------------------------


def test_the_profile_needs_the_tls_step_first(rig: Rig) -> None:
    to_tls(rig)
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_profile(rig.admin)
    assert caught.value.code is OnboardingErrorCode.WRONG_STEP


def test_the_baseline_needs_no_acknowledgement_and_is_the_starting_proposal(rig: Rig) -> None:
    to_profile(rig)
    progress = rig.service.submit_profile(rig.admin)
    assert progress.step is OnboardingStep.RECOVERY
    assert progress.profile == "dms-17-starting-proposal"


def test_a_baseline_value_the_matrix_proves_unsupported_refuses_the_step(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    to_profile(rig)
    matrix = load_matrix()
    unsafe = [
        function.model_copy(
            update={
                "variables": [
                    variable.model_copy(update={"verification": Evidence.NOT_FEASIBLE})
                    if variable.name == "ENABLE_RSPAMD"
                    else variable
                    for variable in function.variables
                ]
            }
        )
        for function in matrix.functions
    ]
    monkeypatch.setattr(rig.service, "_matrix", lambda: matrix.model_copy(update={"functions": unsafe}))
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_profile(rig.admin)
    assert caught.value.code is OnboardingErrorCode.INVALID_INPUT
    assert "ENABLE_RSPAMD" in caught.value.problems["profile"]
    assert rig.service.progress(rig.admin).step is OnboardingStep.PROFILE


# --- recovery package ------------------------------------------------------------------------------------------


def test_the_export_is_only_possible_in_the_recovery_step(rig: Rig) -> None:
    to_profile(rig)
    with pytest.raises(OnboardingError) as caught:
        rig.service.export_recovery(rig.admin)
    assert caught.value.code is OnboardingErrorCode.WRONG_STEP


def test_the_package_holds_the_backup_keys_and_marks_the_export(rig: Rig) -> None:
    to_recovery(rig)
    package = rig.service.export_recovery(rig.admin)
    content = json.loads(package.content)
    assert content["backup_key"] == base64.b64encode(rig.ring.active.material).decode()
    assert content["previous_keys"] == [base64.b64encode(rig.ring.previous[0].material).decode()]
    assert content["key_id"] == rig.ring.active.key_id
    assert package.filename.endswith(".json")
    assert rig.service.progress(rig.admin).recovery_exported is True


def test_the_key_never_reaches_the_representation_audit_storage_or_logs(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    to_recovery(rig)
    with caplog.at_level(logging.DEBUG):
        package = rig.service.export_recovery(rig.admin)
        progress = rig.service.progress(rig.admin)
    secrets = [base64.b64encode(key.material).decode() for key in (rig.ring.active, *rig.ring.previous)]
    visible = repr(package) + repr(progress) + stored_text(rig) + caplog.text
    for secret in secrets:
        assert secret not in visible
    assert rig.world.audit_rows("onboarding.recovery_export")[-1]["result"] == "success"


def test_a_missing_key_source_is_reported_not_simulated(rig: Rig) -> None:
    service = OnboardingService(rig.world.database, rig.world.auth, rig.world.audit, lambda: "fresh", rig.world.clock)
    to_recovery(rig)
    with pytest.raises(OnboardingError) as caught:
        service.export_recovery(rig.admin)
    assert caught.value.code is OnboardingErrorCode.RECOVERY_UNAVAILABLE


def test_the_step_cannot_be_completed_without_an_export(rig: Rig) -> None:
    to_recovery(rig)
    with pytest.raises(OnboardingError) as caught:
        rig.service.confirm_recovery(rig.admin)
    assert caught.value.code is OnboardingErrorCode.INVALID_INPUT
    assert "recovery_exported" in caught.value.problems


def test_the_confirmed_recovery_step_leads_to_the_summary_and_the_final_confirmation(rig: Rig) -> None:
    to_recovery(rig)
    rig.service.export_recovery(rig.admin)
    assert rig.service.confirm_recovery(rig.admin).step is OnboardingStep.SUMMARY
    assert rig.service.confirm(rig.admin).step is OnboardingStep.CONFIRMED
    assert rig.world.audit_rows("onboarding.recovery_confirm")[-1]["result"] == "success"


def test_the_summary_cannot_be_reached_by_confirming_a_skipped_recovery(rig: Rig) -> None:
    to_recovery(rig)
    with pytest.raises(OnboardingError):
        rig.service.confirm(rig.admin)


def test_another_user_cannot_export_the_package(rig: Rig) -> None:
    to_recovery(rig)
    rig.world.add_user("second", "administrator")
    other = rig.world.login("second")
    with pytest.raises(OnboardingError) as caught:
        rig.service.export_recovery(other)
    assert caught.value.code is OnboardingErrorCode.NOT_OWNER


def test_an_api_key_cannot_export_the_package(rig: Rig) -> None:
    to_recovery(rig)
    key = Principal(kind="apikey", name="apikey:1", role=Role.ADMINISTRATOR, key_id=1)
    with pytest.raises(OnboardingError) as caught:
        rig.service.export_recovery(key)
    assert caught.value.code is OnboardingErrorCode.SESSION_REQUIRED


def test_the_recovery_export_needs_the_session_of_the_owner_and_no_password_confirmation(rig: Rig) -> None:
    to_recovery(rig)
    fresh_session = rig.world.login("root")
    assert rig.service.export_recovery(fresh_session).content
    rig.world.clock.advance(minutes=6)
    assert rig.service.export_recovery(fresh_session).content
