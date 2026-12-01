#!/usr/bin/env python3
#
# app/services/onboarding_verification.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Verification of an activated DMS against what was declared (design 9, step 7).

Pure judgement: a probe supplies observations, nothing here touches the network. A value that was not
observed is UNKNOWN and never passes; only a report whose checks all passed counts as verified.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from app.services.tls_probe import CertificateInfo


# The start variables a probe can read from the running server without the Docker socket.
OBSERVABLE_VARIABLES = frozenset({"OVERRIDE_HOSTNAME"})


@dataclass(frozen=True)
class ProbeTarget:
    """What a probe measures against: the wizard's hostname and postmaster; the password is never shown or logged."""

    hostname: str
    postmaster_address: str
    postmaster_password: str | None = field(default=None, repr=False)
    self_signed: bool = False


class ProbeError(Exception):
    """The running DMS could not be probed at all; the caller treats every runtime value as not observed."""


class CheckName(StrEnum):
    SERVICE_AVAILABLE = "service_available"
    VERSION = "version"
    IMAGE_DIGEST = "image_digest"
    SMTP = "smtp"
    IMAP = "imap"
    POSTMASTER = "postmaster"
    AUTH_ACCEPTED = "auth_accepted"
    AUTH_REJECTED = "auth_rejected"
    TLS_CERTIFICATE = "tls_certificate"
    TLS_HOSTNAME = "tls_hostname"
    START_PARAMETERS = "start_parameters"
    TARGET_STATE = "target_state"


