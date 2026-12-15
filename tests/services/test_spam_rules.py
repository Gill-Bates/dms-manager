#!/usr/bin/env python3
#
# tests/services/test_spam_rules.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""SpamRules: the audit result of each outcome, and an audit target that never carries list or message content."""

from __future__ import annotations

import pytest

from app.adapters.base import Availability
from app.adapters.capability_matrix import load_matrix
from app.adapters.contract import Role
from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import PERMISSION_OPERATIONAL_ACTION, PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.schemas.capabilities import Capability
from app.services.dms_views import DmsViewService, NotSupportedError
from app.services.ports import Actor, PermissionDeniedError
from app.services.spam_rules import (
    SET_ACTION,
    TRAIN_ACTION,
    SpamRules,
    normalize_entry,
    normalize_rules,
    rule_rows,
)
from tests.services.doubles import ADMIN, ALL_PERMISSIONS, ScriptedPermissions

SENDER = "secret.sender@example.org"
MESSAGE = "From: secret.sender@example.org\n\nsecret body\n"
RULES = {
    "allow": {"score": -10, "entries": [{"kind": "sender", "value": SENDER}]},
    "block": {"score": 10, "entries": [{"kind": "ip", "value": "192.0.2.7"}, {"kind": "domain", "value": "x.test"}]},
}


class Recorder:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


def _service(actor_role: Role = Role.ADMINISTRATOR) -> tuple[SpamRules, Recorder]:
    audit = Recorder()
    held = ALL_PERMISSIONS | {PERMISSION_SETTINGS, PERMISSION_OPERATIONAL_ACTION}
    permissions = ScriptedPermissions({ADMIN.name: held})
    views = DmsViewService(SimulatedDmsAdapter(), load_matrix(), permissions, lambda _actor: actor_role)
    return SpamRules(views, audit), audit


def _single(audit: Recorder) -> AuditEvent:
    assert len(audit.events) == 1, audit.events
    return audit.events[0]


def test_an_unverified_capability_refuses_the_change_and_audits_only_the_entry_count() -> None:
    service, audit = _service()
    with pytest.raises(NotSupportedError):
        service.replace(ADMIN, RULES)
    event = _single(audit)
    assert (event.action, event.result, event.target) == (SET_ACTION, "unsupported", "3 entries")


def test_an_unverified_capability_refuses_training_and_audits_only_the_verdict() -> None:
    service, audit = _service()
    with pytest.raises(NotSupportedError):
        service.train(ADMIN, MESSAGE, "spam")
    event = _single(audit)
    assert (event.action, event.result, event.target) == (TRAIN_ACTION, "unsupported", "spam")


def test_a_missing_permission_is_audited_as_denied_and_re_raised() -> None:
    service, audit = _service()
    stranger = Actor("stranger", "10.0.0.9")
    with pytest.raises(PermissionDeniedError):
        service.replace(stranger, RULES)
    event = _single(audit)
    assert (event.action, event.result) == (SET_ACTION, "denied")


def test_no_audit_field_carries_an_address_or_message_content() -> None:
    service, audit = _service()
    for call in (lambda: service.replace(ADMIN, RULES), lambda: service.train(ADMIN, MESSAGE, "ham")):
        with pytest.raises(NotSupportedError):
            call()
    for event in audit.events:
        text = f"{event.actor} {event.action} {event.result} {event.target}"
        assert not any(secret in text for secret in (SENDER, "192.0.2.7", "x.test", "secret body")), text


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        ("sender", " Friend@Example.ORG ", "friend@example.org"),
        ("domain", "Example.org", "example.org"),
        ("ip", "2001:DB8::/32", "2001:db8::/32"),
        ("ip", "192.0.2.7", "192.0.2.7/32"),
    ],
)
def test_an_entry_is_stored_in_its_canonical_lowercase_form(kind: str, value: str, expected: str) -> None:
    assert normalize_entry(kind, value) == expected


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("sender", "no-at-sign"),
        ("domain", "bad domain"),
        ("ip", "192.0.2.5/24"),
        ("ip", "x"),
        ("sender", "ä@x.org"),
        ("sender", "a@x.org\nb"),
        ("regexp", "x"),
    ],
)
def test_an_invalid_entry_is_refused_with_a_reason(kind: str, value: str) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        normalize_entry(kind, value)


def test_a_duplicate_after_normalization_and_too_many_entries_are_refused() -> None:
    twice = {
        "allow": {
            "score": -1,
            "entries": [{"kind": "domain", "value": "A.test"}, {"kind": "domain", "value": "a.test"}],
        },
        "block": {"score": 1, "entries": []},
    }
    with pytest.raises(ValueError, match="twice"):
        normalize_rules(twice)
    many = {
        "allow": {"score": -1, "entries": [{"kind": "domain", "value": f"a{n}.test"} for n in range(600)]},
        "block": {"score": 1, "entries": [{"kind": "domain", "value": f"b{n}.test"} for n in range(401)]},
    }
    with pytest.raises(ValueError, match="1001"):
        normalize_rules(many)


def test_a_verified_change_is_audited_as_success_and_read_back_with_loaded_symbols() -> None:
    audit = Recorder()
    adapter = SimulatedDmsAdapter()
    for capability in (Capability.SPAM_RULES, Capability.SPAM_TRAINING):
        adapter.set_capability(capability, Availability.AVAILABLE)
    permissions = ScriptedPermissions(
        {ADMIN.name: ALL_PERMISSIONS | {PERMISSION_SETTINGS, PERMISSION_OPERATIONAL_ACTION}}
    )
    service = SpamRules(DmsViewService(adapter, load_matrix(), permissions, lambda _actor: Role.ADMINISTRATOR), audit)
    assert service.replace(ADMIN, normalize_rules(RULES)).data.applied is True
    assert [(event.action, event.result) for event in audit.events] == [(SET_ACTION, "success")]
    rows = rule_rows(service.rules(ADMIN).data)
    assert {(row["list"], row["kind"], row["loaded"]) for row in rows} == {
        ("allow", "sender", True),
        ("block", "ip", True),
        ("block", "domain", True),
    }
