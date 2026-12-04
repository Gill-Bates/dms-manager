#!/usr/bin/env python3
#
# app/apply/verify.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Verification of one plan step against the Actual_State (Requirement 43.11).

A step counts as verified only when every value it should have produced is observed and equal. A value
that cannot be observed does not count as verified: the Apply then ends as partially applied instead of
claiming success it cannot show. A password hash is not readable through the Settings_Registry; the
step is verified only when a credential check was supplied.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.apply.model import PlanStep, Verification
from app.services.actual_state import SOURCE_WRITTEN, ActualStateReader, Observed

type CredentialCheck = Callable[[str, str], bool | None]
type SecretLookup = Callable[[str], str | None]


@dataclass(frozen=True)
class LoginVerification:
    """Proof of a credential by logging in with the staged password, which is held in memory only."""

    password_for: Callable[[str, str], str | None]
    login: Callable[[str, str], bool | None]
    done: Callable[[str, str], None]


def values_equal(expected: Any, actual: Any) -> bool:
    """Equality that ignores the order of list values such as alias targets and never equates bool with int."""
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return False
        pairs = zip(sorted(expected, key=repr), sorted(actual, key=repr), strict=True)
        return all(values_equal(left, right) for left, right in pairs)
    if isinstance(expected, bool) != isinstance(actual, bool):
        return False
    return bool(expected == actual)


def matches_expected(expected: Any, observed: Observed) -> bool:
    """Whether an observed value equals a plan step's ``expected`` entry; the one place that knows both shapes.

    A start setting is read from its value file (``SOURCE_WRITTEN``): its ``expected`` is the Written_State
    ``{"present": True, "value": v}`` or ``{"present": False}`` after a reset, and ``Observed`` keeps the scalar
    ``value`` with ``present`` as a separate field. Every other setting compares the scalar value.
    """
    if observed.source != SOURCE_WRITTEN:
        return values_equal(expected, observed.value)
    if not isinstance(expected, dict) or not isinstance(expected.get("present"), bool):
        return False
    if not expected["present"]:
        return not observed.present
    return observed.present and "value" in expected and values_equal(expected["value"], observed.value)


def verify_step(
    step: PlanStep,
    reader: ActualStateReader,
    *,
    credential_check: CredentialCheck | None,
    secret_for: SecretLookup,
    login: LoginVerification | None = None,
) -> tuple[Verification, str]:
    """The verification of one step and a short description of the result."""
    verdicts: list[Verification] = []
    notes: list[str] = []
    if step.expected:
        observed = reader.read(step.expected)
        for key, expected in step.expected.items():
            value = observed.values[key]
            if not value.known:
                verdicts.append(Verification.NOT_OBSERVABLE)
                notes.append(f"{key}: not observable")
            elif matches_expected(expected, value):
                verdicts.append(Verification.VERIFIED)
            else:
                verdicts.append(Verification.MISMATCH)
                notes.append(f"{key}: actual value differs from the target")
    if step.credential_address is not None:
        verdict = _credential_verdict(step, credential_check, secret_for, login)
        verdicts.append(verdict)
        if verdict is not Verification.VERIFIED:
            notes.append(f"{step.credential_address}: password hash {verdict.value}")
    if not verdicts:
        return Verification.NOT_OBSERVABLE, "nothing to verify"
    if Verification.MISMATCH in verdicts:
        return Verification.MISMATCH, "; ".join(notes)
    if Verification.NOT_OBSERVABLE in verdicts:
        return Verification.NOT_OBSERVABLE, "; ".join(notes)
    return Verification.VERIFIED, "verified against the Actual_State"


def _credential_verdict(
    step: PlanStep, credential_check: CredentialCheck | None, secret_for: SecretLookup, login: LoginVerification | None
) -> Verification:
    address = step.credential_address or ""
    target = secret_for(address)
    password = None if login is None or target is None else login.password_for(address, target)
    if login is not None and target is not None and password is not None:
        answer = login.login(address, password)
        if answer is None:
            return Verification.NOT_OBSERVABLE
        login.done(address, target)
        return Verification.VERIFIED if answer else Verification.MISMATCH
    if credential_check is None or target is None:
        return Verification.NOT_OBSERVABLE
    answer = credential_check(address, target)
    if answer is None:
        return Verification.NOT_OBSERVABLE
    return Verification.VERIFIED if answer else Verification.MISMATCH
