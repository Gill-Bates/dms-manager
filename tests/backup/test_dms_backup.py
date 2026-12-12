#!/usr/bin/env python3
#
# tests/backup/test_dms_backup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Recovery tests for the DMS_Backup: checksum, versions, scope labelling and the encrypted restore (46.11, 48.6)."""

from __future__ import annotations

import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from app.adapters.v17 import MANAGED_FILES
from app.config.volume import ManagedVolume
from app.security.crypto import EncryptionKey, KeyRing, MissingKeyError
from app.services.backup import INCLUDED, BackupError, sha256_file, sidecar_path
from app.services.dms_backup import (
    BACKED_UP_KINDS,
    COVERAGE_PARTIAL,
    COVERAGE_VERIFIED,
    NOT_BACKED_UP_PROCEDURES,
    DmsBackupConfig,
    DmsBackupService,
    OperatorProcedure,
    coverage,
    read_header,
)
from tests.conftest import OTHER_KEY_TEXT
from tests.fake_installer import attached

PRIVATE_MODE = 0o600
HASH_MARKER = "{SHA512-CRYPT}$6$marker-hash-that-must-not-appear-in-a-backup-file"
ACCOUNTS = MANAGED_FILES[0]
DISK_FULL = "disk full"
ORIGINAL = {ACCOUNTS: f"user@example.test|{HASH_MARKER}\n", MANAGED_FILES[1]: "news@example.test user@example.test\n"}


def _volume(root: Path) -> ManagedVolume:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in ORIGINAL.items():
        (root / name).write_text(text, encoding="utf-8")
    return attached(ManagedVolume(root, MANAGED_FILES), root)


def _service(
    volume: ManagedVolume, directory: Path, keyring: KeyRing | None, dms_version: str | None = "17.0.0"
) -> DmsBackupService:
    return DmsBackupService(volume, DmsBackupConfig(directory, keyring, "0.1.0", dms_version=lambda: dms_version))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "managed"


@pytest.fixture
def volume(root: Path) -> ManagedVolume:
    return _volume(root)


@pytest.fixture
def service(volume: ManagedVolume, backup_dir: Path, keyring: KeyRing) -> DmsBackupService:
    return _service(volume, backup_dir, keyring)


def test_a_backup_has_checksum_versions_manifest_and_hides_the_password_hashes(
    service: DmsBackupService, volume: ManagedVolume
) -> None:
    result = service.create()
    assert stat.S_IMODE(result.path.stat().st_mode) == PRIVATE_MODE
    assert HASH_MARKER.encode() not in result.path.read_bytes()
    header = read_header(result.path)
    assert header["dms_version"] == "17.0.0"
    assert header["app_version"] == "0.1.0"
    assert set(header["manifest"]["files"]) == set(volume.files)
    assert sidecar_path(result.path).read_text(encoding="ascii").split()[0] == result.sha256


def test_the_backup_labels_what_it_does_not_hold_and_claims_no_full_recovery(service: DmsBackupService) -> None:
    header = read_header(service.create().path)
    kinds = {item["kind"]: item for item in header["manifest"]["not_backed_up"]}
    assert {"maildata", "dkim_keys", "sieve_filters", "rspamd_learning", "mail_state"} <= set(kinds)
    assert all(item["procedure"] and item["tested"] is False for item in kinds.values())
    assert header["manifest"]["recovery_coverage"] == COVERAGE_PARTIAL
    scopes = coverage(MANAGED_FILES)
    assert scopes.app_included == INCLUDED
    assert set(scopes.dms_backed_up) == set(BACKED_UP_KINDS)
    assert not set(scopes.app_included) & set(scopes.dms_backed_up)


def test_the_recovery_coverage_is_verified_only_when_every_omitted_kind_has_a_tested_procedure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tested = tuple(OperatorProcedure(item.kind, item.procedure, tested=True) for item in NOT_BACKED_UP_PROCEDURES)
    monkeypatch.setattr("app.services.dms_backup.NOT_BACKED_UP_PROCEDURES", tested)
    assert coverage().recovery_coverage == COVERAGE_VERIFIED


def test_a_restore_returns_the_files_and_names_what_it_did_not_restore(
    service: DmsBackupService, volume: ManagedVolume, root: Path
) -> None:
    result = service.create()
    (root / ACCOUNTS).write_text("changed@example.test|x\n", encoding="utf-8")
    protocol = service.restore(result.path)
    assert protocol.result == "restored"
    assert {name: volume.read(name) for name in ORIGINAL} == ORIGINAL
    assert set(protocol.restored) == set(volume.files)
    assert "maildata" in protocol.not_restored
    assert protocol.recovery_coverage == COVERAGE_PARTIAL
    assert protocol.safety_backup is not None
    assert all(check["ok"] for check in protocol.checks)


