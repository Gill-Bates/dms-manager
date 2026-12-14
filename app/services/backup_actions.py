#!/usr/bin/env python3
#
# app/services/backup_actions.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Permission and audit around the Management_Backup (Requirements 28.1, 26.1, 46.12).

The Backup_Service itself knows no caller. This wrapper checks the permission, writes the audit entry and
answers "not configured" while no backup key exists; there is no plaintext fallback.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Protocol

from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.security.crypto import CryptoError
from app.services.backup import (
    MAX_UPLOAD_BYTES,
    BackupEntry,
    BackupError,
    BackupResult,
    BackupService,
    RestoreProtocol,
)
from app.services.ports import Actor, AuditSink, PermissionChecker

if TYPE_CHECKING:
    from app.auth.service import Principal

ACTION_CREATE = "backup.create"
ACTION_RESTORE = "backup.restore"
ACTION_DOWNLOAD = "backup.download"
ACTION_UPLOAD = "backup.upload"
RESULT_SUCCESS = "success"
RESULT_FAILED = "failed"
RESULT_PARTIAL = "partial"
CODE_UNAVAILABLE = "backup_unavailable"
CODE_MAINTENANCE = "restore_in_progress"
CODE_TOO_LARGE = "upload_too_large"
RESULT_STARTED = "started"
_READ_CHUNK = 1 << 20


@dataclass(frozen=True)
class BackupDownload:
    """A listed backup to hand to the caller; the file itself is the stream source."""

    path: Path
    name: str
    size: int


