#!/usr/bin/env python3
#
# tests/services/test_onboarding.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Onboarding state machine, persistence, authorization, re-authentication and input validation."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.adapters.version_declaration import SHIPPED_RELEASE, Declaration
from app.auth.passwords import hash_password
from app.auth.roles import Role
from app.auth.service import Principal
from app.db.sqlite.repositories import DesiredStateRepository, SettingsRepository, UserRepository
from app.services.onboarding import (
    SETTING_KEY,
    IdentityInput,
    OfferReason,
    OnboardingError,
    OnboardingErrorCode,
    OnboardingOptions,
    OnboardingService,
    OnboardingStep,
    suggest_identity,
    validate_identity,
)
from app.services.ports import PermissionDeniedError
from tests.auth.support import GOOD_LOGIN, OTHER_LOGIN, World, build_world
from tests.services.doubles import FastPasswordParameters

HOSTNAME = "mail.acme-corp.de"
DOMAIN = "acme-corp.de"
POSTMASTER = "postmaster@acme-corp.de"
POSTMASTER_CREDENTIAL = "Tr1cky-Postmaster-Pass"
SHORT = "a"
LOCAL_PART = "postmaster"


@dataclass
class Rig:
    world: World
    service: OnboardingService
    config: dict[str, str]

    def build(self) -> OnboardingService:
        return OnboardingService(
            self.world.database, self.world.auth, self.world.audit, lambda: self.config["state"], self.world.clock
        )


@pytest.fixture
def rig() -> Rig:
    world = build_world()
    config = {"state": "fresh"}
    built = Rig(world, None, config)  # type: ignore[arg-type]
    built.service = built.build()
    return built


def identity(**changes: object) -> IdentityInput:
    values: dict[str, object] = {
        "hostname": HOSTNAME,
        "mail_domain": DOMAIN,
        "postmaster_password": POSTMASTER_CREDENTIAL,
    }
    values.update(changes)
    return IdentityInput(**values)  # type: ignore[arg-type]


def second_admin(world: World, name: str = "second") -> Principal:
    world.add_user(name, "administrator")
    return world.login(name)


def force_step(rig: Rig, step: OnboardingStep) -> None:
    """Place the stored session at a step without running the steps before it."""
    settings = SettingsRepository(rig.world.database)
    settings.set(SETTING_KEY, {**settings.get(SETTING_KEY), "step": step.value})


def to_summary(rig: Rig) -> Principal:
    """Reach the summary step through the identity step; the TLS, profile and recovery steps are skipped."""
    admin = rig.world.admin
    rig.service.start(admin)
    rig.service.submit_version(admin)
    rig.service.submit_identity(admin, identity())
    force_step(rig, OnboardingStep.SUMMARY)
    return admin


# --- offer: the wizard is only offered where the installation state justifies it -------------------------------


@pytest.mark.parametrize("state", ["fresh", "pending"])
def test_the_wizard_is_offered_for_a_new_or_interrupted_installation(rig: Rig, state: str) -> None:
    rig.config["state"] = state
    offer = rig.service.offer()
    assert offer.offered is True
    assert offer.reason is OfferReason.OFFERED


@pytest.mark.parametrize("state", ["complete", "existing"])
def test_an_existing_installation_gets_no_wizard(rig: Rig, state: str) -> None:
    rig.config["state"] = state
    offer = rig.service.offer()
    assert (offer.offered, offer.reason) == (False, OfferReason.EXISTING_INSTALLATION)
    with pytest.raises(OnboardingError) as caught:
        rig.service.start(rig.world.admin)
    assert caught.value.code is OnboardingErrorCode.NOT_OFFERED
    assert rig.world.database.query_one("SELECT 1 FROM settings_values WHERE key LIKE 'onboarding%'") is None


def test_a_confirmed_desired_state_snapshot_means_no_wizard(rig: Rig) -> None:
    DesiredStateRepository(rig.world.database).append("bootstrap", "root", {"settings": {}})
    assert rig.service.offer().reason is OfferReason.EXISTING_INSTALLATION


