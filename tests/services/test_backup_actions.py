#!/usr/bin/env python3
#
# tests/services/test_backup_actions.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The restore of the Management_Backup fails closed when its start cannot be audited (Requirements 23.10, 26.1)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import cast

import pytest

from app.auth.roles import Role
from app.auth.service import Principal
from app.db.sqlite.connection import Database
from app.db.sqlite.migrations import migrate
from app.db.sqlite.repositories import AuditEvent
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupError, BackupService, RestoreProtocol
from app.services.backup_actions import BackupActions
from app.services.ports import Actor, AuditWriteError
from tests.conftest import KEY_TEXT
from tests.services.doubles import NoBackup

PROOF = "proof"


class _Allowing:
    def require(self, actor: Actor, permission: str) -> None:
        del actor, permission

    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> None:
        del principal, password, action, target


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
    migrate(database, NoBackup())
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

    def restore_management_backup(self, artifact: Path) -> object:
        del artifact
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
    actions = BackupActions(cast("BackupService", backup), _Allowing(), _Recording())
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
    finally:
        backup.release.set()
        worker.join(timeout=10)
    assert not worker.is_alive()
    create()
