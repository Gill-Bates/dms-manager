#!/usr/bin/env python3
#
# tests/services/test_backup_actions.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The restore of the Management_Backup fails closed when its start cannot be audited (Requirements 23.10, 26.1)."""

from __future__ import annotations

import io
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from app.auth.roles import Role
from app.auth.service import AuthError, AuthErrorCode, Principal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent
from app.db.sqlite.schema import initialize_schema
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupError, BackupService, RestoreProtocol
from app.services.backup_actions import BackupActions
from app.services.ports import Actor, AuditWriteError, PermissionDeniedError
from tests.conftest import KEY_TEXT

PROOF = "proof"


class _Allowing:
    def require(self, actor: Actor, permission: str) -> None:
        del actor, permission

    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> str:
        del principal, password, action, target
        return PROOF

    def confirm_reauth(self, principal: Principal, proof: str, *, action: str, target: str | None) -> None:
        del principal, proof, action, target


class _OvertakenReauth(_Allowing):
    def confirm_reauth(self, principal: Principal, proof: str, *, action: str, target: str | None) -> None:
        del principal, action, target
        assert proof == PROOF
        raise AuthError(AuthErrorCode.REAUTH_FAILED, "re-authentication is no longer valid")


class _UnusedBackup:
    def artifact(self, name: str) -> object:
        raise AssertionError(name)

    def restore_management_backup(self, artifact: object) -> object:
        raise AssertionError(artifact)


