#!/usr/bin/env python3
#
# tests/integration/test_dms_backup_restore.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS_Backup against the official DMS image: a mailbox deleted after the backup works again after the restore.

Run: tools/run-limited.sh uv run --no-sync pytest -m dms_integration tests/integration/test_dms_backup_restore.py
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dms_adapter import LOGIN_A, VERSION, Stack, _adapter, _hash, _ok, root_like_installer

from app.adapters.v17 import IN_PLACE_FILES, MANAGED_FILES
from app.config.inplace import ProtectedFiles
from app.config.volume import ManagedVolume
from app.db.sqlite.connection import Database
from app.security.crypto import KeyRing
from app.services.dms_backup import DmsBackupConfig, DmsBackupService

pytestmark = pytest.mark.dms_integration

ADDRESS = "restore@example.test"


def test_a_restored_dms_backup_brings_a_deleted_mailbox_and_its_login_back(
    stack: Stack, database: Database, keyring: KeyRing, tmp_path: Path
) -> None:
    adapter = _adapter(stack, database, keyring)
    _ok(adapter, database, "create-mailbox", address=ADDRESS, password_hash=_hash(LOGIN_A))
    stack.wait_for(lambda: ADDRESS in stack.run_in_dms("setup", "email", "list").stdout, "the mailbox")
    volume = ManagedVolume(stack.managed, MANAGED_FILES, in_place=ProtectedFiles(IN_PLACE_FILES))
    volume.install_through(root_like_installer(stack.managed))
    service = DmsBackupService(
        volume,
        DmsBackupConfig(tmp_path / "backups", keyring, "0.1.0", dms_version=lambda: VERSION),
    )
    result = service.create()
    _ok(adapter, database, "delete-mailbox", address=ADDRESS)
    stack.wait_for(lambda: ADDRESS not in stack.run_in_dms("setup", "email", "list").stdout, "the removal")
    protocol = service.restore(result.path)
    assert protocol.result == "restored"
    assert "maildata" in protocol.not_restored
    stack.wait_for(lambda: ADDRESS in stack.run_in_dms("setup", "email", "list").stdout, "the restored mailbox")
    stack.wait_for(
        lambda: stack.run_in_dms("doveadm", "auth", "test", ADDRESS, LOGIN_A).returncode == 0, "the restored login"
    )
