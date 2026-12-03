#!/usr/bin/env python3
#
# tests/services/test_onboarding_verification.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Post-activation verification: every check positive, negative and unknown; unknown is never success."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.services.onboarding_verification import (
    CheckName,
    CheckResult,
    DeploymentObservation,
    VerificationExpectation,
    certificate_covers,
    verify_deployment,
)
from app.services.tls_probe import CertificateInfo

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
HOSTNAME = "mail.example.org"
DIGEST = "sha256:" + "a" * 64
VARIABLES = {"SSL_TYPE": "manual", "OVERRIDE_HOSTNAME": HOSTNAME}


def expectation(**changes: object) -> VerificationExpectation:
    values: dict[str, object] = {
        "version": "17.0.0",
        "image_digest": DIGEST,
        "hostname": HOSTNAME,
        "variables": dict(VARIABLES),
        "target_approved": True,
    }
    values.update(changes)
    return VerificationExpectation(**values)  # type: ignore[arg-type]


def certificate(**changes: object) -> CertificateInfo:
    values: dict[str, object] = {
        "names": (HOSTNAME,),
        "not_before": NOW - timedelta(days=1),
        "not_after": NOW + timedelta(days=60),
    }
    values.update(changes)
    return CertificateInfo(**values)  # type: ignore[arg-type]


def healthy() -> DeploymentObservation:
    return DeploymentObservation(
        running=True,
        version="17.0.0",
        image_digest=DIGEST,
        smtp=True,
        imap=True,
        postmaster_exists=True,
        login_accepted=True,
        wrong_login_rejected=True,
        smtp_certificate=certificate(),
        imap_certificate=certificate(),
        variables=dict(VARIABLES),
    )


def results(observation: DeploymentObservation | None, **changes: object) -> dict[CheckName, CheckResult]:
    report = verify_deployment(expectation(**changes), observation, now=NOW)
    return {check.name: check.result for check in report.checks}


def test_a_fully_observed_matching_deployment_is_verified() -> None:
    report = verify_deployment(expectation(), healthy(), now=NOW)
    assert report.verified is True
    assert {check.result for check in report.checks} == {CheckResult.PASSED}
    assert {check.name for check in report.checks} == set(CheckName)


def test_without_any_observation_every_runtime_check_is_unknown_and_nothing_is_verified() -> None:
    report = verify_deployment(expectation(), None, now=NOW)
    assert report.verified is False
    assert report.failed == ()
    assert CheckName.SERVICE_AVAILABLE in report.unknown
    assert CheckName.SMTP in report.unknown


# --- one parametrized negative and unknown case per check ---------------------------------------------------------

NEGATIVE: list[tuple[CheckName, dict[str, object]]] = [
    (CheckName.SERVICE_AVAILABLE, {"running": False}),
    (CheckName.VERSION, {"version": "16.3.0"}),
    (CheckName.IMAGE_DIGEST, {"image_digest": "sha256:" + "b" * 64}),
    (CheckName.SMTP, {"smtp": False}),
    (CheckName.IMAP, {"imap": False}),
    (CheckName.POSTMASTER, {"postmaster_exists": False}),
    (CheckName.AUTH_ACCEPTED, {"login_accepted": False}),
    (CheckName.AUTH_REJECTED, {"wrong_login_rejected": False}),
    (CheckName.TLS_CERTIFICATE, {"smtp_certificate": certificate(not_after=NOW - timedelta(days=1))}),
    (CheckName.TLS_HOSTNAME, {"imap_certificate": certificate(names=("other.example.org",))}),
    (CheckName.START_PARAMETERS, {"variables": {"SSL_TYPE": "letsencrypt", "OVERRIDE_HOSTNAME": HOSTNAME}}),
]


@pytest.mark.parametrize(("name", "changes"), NEGATIVE, ids=[item[0].value for item in NEGATIVE])
def test_a_wrong_observation_fails_exactly_that_check(name: CheckName, changes: dict[str, object]) -> None:
    observation = replace(healthy(), **changes)
    report = verify_deployment(expectation(), observation, now=NOW)
    assert name in report.failed
    assert report.verified is False


