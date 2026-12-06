#!/usr/bin/env python3
#
# tests/apply/test_verify.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Value comparison of the verification (Requirement 43.11)."""

from __future__ import annotations

import time

import pytest

from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17.start_operations import START_VARIABLE_BY_KEY
from app.apply.model import PlanStep
from app.apply.verify import LoginVerification, values_equal, verify_step
from app.services.actual_state import ActualStateReader
from app.services.pending_passwords import PendingPasswords
from app.settings.registry import default_registry


@pytest.mark.parametrize(("expected", "actual"), [(True, 1), (1, True), (False, 0), (0, False), ([True], [1])])
def test_bool_and_int_are_different_values(expected: object, actual: object) -> None:
    assert not values_equal(expected, actual)


@pytest.mark.parametrize(
    ("expected", "actual"), [(True, True), (1, 1), (["b", "a"], ["a", "b"]), ("x", "x"), ([1, 2], [2, 1])]
)
def test_equal_values_and_unordered_lists_match(expected: object, actual: object) -> None:
    assert values_equal(expected, actual)


def test_lists_of_different_length_differ() -> None:
    assert not values_equal(["a"], ["a", "a"])


def _step() -> PlanStep:
    return PlanStep(
        index=0,
        operation="create-mailbox",
        logical_keys=[],
        apply_class="operational_action",
        parameters={},
        secret_parameters=["password_hash"],
        credential_address="a@example.test",
        expected={},
    )


@pytest.mark.parametrize(
    ("answer", "verdict"),
    [(True, "verified"), (False, "mismatch"), (None, "not_observable")],
)
def test_a_staged_password_is_verified_by_the_login_answer(answer: bool | None, verdict: str) -> None:
    pending = PendingPasswords()
    pending.remember("a@example.test", "HASH", "pw")
    seen: list[tuple[str, str]] = []
    login = LoginVerification(pending.password_for, lambda a, p: (seen.append((a, p)), answer)[1], pending.forget)
    result, _ = verify_step(_step(), None, credential_check=None, secret_for=lambda _a: "HASH", login=login)
    assert result.value == verdict
    assert seen == [("a@example.test", "pw")]
    assert (pending.password_for("a@example.test", "HASH") is None) == (answer is not None)


def test_a_password_staged_for_another_hash_is_never_used_for_the_login() -> None:
    pending = PendingPasswords()
    pending.remember("a@example.test", "OLD", "old-pw")
    login = LoginVerification(pending.password_for, lambda _a, _p: True, pending.forget)
    result, _ = verify_step(_step(), None, credential_check=None, secret_for=lambda _a: "NEW", login=login)
    assert result.value == "not_observable"


def test_a_pending_password_expires() -> None:
    now = [0.0]
    pending = PendingPasswords(ttl_seconds=10, clock=lambda: now[0])
    pending.remember("a@example.test", "H", "pw")
    now[0] = 11.0
    assert pending.password_for("a@example.test", "H") is None


def test_an_unread_pending_password_is_removed_without_any_access() -> None:
    pending = PendingPasswords(ttl_seconds=0.05)
    pending.remember("a@example.test", "H", "pw")
    deadline = time.monotonic() + 5
    while "entries=0" not in repr(pending) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert repr(pending) == "PendingPasswords(entries=0)"


def _start_step(expected: object) -> PlanStep:
    return PlanStep(
        index=0,
        operation="write-start-settings",
        logical_keys=["spam.greylisting.enabled"],
        apply_class="mail_server_recreate",
        parameters={},
        secret_parameters=[],
        credential_address=None,
        expected={"spam.greylisting.enabled": expected},
    )


PRESENT_TRUE = {"present": True, "value": True}
PRESENT_FALSE = {"present": True, "value": False}
ABSENT = {"present": False}


@pytest.mark.parametrize(
    ("stored", "expected", "verdict"),
    [
        (True, PRESENT_TRUE, "verified"),
        (True, PRESENT_FALSE, "mismatch"),
        (False, PRESENT_FALSE, "verified"),
        (None, ABSENT, "verified"),
        (None, PRESENT_TRUE, "mismatch"),
        (True, ABSENT, "mismatch"),
        (True, True, "mismatch"),
        (True, {"present": True}, "mismatch"),
    ],
)
def test_a_start_value_is_verified_through_the_written_channel_and_a_reset_expects_a_missing_file(
    stored: bool | None, expected: object, verdict: str
) -> None:
    adapter = SimulatedDmsAdapter()
    variable = START_VARIABLE_BY_KEY["spam.greylisting.enabled"]
    if stored is not None:
        adapter.state.start_values[variable.name] = variable.render(stored)
    reader = ActualStateReader(adapter, default_registry())

    result, _ = verify_step(_start_step(expected), reader, credential_check=None, secret_for=lambda _a: None)

    assert result.value == verdict