def test_an_undeterminable_state_is_never_offered(rig: Rig) -> None:
    def broken() -> str:
        raise OSError

    service = OnboardingService(rig.world.database, rig.world.auth, rig.world.audit, broken, rig.world.clock)
    assert service.offer().reason is OfferReason.UNDETERMINABLE
    assert service.offer().offered is False
    with pytest.raises(OnboardingError):
        service.start(rig.world.admin)


# --- authentication and authorization --------------------------------------------------------------------------


def test_the_required_password_change_comes_first(rig: Rig) -> None:
    world = rig.world
    UserRepository(world.database).create(
        "fresh",
        hash_password(GOOD_LOGIN, FastPasswordParameters(1000)),
        Role.ADMINISTRATOR.value,
        must_change_password=True,
    )
    pending = world.login("fresh")
    assert pending.must_change_password is True
    with pytest.raises(OnboardingError) as caught:
        rig.service.start(pending)
    assert caught.value.code is OnboardingErrorCode.ACCOUNT_SETUP_PENDING


def test_a_stale_principal_is_checked_against_the_stored_flag(rig: Rig) -> None:
    world = rig.world
    users = UserRepository(world.database)
    user_id = users.create(
        "late",
        hash_password(GOOD_LOGIN, FastPasswordParameters(1000)),
        Role.ADMINISTRATOR.value,
        must_change_password=True,
    )
    stale = world.login("late")
    assert users.change_required_password(
        user_id, users.get(user_id)["pwd_hash"], hash_password(OTHER_LOGIN, FastPasswordParameters(1000))
    )
    assert rig.service.start(stale).step is OnboardingStep.VERSION


@pytest.mark.parametrize("role", [Role.OPERATOR.value, Role.READ_ONLY.value])
def test_only_a_user_with_the_rights_may_onboard(rig: Rig, role: str) -> None:
    rig.world.add_user("limited", role)
    limited = rig.world.login("limited")
    with pytest.raises(PermissionDeniedError):
        rig.service.start(limited)
    assert rig.world.audit_rows("onboarding.start")[-1]["result"].startswith("denied")


def test_an_api_key_cannot_onboard(rig: Rig) -> None:
    key = Principal(kind="apikey", name="apikey:1", role=Role.ADMINISTRATOR, key_id=1)
    with pytest.raises(OnboardingError) as caught:
        rig.service.start(key)
    assert caught.value.code is OnboardingErrorCode.SESSION_REQUIRED


# --- state machine and persistence -----------------------------------------------------------------------------


def test_the_flow_starts_at_the_version_step_and_moves_only_forward(rig: Rig) -> None:
    admin = rig.world.admin
    assert tuple(OnboardingStep)[:3] == (OnboardingStep.VERSION, OnboardingStep.IDENTITY, OnboardingStep.TLS)
    assert rig.service.start(admin).step is OnboardingStep.VERSION
    assert rig.service.submit_version(admin).step is OnboardingStep.IDENTITY
    progress = rig.service.submit_identity(admin, identity())
    assert progress.step is OnboardingStep.TLS
    assert progress.identity is not None
    assert (progress.identity.hostname, progress.identity.mail_domain) == (HOSTNAME, DOMAIN)
    assert progress.identity.postmaster_address == POSTMASTER


# --- step 1: the DMS version ---------------------------------------------------------------------------------
def test_the_shipped_release_is_supported_and_the_identity_waits_for_the_version_step(rig: Rig) -> None:
    admin = rig.world.admin
    check = rig.service.version_check()
    assert (check.supported, check.reason) == (True, None)
    assert check.declared_version == check.expected_version
    rig.service.start(admin)
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_identity(admin, identity())
    assert caught.value.code is OnboardingErrorCode.WRONG_STEP
    assert rig.service.submit_version(admin).step is OnboardingStep.IDENTITY
    assert rig.world.audit_rows("onboarding.version")[-1]["result"] == "success"