def test_a_restore_overtaken_by_a_credential_change_replaces_nothing_and_is_not_started() -> None:
    audit = _FailingStartAudit()
    actions = BackupActions(cast("BackupService", _UnusedBackup()), _OvertakenReauth(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    with pytest.raises(AuthError):
        actions.restore(principal, "held.dmsbak", confirmed=True, reauth_password=PROOF)
    assert not audit.events


class _RecordingAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


class _CredentialChangedAfterFirstCheck(_Allowing):
    """The first proof check passes, then a credential write commits before the swap; later checks see it."""

    def __init__(self, database: Database, audit: _RecordingAudit) -> None:
        self._database = database
        self._audit = audit
        self.checks = 0

    def confirm_reauth(self, principal: Principal, proof: str, *, action: str, target: str | None) -> None:
        self.checks += 1
        changed = "SELECT 1 FROM settings_values WHERE key = 'credential.changed'"
        if self._database.query_one(changed) is not None:
            self._audit.record(AuditEvent(principal.name, action, "rejected: reauth_failed", target, None))
            raise AuthError(AuthErrorCode.REAUTH_FAILED, "re-authentication is no longer valid")
        assert proof == PROOF
        self._database.execute(
            "INSERT INTO settings_values (key, value, updated_at) VALUES ('credential.changed', 'yes', 'now')"
        )


def test_a_credential_change_after_the_first_check_stops_the_restore_before_the_swap(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    initialize_schema(database)
    service = BackupService(
        database, BackupConfig(tmp_path / "backups", KeyRing(EncryptionKey.from_text(KEY_TEXT)), "0.1.0")
    )
    name = service.create_management_backup().path.name
    database.execute("INSERT INTO settings_values (key, value, updated_at) VALUES ('after.backup', 'kept', 'now')")
    audit = _RecordingAudit()
    guard = _CredentialChangedAfterFirstCheck(database, audit)
    actions = BackupActions(service, guard, audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    with pytest.raises(AuthError):
        actions.restore(principal, name, confirmed=True, reauth_password=PROOF)
    assert database.query_one("SELECT value FROM settings_values WHERE key = 'after.backup'") is not None
    assert not list((tmp_path / "backups").glob("*pre-restore*"))
    assert [event.result for event in audit.events] == ["rejected: reauth_failed"]


class _FailingStartAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        if event.result == "started":
            message = "audit log is not writable"
            raise AuditWriteError(message)
        self.events.append(event)


def test_a_restore_aborts_when_its_start_cannot_be_audited(tmp_path: Path) -> None:
    database = Database(tmp_path / "state.db")
    initialize_schema(database)
    service = BackupService(
        database, BackupConfig(tmp_path / "backups", KeyRing(EncryptionKey.from_text(KEY_TEXT)), "0.1.0")
    )
    name = service.create_management_backup().path.name
    database.execute("INSERT INTO settings_values (key, value, updated_at) VALUES ('after.backup', 'kept', 'now')")
    audit = _FailingStartAudit()
    actions = BackupActions(service, _Allowing(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    with pytest.raises(AuditWriteError):
        actions.restore(principal, name, confirmed=True, reauth_password=PROOF)
    assert database.query_one("SELECT value FROM settings_values WHERE key = 'after.backup'") is not None
    assert not list((tmp_path / "backups").glob("*pre-restore*"))


class _BlockingBackup:
    """Holds create or restore open until the test releases it, so the overlap is deterministic."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def _hold(self) -> None:
        self.entered.set()
        assert self.release.wait(timeout=10)

    def create_management_backup(self) -> object:
        self._hold()
        return type("Result", (), {"path": Path("held.dmsbak")})()

    def artifact(self, name: str) -> Path:
        return Path(name)

    def restore_management_backup(self, artifact: Path, *, gate: Callable[[], None] | None = None) -> object:
        del artifact
        if gate is not None:
            gate()
        self._hold()
        return RestoreProtocol("management", "held.dmsbak", "now", result="restored")


class _Recording:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


@pytest.mark.parametrize("held", ["create", "restore"])
def test_backup_and_restore_exclude_each_other(held: str) -> None:
    backup = _BlockingBackup()
    audit = _Recording()
    actions = BackupActions(cast("BackupService", backup), _Allowing(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)

    def create() -> None:
        actions.create(principal.actor)

    def restore() -> None:
        actions.restore(principal, "held.dmsbak", confirmed=True, reauth_password=PROOF)

    worker = threading.Thread(target=create if held == "create" else restore)
    worker.start()
    try:
        assert backup.entered.wait(timeout=10)
        for competing in (create, restore):
            with pytest.raises(BackupError) as refused:
                competing()
            assert refused.value.code == "restore_in_progress"
        refusals = [(event.action, event.result) for event in audit.events if event.result == "failed"]
        assert refusals == [("backup.create", "failed"), ("backup.restore", "failed")]
    finally:
        backup.release.set()
        worker.join(timeout=10)
    assert not worker.is_alive()
    create()


def test_a_restore_without_confirmation_is_refused_unaudited_and_replaces_nothing() -> None:
    backup = _BlockingBackup()
    audit = _Recording()
    actions = BackupActions(cast("BackupService", backup), _Allowing(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    with pytest.raises(BackupError) as refused:
        actions.restore(principal, "held.dmsbak", confirmed=False, reauth_password=PROOF)
    assert refused.value.code == "confirmation_required"
    assert not backup.entered.is_set()
    assert audit.events == []


class _Denying(_Allowing):
    def require(self, actor: Actor, permission: str) -> None:
        raise PermissionDeniedError(actor.name, permission)


def _service(tmp_path: Path) -> BackupService:
    database = Database(tmp_path / "state.db")
    initialize_schema(database)
    return BackupService(
        database, BackupConfig(tmp_path / "backups", KeyRing(EncryptionKey.from_text(KEY_TEXT)), "0.1.0")
    )


def test_listing_downloading_and_uploading_need_the_settings_permission_and_touch_nothing_without_it(
    tmp_path: Path,
) -> None:
    audit = _Recording()
    actions = BackupActions(_service(tmp_path), _Denying(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    with pytest.raises(PermissionDeniedError):
        actions.list_backups(principal.actor)
    with pytest.raises(PermissionDeniedError):
        actions.download(principal.actor, "management-backup-manual-x.dmsbak")
    with pytest.raises(PermissionDeniedError):
        actions.restore_upload(
            principal, io.BytesIO(b"DMSMBAK2"), declared_size=8, confirmed=True, reauth_password=PROOF
        )
    assert not audit.events
    assert not (tmp_path / "backups").exists()


def test_a_download_is_audited_with_the_name_only_and_a_missing_file_is_a_failed_attempt(tmp_path: Path) -> None:
    service = _service(tmp_path)
    audit = _Recording()
    actions = BackupActions(service, _Allowing(), audit)
    actor = Actor("root")
    name = service.create_management_backup().path.name
    download = actions.download(actor, name)
    with pytest.raises(BackupError):
        actions.download(actor, "../state.db")
    assert download.name == name
    assert download.size == download.path.stat().st_size
    assert [(e.action, e.target, e.result) for e in audit.events] == [
        ("backup.download", name, "success"),
        ("backup.download", "../state.db", "failed"),
    ]


def test_the_list_names_each_backup_newest_first_and_leaves_out_sidecars_and_protocols(tmp_path: Path) -> None:
    service = _service(tmp_path)
    actions = BackupActions(service, _Allowing(), _Recording())
    first = service.create_management_backup().path
    second = service.create_management_backup().path
    os.utime(first, (1_000_000, 1_000_000))
    (tmp_path / "backups" / "restore-protocol-x.json").write_text("{}")
    names = [entry.name for entry in actions.list_backups(Actor("root"))]
    assert names == [second.name, first.name]


def test_an_oversized_upload_is_refused_before_anything_is_stored_and_audited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.backup_actions.MAX_UPLOAD_BYTES", 16)
    audit = _Recording()
    actions = BackupActions(_service(tmp_path), _Allowing(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    for declared in (17, None):
        with pytest.raises(BackupError) as refused:
            actions.restore_upload(
                principal, io.BytesIO(b"x" * 100), declared_size=declared, confirmed=True, reauth_password=PROOF
            )
        assert refused.value.code == "upload_too_large"
    assert [(e.action, e.result) for e in audit.events] == [("backup.upload", "failed")] * 2
    assert not list((tmp_path / "backups").glob("*"))


def test_an_upload_that_is_no_backup_is_refused_before_the_restore_starts(tmp_path: Path) -> None:
    audit = _Recording()
    actions = BackupActions(_service(tmp_path), _Allowing(), audit)
    principal = Principal("session", "root", Role.ADMINISTRATOR, user_id=1)
    with pytest.raises(BackupError) as refused:
        actions.restore_upload(
            principal, io.BytesIO(b"not a backup"), declared_size=12, confirmed=True, reauth_password=PROOF
        )
    assert refused.value.code == "format_invalid"
    assert [e.action for e in audit.events if e.result == "started"] == []
    assert not list((tmp_path / "backups").glob("*pre-restore*"))
