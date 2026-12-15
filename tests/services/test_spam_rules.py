#!/usr/bin/env python3
#
# tests/services/test_spam_rules.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""SpamRules: the audit result of each outcome, and an audit target that never carries list or message content."""

from __future__ import annotations

import pytest

from app.adapters.capability_matrix import load_matrix
from app.adapters.contract import Role
from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import PERMISSION_OPERATIONAL_ACTION, PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.services.dms_views import DmsViewService, NotSupportedError
from app.services.ports import Actor, PermissionDeniedError
from app.services.spam_rules import SET_ACTION, TRAIN_ACTION, SpamRules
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