@pytest.mark.parametrize(
    ("declared", "reason"),
    [
        (Declaration("16.0.0", "sha256:" + "a" * 64), "not a verified combination"),
        (Declaration(SHIPPED_RELEASE.version, "sha256:" + "b" * 64), "not a verified combination"),
        (Declaration(SHIPPED_RELEASE.version, "latest"), "image digest"),
        (Declaration("", ""), "image digest"),
    ],
)
def test_an_unsupported_declaration_fails_and_refuses_the_next_step(
    rig: Rig, declared: Declaration, reason: str
) -> None:
    admin = rig.world.admin
    service = rig.build().with_options(OnboardingOptions(declaration=lambda: declared))
    assert service.version_check().supported is False
    service.start(admin)
    with pytest.raises(OnboardingError) as caught:
        service.submit_version(admin)
    assert caught.value.code is OnboardingErrorCode.INVALID_INPUT
    assert reason in caught.value.problems["version"]
    assert service.progress(admin).step is OnboardingStep.VERSION
    assert rig.world.audit_rows("onboarding.version")[-1]["result"] == "rejected: unsupported_version"
    with pytest.raises(OnboardingError) as wrong:
        service.submit_identity(admin, identity())
    assert wrong.value.code is OnboardingErrorCode.WRONG_STEP


def test_nothing_works_before_the_session_was_started(rig: Rig) -> None:
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_identity(rig.world.admin, identity())
    assert caught.value.code is OnboardingErrorCode.NOT_STARTED


@pytest.mark.parametrize(
    "step", [OnboardingStep.VERSION, OnboardingStep.IDENTITY, OnboardingStep.TLS, OnboardingStep.PROFILE]
)
def test_confirmation_needs_the_summary_step(rig: Rig, step: OnboardingStep) -> None:
    admin = rig.world.admin
    rig.service.start(admin)
    force_step(rig, step)
    with pytest.raises(OnboardingError) as caught:
        rig.service.confirm(admin)
    assert caught.value.code is OnboardingErrorCode.WRONG_STEP


def test_confirmation_only_marks_the_input_and_creates_no_snapshot(rig: Rig) -> None:
    admin = to_summary(rig)
    progress = rig.service.confirm(admin)
    assert progress.step is OnboardingStep.CONFIRMED
    assert DesiredStateRepository(rig.world.database).latest() is None
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_identity(admin, identity())
    assert caught.value.code is OnboardingErrorCode.WRONG_STEP


def test_a_corrected_identity_resets_the_later_steps(rig: Rig) -> None:
    admin = to_summary(rig)
    progress = rig.service.submit_identity(admin, identity(hostname="mx.acme-corp.de"))
    assert progress.step is OnboardingStep.TLS
    assert progress.identity is not None
    assert progress.identity.hostname == "mx.acme-corp.de"


