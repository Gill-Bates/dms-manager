#!/usr/bin/env python3
#
# app/services/spam_rules.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Application use cases: anti-spam allow and block lists and manual training, audited without their content."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.sqlite.repositories import AuditEvent
from app.services.dms_views import DmsUnavailableError, DmsViewService, NotSupportedError, View
from app.services.ports import Actor, AuditSink, PermissionDeniedError

SET_ACTION = "spam.rules.set"
TRAIN_ACTION = "spam.train"
_MAX_REASON = 300


@dataclass(frozen=True)
class SpamRules:
    views: DmsViewService
    audit_log: AuditSink

    def rules(self, actor: Actor) -> View:
        return self.views.spam_rules(actor)

    def replace(self, actor: Actor, rules: dict[str, Any]) -> View:
        """Replace both lists; the audit target names only the entry counts, never an address or an IP."""
        count = sum(len(rules.get(name, {}).get("entries", [])) for name in ("allow", "block"))
        return self._run(actor, SET_ACTION, f"{count} entries", lambda: self.views.set_spam_rules(actor, rules))

    def train(self, actor: Actor, message: str, verdict: str) -> View:
        """Teach one message; neither the message nor a header of it reaches the audit log."""
        return self._run(actor, TRAIN_ACTION, verdict, lambda: self.views.train(actor, message, verdict))

    def _run(self, actor: Actor, action: str, target: str, call: Any) -> View:
        try:
            view = call()
        except PermissionDeniedError:
            self._audit(actor, action, "denied", target)
            raise
        except NotSupportedError:
            self._audit(actor, action, "unsupported", target)
            raise
        except DmsUnavailableError, ValueError:
            self._audit(actor, action, "failed", target)
            raise
        self._audit(actor, action, "success", target)
        return view

    def _audit(self, actor: Actor, action: str, result: str, target: str) -> None:
        self.audit_log.record(AuditEvent(actor.name, action, result, target, actor.source_ip))