@pytest.mark.parametrize("failing_write", range(len(ORIGINAL)))
def test_a_restore_that_fails_on_any_file_write_leaves_the_original_state(
    service: DmsBackupService, volume: ManagedVolume, root: Path, monkeypatch: pytest.MonkeyPatch, failing_write: int
) -> None:
    result = service.create()
    changed = {name: f"changed-{index}\n" for index, name in enumerate(ORIGINAL)}
    for name, text in changed.items():
        (root / name).write_text(text, encoding="utf-8")
    real_update = volume.update
    calls: list[str] = []

    def flaky(name: str, change: Callable[[str], str]) -> None:
        calls.append(name)
        if len(calls) == failing_write + 1:
            raise OSError(DISK_FULL)
        real_update(name, change)

    monkeypatch.setattr(volume, "update", flaky)
    with pytest.raises(BackupError) as raised:
        service.restore(result.path)
    assert raised.value.code == "restore_failed"
    assert {name: volume.read(name) for name in ORIGINAL} == changed


def test_a_damaged_artifact_aborts_the_restore_before_anything_is_written(
    service: DmsBackupService, volume: ManagedVolume
) -> None:
    result = service.create()
    data = bytearray(result.path.read_bytes())
    data[-5] ^= 0xFF
    result.path.write_bytes(bytes(data))
    with pytest.raises(BackupError) as raised:
        service.restore(result.path)
    assert raised.value.code == "checksum_mismatch"
    assert volume.read(ACCOUNTS) == ORIGINAL[ACCOUNTS]


def test_a_tampered_artifact_with_a_fixed_checksum_fails_authentication(
    service: DmsBackupService, volume: ManagedVolume
) -> None:
    result = service.create()
    data = bytearray(result.path.read_bytes())
    data[-5] ^= 0xFF
    result.path.write_bytes(bytes(data))
    sidecar_path(result.path).write_text(f"{sha256_file(result.path)}  {result.path.name}\n", encoding="ascii")
    with pytest.raises(BackupError) as raised:
        service.restore(result.path)
    assert raised.value.code == "authentication_failed"
    assert volume.read(ACCOUNTS) == ORIGINAL[ACCOUNTS]


@pytest.mark.parametrize(("current", "code"), [("16.0.1", "incompatible"), (None, "version_unconfirmed")])
def test_a_restore_aborts_on_a_different_or_unconfirmed_dms_version(
    service: DmsBackupService, volume: ManagedVolume, root: Path, current: str | None, code: str
) -> None:
    result = service.create()
    (root / ACCOUNTS).write_text("changed@example.test|x\n", encoding="utf-8")
    with pytest.raises(BackupError) as raised:
        _service(volume, service.directory, service.keyring, current).restore(result.path)
    assert raised.value.code == code
    assert volume.read(ACCOUNTS) == "changed@example.test|x\n"


def test_the_restore_needs_the_right_key_and_never_falls_back_to_plaintext(
    service: DmsBackupService, volume: ManagedVolume, root: Path, backup_dir: Path
) -> None:
    result = service.create()
    (root / ACCOUNTS).write_text("changed@example.test|x\n", encoding="utf-8")
    wrong = _service(volume, backup_dir, KeyRing(EncryptionKey.from_text(OTHER_KEY_TEXT)))
    with pytest.raises(BackupError) as unknown:
        wrong.restore(result.path)
    assert unknown.value.code == "unknown_key"
    with pytest.raises(BackupError) as missing:
        _service(volume, backup_dir, None).restore(result.path)
    assert missing.value.code == "missing_key"
    assert volume.read(ACCOUNTS) == "changed@example.test|x\n"


def test_without_a_key_there_is_no_backup(volume: ManagedVolume, backup_dir: Path) -> None:
    with pytest.raises(MissingKeyError):
        _service(volume, backup_dir, None).create()
    assert not list(backup_dir.glob("*")) if backup_dir.exists() else True


def test_only_a_plain_dms_backup_name_is_found(service: DmsBackupService) -> None:
    name = service.create().path.name
    assert service.artifact(name).name == name
    for bad in ("../" + name, "management-backup-x.dmsbak", ".hidden" + name, ""):
        with pytest.raises(BackupError) as raised:
            service.artifact(bad)
        assert raised.value.code == "backup_not_found"