class CheckResult(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class DeploymentObservation:
    """What a probe saw; None means the value could not be observed."""

    running: bool | None = None
    version: str | None = None
    image_digest: str | None = None
    smtp: bool | None = None
    imap: bool | None = None
    postmaster_exists: bool | None = None
    login_accepted: bool | None = None
    wrong_login_rejected: bool | None = None
    smtp_certificate: CertificateInfo | None = None
    imap_certificate: CertificateInfo | None = None
    variables: Mapping[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class VerificationExpectation:
    """The declared target; None for version, digest or approval means it was not declared or is not known."""

    version: str | None
    image_digest: str | None
    hostname: str
    variables: Mapping[str, str]
    target_approved: bool | None


@dataclass(frozen=True)
class Check:
    name: CheckName
    result: CheckResult
    detail: str


@dataclass(frozen=True)
class VerificationReport:
    checks: tuple[Check, ...]
    not_measured: tuple[CheckName, ...] = ()

    @property
    def failed(self) -> tuple[CheckName, ...]:
        return tuple(check.name for check in self.checks if check.result is CheckResult.FAILED)

    @property
    def unknown(self) -> tuple[CheckName, ...]:
        return tuple(check.name for check in self.checks if check.result is CheckResult.UNKNOWN)

    @property
    def verified(self) -> bool:
        return bool(self.checks) and all(check.result is CheckResult.PASSED for check in self.checks)


def certificate_covers(names: tuple[str, ...], hostname: str) -> bool:
    """Case-insensitive match; a wildcard stands for exactly one label."""
    host = hostname.lower().rstrip(".")
    for name in names:
        pattern = name.lower().rstrip(".")
        if pattern == host:
            return True
        if pattern.startswith("*.") and host.count(".") == pattern.count(".") and host.endswith(pattern[1:]):
            return True
    return False


def verify_deployment(
    expected: VerificationExpectation,
    observed: DeploymentObservation | None,
    *,
    now: datetime,
    not_measured: frozenset[CheckName] = frozenset(),
) -> VerificationReport:
    """``not_measured`` names checks the probe cannot measure; they are listed, never counted as passed."""
    seen = observed or DeploymentObservation()
    checks = (
        _flag(CheckName.SERVICE_AVAILABLE, seen.running, "DMS container running", "DMS is not running"),
        _text(CheckName.VERSION, expected.version, seen.version),
        _text(CheckName.IMAGE_DIGEST, expected.image_digest, seen.image_digest),
        _flag(CheckName.SMTP, seen.smtp, "SMTP answers", "SMTP does not answer"),
        _flag(CheckName.IMAP, seen.imap, "IMAP answers", "IMAP does not answer"),
        _flag(CheckName.POSTMASTER, seen.postmaster_exists, "postmaster exists", "postmaster account is missing"),
        _flag(CheckName.AUTH_ACCEPTED, seen.login_accepted, "valid login accepted", "valid login was refused"),
        _flag(CheckName.AUTH_REJECTED, seen.wrong_login_rejected, "wrong login rejected", "wrong login was accepted"),
        _certificates(seen, now),
        _hostnames(seen, expected.hostname),
        _variables(expected.variables, seen.variables),
        _flag(
            CheckName.TARGET_STATE,
            expected.target_approved,
            "approved target state",
            "no approved target state for this activation",
        ),
    )
    kept = tuple(check for check in checks if check.name not in not_measured)
    return VerificationReport(kept, tuple(sorted(not_measured, key=lambda name: name.value)))


def _flag(name: CheckName, value: bool | None, good: str, bad: str) -> Check:
    if value is None:
        return Check(name, CheckResult.UNKNOWN, "not observed")
    return Check(name, CheckResult.PASSED, good) if value else Check(name, CheckResult.FAILED, bad)


def _text(name: CheckName, declared: str | None, observed: str | None) -> Check:
    if declared is None:
        return Check(name, CheckResult.UNKNOWN, "not declared")
    if observed is None:
        return Check(name, CheckResult.UNKNOWN, "not observed")
    if observed == declared:
        return Check(name, CheckResult.PASSED, "matches the declaration")
    return Check(name, CheckResult.FAILED, "differs from the declaration")


def _combine(name: CheckName, parts: list[Check]) -> Check:
    for result in (CheckResult.FAILED, CheckResult.UNKNOWN):
        found = [part for part in parts if part.result is result]
        if found:
            return Check(name, result, "; ".join(part.detail for part in found))
    return Check(name, CheckResult.PASSED, "; ".join(part.detail for part in parts))


def _certificates(seen: DeploymentObservation, now: datetime) -> Check:
    parts: list[Check] = []
    for label, certificate in (("smtp", seen.smtp_certificate), ("imap", seen.imap_certificate)):
        if certificate is None:
            parts.append(Check(CheckName.TLS_CERTIFICATE, CheckResult.UNKNOWN, f"{label} certificate not observed"))
        elif certificate.not_before <= now <= certificate.not_after:
            parts.append(Check(CheckName.TLS_CERTIFICATE, CheckResult.PASSED, f"{label} certificate valid"))
        else:
            parts.append(Check(CheckName.TLS_CERTIFICATE, CheckResult.FAILED, f"{label} certificate not valid now"))
    return _combine(CheckName.TLS_CERTIFICATE, parts)


def _hostnames(seen: DeploymentObservation, hostname: str) -> Check:
    parts: list[Check] = []
    for label, certificate in (("smtp", seen.smtp_certificate), ("imap", seen.imap_certificate)):
        if certificate is None:
            parts.append(Check(CheckName.TLS_HOSTNAME, CheckResult.UNKNOWN, f"{label} certificate not observed"))
        elif certificate_covers(certificate.names, hostname):
            parts.append(Check(CheckName.TLS_HOSTNAME, CheckResult.PASSED, f"{label} certificate covers the hostname"))
        else:
            parts.append(Check(CheckName.TLS_HOSTNAME, CheckResult.FAILED, f"{label} certificate misses the hostname"))
    return _combine(CheckName.TLS_HOSTNAME, parts)


def _variables(expected: Mapping[str, str], observed: Mapping[str, str | None]) -> Check:
    parts: list[Check] = []
    for name, value in sorted(expected.items()):
        actual = observed.get(name)
        if actual is None:
            parts.append(Check(CheckName.START_PARAMETERS, CheckResult.UNKNOWN, f"{name} not observed"))
        elif actual != value:
            detail = f"{name} is '{actual}' in the running server, the wizard set '{value}'"
            parts.append(Check(CheckName.START_PARAMETERS, CheckResult.FAILED, detail))
    if not expected:
        return Check(CheckName.START_PARAMETERS, CheckResult.UNKNOWN, "no start parameters declared")
    if not parts:
        return Check(CheckName.START_PARAMETERS, CheckResult.PASSED, "all match")
    return _combine(CheckName.START_PARAMETERS, parts)