UNKNOWN: list[tuple[CheckName, dict[str, object]]] = [
    (CheckName.SERVICE_AVAILABLE, {"running": None}),
    (CheckName.VERSION, {"version": None}),
    (CheckName.IMAGE_DIGEST, {"image_digest": None}),
    (CheckName.SMTP, {"smtp": None}),
    (CheckName.IMAP, {"imap": None}),
    (CheckName.POSTMASTER, {"postmaster_exists": None}),
    (CheckName.AUTH_ACCEPTED, {"login_accepted": None}),
    (CheckName.AUTH_REJECTED, {"wrong_login_rejected": None}),
    (CheckName.TLS_CERTIFICATE, {"smtp_certificate": None}),
    (CheckName.TLS_HOSTNAME, {"imap_certificate": None}),
    (CheckName.START_PARAMETERS, {"variables": {"SSL_TYPE": None, "OVERRIDE_HOSTNAME": HOSTNAME}}),
]


@pytest.mark.parametrize(("name", "changes"), UNKNOWN, ids=[item[0].value for item in UNKNOWN])
def test_an_unobservable_value_is_unknown_never_success(name: CheckName, changes: dict[str, object]) -> None:
    report = verify_deployment(expectation(), replace(healthy(), **changes), now=NOW)
    assert name in report.unknown
    assert name not in report.failed
    assert report.verified is False


def test_an_undeclared_digest_cannot_be_confirmed() -> None:
    assert results(healthy(), image_digest=None)[CheckName.IMAGE_DIGEST] is CheckResult.UNKNOWN


def test_an_undeclared_version_cannot_be_confirmed() -> None:
    assert results(healthy(), version=None)[CheckName.VERSION] is CheckResult.UNKNOWN


def test_an_unapproved_target_state_fails_the_adoption_check() -> None:
    assert results(healthy(), target_approved=False)[CheckName.TARGET_STATE] is CheckResult.FAILED


def test_an_unknown_target_state_is_unknown() -> None:
    assert results(healthy(), target_approved=None)[CheckName.TARGET_STATE] is CheckResult.UNKNOWN


def test_a_start_parameter_missing_from_the_observation_is_unknown_not_equal() -> None:
    observation = replace(healthy(), variables={"SSL_TYPE": "manual"})
    assert results(observation)[CheckName.START_PARAMETERS] is CheckResult.UNKNOWN


def test_a_mismatch_beats_an_unknown_in_the_same_check() -> None:
    observation = replace(healthy(), variables={"SSL_TYPE": "other", "OVERRIDE_HOSTNAME": None})
    assert results(observation)[CheckName.START_PARAMETERS] is CheckResult.FAILED


def test_a_certificate_that_is_not_yet_valid_fails() -> None:
    observation = replace(healthy(), smtp_certificate=certificate(not_before=NOW + timedelta(days=1)))
    assert results(observation)[CheckName.TLS_CERTIFICATE] is CheckResult.FAILED


def test_the_digest_comparison_is_exact() -> None:
    observation = replace(healthy(), image_digest=DIGEST.upper())
    assert results(observation)[CheckName.IMAGE_DIGEST] is CheckResult.FAILED


def test_failed_details_name_the_check_without_secret_values() -> None:
    report = verify_deployment(expectation(), replace(healthy(), login_accepted=False), now=NOW)
    failed = next(check for check in report.checks if check.name is CheckName.AUTH_ACCEPTED)
    assert failed.result is CheckResult.FAILED
    assert failed.detail == "valid login was refused"
    assert "password" not in " ".join(check.detail for check in report.checks).lower()


@pytest.mark.parametrize(
    ("names", "host", "expected"),
    [
        ((HOSTNAME,), HOSTNAME, True),
        (("MAIL.example.org",), HOSTNAME, True),
        (("*.example.org",), HOSTNAME, True),
        (("*.example.org",), "a.b.example.org", False),
        (("*.example.org",), "example.org", False),
        (("other.example.org",), HOSTNAME, False),
        ((), HOSTNAME, False),
    ],
)
def test_certificate_names_cover_the_hostname(names: tuple[str, ...], host: str, *, expected: bool) -> None:
    assert certificate_covers(names, host) is expected
