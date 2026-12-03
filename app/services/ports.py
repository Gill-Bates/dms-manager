#!/usr/bin/env python3
#
# app/services/ports.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Narrow interfaces the services need from the Auth_Module and the Audit_Log.

The Auth_Module and the Audit_Log implement these protocols and the service container binds them; tests
use doubles. The interfaces carry only what a service needs: a permission check by name and the append of
an audit event.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.db.sqlite.repositories import AuditEvent


@dataclass(frozen=True)
class Actor:
    """The authenticated App_Benutzer or API-Key that performs an action."""

    name: str
    source_ip: str | None = None


class PermissionDeniedError(PermissionError):
    """The actor lacks a permission; the action is not executed."""

    def __init__(self, actor: str, permission: str) -> None:
        super().__init__(f"{actor}: permission {permission} missing")
        self.actor = actor
        self.permission = permission


class AuditWriteError(RuntimeError):
    """An audit entry could not be written; the action it belongs to is aborted (Requirement 26.6)."""


class PermissionChecker(Protocol):
    def require(self, actor: Actor, permission: str) -> None:
        """Return when the actor holds the permission, else raise PermissionDeniedError."""
        ...


class AuditSink(Protocol):
    def record(self, event: AuditEvent) -> None:
        """Append the event; raise AuditWriteError when that is not possible."""
        ...


class PasswordHasher(Protocol):
    def hash(self, password: str) -> str:
        """The target hash in the scheme of the adapter contract (SHA512-CRYPT for the file-based provisioner)."""
        ...
