#!/usr/bin/env python3
#
# app/services/dkim_reuse.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Application use case: keep the productive DKIM key of a domain and selector instead of generating a new one."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.services.dkim_keygen import DkimKeyError, normalize_domain, normalize_selector, productive_key_exists
from app.services.dkim_overview import REUSE_ACTION
from app.services.ports import Actor, AuditSink, PermissionChecker, PermissionDeniedError

_INVALID_TARGET = "(invalid input)"


class DkimReuseResult(StrEnum):
    DENIED = "denied"
    NO_KEY = "no_key"
    REUSED = "reused"


@dataclass(frozen=True)
class DkimReuse:
    permissions: PermissionChecker
    audit_log: AuditSink
    config_dir: Path | None

    def reuse(self, actor: Actor, domain: str, selector: str) -> DkimReuseResult:
        """Record the decision to keep the productive key; writes nothing and never reads the key.

        Existence is checked with `stat` only. Every outcome is audited under the normalized record name.
        """
        try:
            target = f"{normalize_selector(selector)}._domainkey.{normalize_domain(domain)}"
        except DkimKeyError:
            target = _INVALID_TARGET

        def audit(result: str) -> None:
            self.audit_log.record(AuditEvent(actor.name, REUSE_ACTION, result, target, actor.source_ip))

        if not self._may_manage(actor):
            audit("denied")
            return DkimReuseResult.DENIED
        if not productive_key_exists(self.config_dir, domain, selector):
            audit("rejected")
            return DkimReuseResult.NO_KEY
        audit("success")
        return DkimReuseResult.REUSED

    def offered(self, actor: Actor, domain: str, selector: str) -> bool:
        """Whether the reuse choice is shown: the actor may manage settings and the productive key exists."""
        return self._may_manage(actor) and productive_key_exists(self.config_dir, domain, selector)

    def _may_manage(self, actor: Actor) -> bool:
        try:
            self.permissions.require(actor, PERMISSION_SETTINGS)
        except PermissionDeniedError:
            return False
        return True
