#!/usr/bin/env python3
#
# app/services/backup_actions.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Permission and audit around the Management_Backup (Requirements 28.1, 26.1, 46.12).

The Backup_Service itself knows no caller. This wrapper checks the permission, writes the audit entry and
answers "nicht konfiguriert" while no backup key exists; there is no plaintext fallback.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol

from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.security.crypto import CryptoError
from app.services.backup import BackupError, BackupResult, BackupService, RestoreProtocol
from app.services.ports import Actor, AuditSink, PermissionChecker

if TYPE_CHECKING:
    from app.auth.service import Principal

ACTION_CREATE = "backup.create"
ACTION_RESTORE = "backup.restore"
RESULT_SUCCESS = "success"
RESULT_FAILED = "failed"
RESULT_PARTIAL = "partial"
CODE_UNAVAILABLE = "backup_unavailable"
CODE_MAINTENANCE = "restore_in_progress"
RESULT_STARTED = "gestartet"


class RestoreGuard(PermissionChecker, Protocol):
    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> None:
        """Confirm with the acting user's password; refuses (and audits) otherwise."""
        ...


class BackupActions:
    def __init__(self, backup: BackupService | None, permissions: RestoreGuard, audit: AuditSink) -> None:
        self._backup = backup
        self._permissions = permissions
        self._audit = audit
        self._maintenance = threading.Lock()

    @property
    def configured(self) -> bool:
        return self._backup is not None

    def create(self, actor: Actor) -> BackupResult:
        """A verified, encrypted Management_Backup; every attempt is audited."""
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            self._record(actor, RESULT_FAILED)
            message = "Es ist kein Sicherungsschlüssel konfiguriert; ohne Schlüssel gibt es keine Sicherung."
            raise BackupError(CODE_UNAVAILABLE, message)
        if not self._maintenance.acquire(blocking=False):
            raise BackupError(CODE_MAINTENANCE, "Eine Wiederherstellung oder Sicherung läuft; bitte später erneut.")
        try:
            try:
                result = self._backup.create_management_backup()
            except BackupError:
                self._record(actor, RESULT_FAILED)
                raise
            except (CryptoError, OSError) as error:
                self._record(actor, RESULT_FAILED)
                raise BackupError("backup_failed", "Die Sicherung ist fehlgeschlagen.") from error
            self._record(actor, RESULT_SUCCESS, result.path.name)
        finally:
            self._maintenance.release()
        return result

    def restore(
        self, principal: Principal, file: str, *, confirmed: bool, reauth_password: str | None
    ) -> RestoreProtocol:
        """Restores the named Management_Backup after re-authentication and a safety backup; audited first."""
        actor = principal.actor
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            self._record(actor, RESULT_FAILED, file, ACTION_RESTORE)
            raise BackupError(CODE_UNAVAILABLE, "Es ist kein Sicherungsschlüssel konfiguriert.")
        if not confirmed:
            raise BackupError("confirmation_required", "Die Wiederherstellung muss bestätigt werden.")
        self._permissions.reauthenticate(principal, reauth_password, action=ACTION_RESTORE, target=file)
        if not self._maintenance.acquire(blocking=False):
            raise BackupError(CODE_MAINTENANCE, "Eine Sicherung oder Wiederherstellung läuft bereits.")
        try:
            # Fail closed: when the start cannot be audited, nothing is replaced.
            self._record(actor, RESULT_STARTED, file, ACTION_RESTORE)
            try:
                protocol = self._backup.restore_management_backup(self._backup.artifact(file))
            except BackupError:
                self._record(actor, RESULT_FAILED, file, ACTION_RESTORE)
                raise
            except (CryptoError, OSError) as error:
                self._record(actor, RESULT_FAILED, file, ACTION_RESTORE)
                raise BackupError("restore_failed", "Die Wiederherstellung ist fehlgeschlagen.") from error
            self._record(
                actor, RESULT_SUCCESS if protocol.result == "restored" else RESULT_PARTIAL, file, ACTION_RESTORE
            )
        finally:
            self._maintenance.release()
        return protocol

    def _record(self, actor: Actor, result: str, target: str | None = None, action: str = ACTION_CREATE) -> None:
        self._audit.record(
            AuditEvent(actor=actor.name, action=action, result=result, target=target, source_ip=actor.source_ip)
        )