class RestoreGuard(PermissionChecker, Protocol):
    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> str:
        """Confirm with the acting user's password; refuses (and audits) otherwise. Returns the proof."""
        ...

    def confirm_reauth(self, principal: Principal, proof: str, *, action: str, target: str | None) -> None:
        """Refuse (and audit) when the proof is stale: password changed, account disabled or session ended."""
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
        """A verified, encrypted Management_Backup; every attempt of an authorized user is audited."""
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            self._record(actor, RESULT_FAILED)
            message = "No backup key is configured; without a key there is no backup."
            raise BackupError(CODE_UNAVAILABLE, message)
        if not self._maintenance.acquire(blocking=False):
            self._record(actor, RESULT_FAILED)
            raise BackupError(CODE_MAINTENANCE, "A restore or backup is running; try again later.")
        try:
            try:
                result = self._backup.create_management_backup()
            except BackupError:
                self._record(actor, RESULT_FAILED)
                raise
            except (CryptoError, OSError) as error:
                self._record(actor, RESULT_FAILED)
                raise BackupError("backup_failed", "The backup failed.") from error
            self._record(actor, RESULT_SUCCESS, result.path.name)
        finally:
            self._maintenance.release()
        return result

    def list_backups(self, actor: Actor) -> list[BackupEntry]:
        """The backups of the backup directory; none while no backup key is configured."""
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            return []
        return self._backup.list_backups()

    def download(self, actor: Actor, name: str) -> BackupDownload:
        """The named backup for a download; every attempt of an authorized user is audited, never its content."""
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            self._record(actor, RESULT_FAILED, name, ACTION_DOWNLOAD)
            raise BackupError(CODE_UNAVAILABLE, "No backup key is configured.")
        try:
            path = self._backup.artifact(name)
            size = path.stat().st_size
        except BackupError:
            self._record(actor, RESULT_FAILED, name, ACTION_DOWNLOAD)
            raise
        except OSError as error:
            self._record(actor, RESULT_FAILED, name, ACTION_DOWNLOAD)
            raise BackupError("backup_not_found", "the backup file does not exist") from error
        self._record(actor, RESULT_SUCCESS, name, ACTION_DOWNLOAD)
        return BackupDownload(path, name, size)

    def restore(
        self, principal: Principal, file: str, *, confirmed: bool, reauth_password: str | None
    ) -> RestoreProtocol:
        """Restores the named Management_Backup after re-authentication and a safety backup; audited first."""
        actor = principal.actor
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            self._record(actor, RESULT_FAILED, file, ACTION_RESTORE)
            raise BackupError(CODE_UNAVAILABLE, "No backup key is configured.")
        backup = self._backup
        return self._restore_flow(
            principal,
            file,
            lambda gate: backup.restore_management_backup(backup.artifact(file), gate=gate),
            confirmed=confirmed,
            reauth_password=reauth_password,
        )

    def restore_upload(
        self,
        principal: Principal,
        upload: BinaryIO,
        *,
        declared_size: int | None,
        confirmed: bool,
        reauth_password: str | None,
    ) -> RestoreProtocol:
        """Restores an uploaded Management_Backup through the same checks as a listed one.

        The size ceiling and the backup format are checked before anything is stored; the upload is not kept.
        """
        actor = principal.actor
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if self._backup is None:
            self._record(actor, RESULT_FAILED, None, ACTION_UPLOAD)
            raise BackupError(CODE_UNAVAILABLE, "No backup key is configured.")
        if not confirmed:
            raise BackupError("confirmation_required", "The restore must be confirmed.")
        backup = self._backup
        name = backup.upload_name()
        data = self._read_upload(actor, upload, declared_size, name)
        return self._restore_flow(
            principal,
            name,
            lambda gate: backup.restore_uploaded(data, name, gate=gate),
            confirmed=confirmed,
            reauth_password=reauth_password,
        )

    def _read_upload(self, actor: Actor, upload: BinaryIO, declared_size: int | None, name: str) -> bytes:
        too_large = BackupError(
            CODE_TOO_LARGE, f"The backup file is larger than the limit of {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB."
        )
        if declared_size is not None and declared_size > MAX_UPLOAD_BYTES:
            self._record(actor, RESULT_FAILED, name, ACTION_UPLOAD)
            raise too_large
        chunks: list[bytes] = []
        received = 0
        while chunk := upload.read(_READ_CHUNK):
            received += len(chunk)
            if received > MAX_UPLOAD_BYTES:
                self._record(actor, RESULT_FAILED, name, ACTION_UPLOAD)
                raise too_large
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            self._record(actor, RESULT_FAILED, name, ACTION_UPLOAD)
            raise BackupError("format_invalid", "The uploaded file is empty.")
        return data

    def _restore_flow(
        self,
        principal: Principal,
        target: str,
        run: Callable[[Callable[[], None]], RestoreProtocol],
        *,
        confirmed: bool,
        reauth_password: str | None,
    ) -> RestoreProtocol:
        actor = principal.actor
        if not confirmed:
            raise BackupError("confirmation_required", "The restore must be confirmed.")
        proof = self._permissions.reauthenticate(principal, reauth_password, action=ACTION_RESTORE, target=target)
        if not self._maintenance.acquire(blocking=False):
            self._record(actor, RESULT_FAILED, target, ACTION_RESTORE)
            raise BackupError(CODE_MAINTENANCE, "A backup or restore is already running.")
        try:
            self._permissions.confirm_reauth(principal, proof, action=ACTION_RESTORE, target=target)

            def gate() -> None:
                # Runs under the lock held through the swap, so no credential change can land after it.
                self._permissions.confirm_reauth(principal, proof, action=ACTION_RESTORE, target=target)
                # Fail closed: when the start cannot be audited, nothing is replaced.
                self._record(actor, RESULT_STARTED, target, ACTION_RESTORE)

            try:
                protocol = run(gate)
            except BackupError:
                self._record(actor, RESULT_FAILED, target, ACTION_RESTORE)
                raise
            except (CryptoError, OSError) as error:
                self._record(actor, RESULT_FAILED, target, ACTION_RESTORE)
                raise BackupError("restore_failed", "The restore failed.") from error
            self._record(
                actor, RESULT_SUCCESS if protocol.result == "restored" else RESULT_PARTIAL, target, ACTION_RESTORE
            )
        finally:
            self._maintenance.release()
        return protocol

    def _record(self, actor: Actor, result: str, target: str | None = None, action: str = ACTION_CREATE) -> None:
        self._audit.record(
            AuditEvent(actor=actor.name, action=action, result=result, target=target, source_ip=actor.source_ip)
        )