def test_the_flow_resumes_after_a_browser_restart_and_a_new_service_instance(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    rig.service.submit_version(rig.world.admin)
    rig.service.submit_identity(rig.world.admin, identity())
    rig.world.clock.advance(minutes=5)
    new_login = rig.world.login("root")
    resumed = rig.build().start(new_login)
    assert resumed.step is OnboardingStep.TLS
    assert resumed.identity is not None
    assert resumed.identity.mail_domain == DOMAIN
    assert rig.build().progress(new_login).step is OnboardingStep.TLS


def test_the_postmaster_password_is_never_stored_in_plain_text_or_shown(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    rig.service.submit_version(rig.world.admin)
    progress = rig.service.submit_identity(rig.world.admin, identity())
    assert POSTMASTER_CREDENTIAL not in repr(progress)
    database = rig.world.database
    rows = [*database.query_all("SELECT * FROM settings_values"), *database.query_all("SELECT * FROM audit_log")]
    stored = " ".join(str(dict(row)) for row in rows)
    assert POSTMASTER_CREDENTIAL not in stored
    assert GOOD_LOGIN not in stored
    assert rig.service.postmaster_hash(rig.world.admin).startswith("{SHA512-CRYPT}$6$")
    assert progress.identity is not None
    assert progress.identity.postmaster_password_set is True


def test_every_state_change_is_audited_without_secrets(rig: Rig) -> None:
    admin = to_summary(rig)
    rig.service.confirm(admin)
    actions = [row["action"] for row in rig.world.audit_rows() if row["action"].startswith("onboarding.")]
    assert actions == ["onboarding.start", "onboarding.version", "onboarding.identity", "onboarding.confirm"]
    assert all(POSTMASTER_CREDENTIAL not in str(row) for row in rig.world.audit_rows())


# --- no second parallel session -------------------------------------------------------------------------------


def test_a_second_administrator_cannot_start_a_parallel_session(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    other = second_admin(rig.world)
    with pytest.raises(OnboardingError) as caught:
        rig.service.start(other)
    assert caught.value.code is OnboardingErrorCode.SESSION_ACTIVE
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_identity(other, identity())
    assert caught.value.code is OnboardingErrorCode.NOT_OWNER
    with pytest.raises(OnboardingError):
        rig.service.progress(other)


def test_the_owner_may_start_again_from_a_second_browser(rig: Rig) -> None:
    first = rig.service.start(rig.world.admin)
    again = rig.service.start(rig.world.login("root"))
    assert again.step is first.step
    assert again.owner == "root"


def test_an_expired_lease_can_be_taken_over_by_another_administrator(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    other = second_admin(rig.world)
    rig.world.clock.advance(minutes=29)
    with pytest.raises(OnboardingError):
        rig.service.start(other)
    rig.world.clock.advance(minutes=2)
    assert rig.service.start(other).owner == "second"
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_identity(rig.world.admin, identity())
    assert caught.value.code is OnboardingErrorCode.NOT_OWNER


def test_every_call_of_the_owner_extends_the_lease(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    other = second_admin(rig.world)
    for _ in range(3):
        rig.world.clock.advance(minutes=20)
        rig.service.progress(rig.world.admin)
    with pytest.raises(OnboardingError) as caught:
        rig.service.start(other)
    assert caught.value.code is OnboardingErrorCode.SESSION_ACTIVE


def test_an_explicit_takeover_needs_the_rights(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    other = second_admin(rig.world)
    rig.world.add_user("viewer", Role.READ_ONLY.value)
    with pytest.raises(PermissionDeniedError):
        rig.service.take_over(rig.world.login("viewer"))
    assert rig.service.take_over(other).owner == "second"
    assert rig.world.audit_rows("onboarding.take_over")[-1]["result"] == "success"


def test_a_cancelled_session_drops_the_input_and_frees_the_slot(rig: Rig) -> None:
    admin = rig.world.admin
    rig.service.start(admin)
    rig.service.submit_version(admin)
    rig.service.submit_identity(admin, identity())
    rig.service.cancel(admin)
    other = second_admin(rig.world)
    progress = rig.service.start(other)
    assert progress.step is OnboardingStep.VERSION
    assert progress.identity is None
    with pytest.raises(OnboardingError):
        rig.service.postmaster_hash(other)


def test_only_the_owner_may_cancel(rig: Rig) -> None:
    rig.service.start(rig.world.admin)
    with pytest.raises(OnboardingError) as caught:
        rig.service.cancel(second_admin(rig.world))
    assert caught.value.code is OnboardingErrorCode.NOT_OWNER


# --- input validation ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"hostname": ""}, "hostname"),
        ({"hostname": "localhost"}, "hostname"),
        ({"hostname": "mail.localhost"}, "hostname"),
        ({"hostname": "mailserver"}, "hostname"),
        ({"hostname": "192.168.1.10"}, "hostname"),
        ({"hostname": "Mail.Acme-Corp.de"}, "hostname"),
        ({"hostname": "mail.example.com"}, "hostname"),
        ({"hostname": "mail.acme-corp.invalid"}, "hostname"),
        ({"hostname": "-mail.acme-corp.de"}, "hostname"),
        ({"hostname": "mail..acme-corp.de"}, "hostname"),
        ({"hostname": "mail.acme-corp.de."}, "hostname"),
        ({"hostname": "mail.acme_corp.de"}, "hostname"),
        ({"hostname": "m" * 64 + ".acme-corp.de"}, "hostname"),
        ({"mail_domain": ""}, "mail_domain"),
        ({"mail_domain": "localhost"}, "mail_domain"),
        ({"mail_domain": "example.org"}, "mail_domain"),
        ({"mail_domain": "acme-corp"}, "mail_domain"),
        ({"mail_domain": "user@acme-corp.de"}, "mail_domain"),
        ({"mail_domain": "acme-corp.de\nBcc: x@evil.de"}, "mail_domain"),
        ({"mail_domain": "acme-corp.test"}, "mail_domain"),
        ({"postmaster_password": ""}, "postmaster_password"),
        ({"postmaster_password": "short1A"}, "postmaster_password"),
        ({"postmaster_password": "alllowercasepassword"}, "postmaster_password"),
        ({"postmaster_password": "Password123"}, "postmaster_password"),
        ({"postmaster_password": "Valid-Pass-1\u200b"}, "postmaster_password"),
        ({"postmaster_password": "x" * 300}, "postmaster_password"),
    ],
)
def test_invalid_identity_input_is_rejected_and_changes_nothing(
    rig: Rig, changes: dict[str, object], field: str
) -> None:
    admin = rig.world.admin
    rig.service.start(admin)
    rig.service.submit_version(admin)
    with pytest.raises(OnboardingError) as caught:
        rig.service.submit_identity(admin, identity(**changes))
    assert caught.value.code is OnboardingErrorCode.INVALID_INPUT
    assert field in caught.value.problems
    assert rig.service.progress(admin).identity is None
    assert rig.service.progress(admin).step is OnboardingStep.IDENTITY


def test_all_problems_are_reported_together() -> None:
    problems = validate_identity(identity(hostname="localhost", mail_domain="example.org", postmaster_password=SHORT))
    assert {"hostname", "mail_domain", "postmaster_password"} <= set(problems)


def test_a_valid_identity_has_no_problem_and_a_subdomain_hostname_is_fine() -> None:
    assert validate_identity(identity()) == {}
    assert validate_identity(identity(hostname=DOMAIN)) == {}
    assert validate_identity(identity(hostname="mx1.eu.hosting.net")) == {}


def test_the_password_must_not_equal_the_address_or_its_local_part() -> None:
    assert "postmaster_password" in validate_identity(identity(postmaster_password=POSTMASTER))
    assert "postmaster_password" in validate_identity(identity(postmaster_password=LOCAL_PART))


def test_unknown_fields_are_refused() -> None:
    with pytest.raises(ValueError, match="extra"):
        IdentityInput(
            hostname=HOSTNAME,
            mail_domain=DOMAIN,
            postmaster_password=POSTMASTER_CREDENTIAL,
            DMS_HOSTNAME="x",  # type: ignore[call-arg]
        )


def test_a_submitted_postmaster_address_is_refused_as_input() -> None:
    with pytest.raises(ValueError, match="extra"):
        identity(postmaster_address="admin@acme-corp.de")


def test_the_input_fields_use_logical_keys_only() -> None:
    assert set(IdentityInput.model_fields) == {
        "hostname",
        "mail_domain",
        "postmaster_password",
    }
    assert identity(mail_domain=DOMAIN).postmaster_address == POSTMASTER


def test_the_password_is_hidden_in_the_representation() -> None:
    assert POSTMASTER_CREDENTIAL not in repr(identity())
    assert POSTMASTER_CREDENTIAL not in str(identity().model_dump())


# --- suggestions are not accepted values ------------------------------------------------------------------------


def test_suggestions_derive_the_domain_and_postmaster_from_the_hostname() -> None:
    suggestion = suggest_identity("mail.acme-corp.de")
    assert suggestion.mail_domain == DOMAIN
    assert suggestion.postmaster_address == POSTMASTER


@pytest.mark.parametrize("hostname", ["", "localhost", "acme-corp", "mail.example.com", "192.168.0.1"])
def test_no_suggestion_for_a_placeholder_or_unusable_hostname(hostname: str) -> None:
    suggestion = suggest_identity(hostname)
    assert (suggestion.mail_domain, suggestion.postmaster_address) == ("", "")
