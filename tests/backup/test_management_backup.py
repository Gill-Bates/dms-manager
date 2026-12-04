#!/usr/bin/env python3
#
# tests/backup/test_management_backup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Recovery tests for the Management_Backup ("Management data backup") and for the recovery paths of an Apply.

Besides the backup itself the module covers the restoration of a Configuration_Snapshot as a Change_Set through
the regular Apply (Requirement 14.8) and the recovery after a failed Apply (Requirement 46.11, 48.6).
"""

from __future__ import annotations

import json
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import Role
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    ApiKeyRepository,
    ApiKeyUpdate,
    AuditEvent,
    AuditLogRepository,
    ChangeSetRepository,
    DesiredStateRepository,
    GenerationTarget,
    SettingsRepository,
    StartGenerationRepository,
    UserRepository,
)
from app.db.sqlite.schema import SCHEMA_VERSION, current_schema_hash
from app.schemas.domain import AliasKind
from app.security.crypto import EncryptionKey, KeyRing, MissingKeyError, generate_key_text, seal, unseal
from app.services import backup as backup_module
from app.services.backup import (
    FORMAT_VERSION,
    LABEL,
    NOT_BACKED_UP,
    BackupConfig,
    BackupError,
    BackupService,
    read_header,
)
from app.services.ports import Actor
from tests.apply.support import FaultyAdapter, WorldOptions, build_world
from tests.services.doubles import ADMIN

MARKER = "marker-value-that-must-not-appear-in-a-backup-file"
PRIVATE_MODE = 0o600
WRITTEN = datetime(2026, 1, 1, tzinfo=UTC)


def _state(database: Database) -> dict[str, object]:
    return SettingsRepository(database).all()


@pytest.fixture
def populated(database: Database) -> Database:
    SettingsRepository(database).set("marker", MARKER)
    return database


def _service(database: Database, directory: Path, keyring: KeyRing | None) -> BackupService:
    return BackupService(database, BackupConfig(directory, keyring, app_version="0.1.0"))


def _protocols(directory: Path) -> list[dict[str, Any]]:
    return [json.loads(path.read_text()) for path in sorted(directory.glob("restore-protocol-*.json"))]


@pytest.mark.usefixtures("populated")
def test_backup_has_checksum_metadata_manifest_and_private_mode(backup_service: BackupService) -> None:
    result = backup_service.create_management_backup()

    assert result.verified
    assert result.label == LABEL == "Management data backup"
    assert backup_service.verify_checksum(result.path) == result.sha256
    assert stat.S_IMODE(result.path.stat().st_mode) == PRIVATE_MODE
    header = read_header(result.path)
    assert header["format"] == FORMAT_VERSION
    assert header["schema_version"] == SCHEMA_VERSION
    assert header["schema_hash"] == current_schema_hash()
    assert header["app_version"] == "0.1.0"
    assert header["dms_version"] == "unknown"  # the version is not detected; nothing is guessed
    assert set(NOT_BACKED_UP) <= set(header["manifest"]["not_backed_up"])
    assert {"audit_log", "desired_state_snapshots", "config_snapshots"} <= set(header["manifest"]["included"])
    assert MARKER.encode() not in result.path.read_bytes()


def test_without_a_key_there_is_no_backup_and_no_plaintext_fallback(populated: Database, backup_dir: Path) -> None:
    keyless = _service(populated, backup_dir, None)

    with pytest.raises(MissingKeyError):
        keyless.create_management_backup()

    assert not backup_dir.exists() or not list(backup_dir.glob("*"))


def test_a_name_collision_does_not_delete_the_existing_backup(
    populated: Database, backup_dir: Path, keyring: KeyRing
) -> None:
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    service = BackupService(populated, BackupConfig(backup_dir, keyring, app_version="0.1.0", clock=lambda: fixed))
    first = service.create_management_backup()

    with pytest.raises(BackupError) as raised:
        service.create_management_backup()

    assert raised.value.code == "backup_failed"
    assert service.verify_checksum(first.path) == first.sha256


def test_a_checksum_failure_is_a_backup_error_and_leaves_no_artifact(
    populated: Database, backup_dir: Path, keyring: KeyRing, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(_path: Path) -> str:
        message = "input/output error"
        raise OSError(message)

    monkeypatch.setattr(backup_module, "sha256_file", unreadable)

    with pytest.raises(BackupError) as raised:
        _service(populated, backup_dir, keyring).create_management_backup()

    assert raised.value.code == "backup_failed"
    assert not list(backup_dir.glob("management-backup-*"))


def test_a_restore_stays_restored_when_its_protocol_cannot_be_persisted(
    populated: Database, backup_service: BackupService, backup_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "changed later")

    def unserializable(_protocol: object) -> None:
        message = "read-only file system"
        raise OSError(message)

    # asdict is only used to serialize the protocol, so this fails exactly the persisting step.
    monkeypatch.setattr(backup_module, "asdict", unserializable)
    protocol = backup_service.restore_management_backup(result.path)

    assert protocol.result == "restored"
    assert protocol.protocol_persisted is False
    assert _state(populated)["marker"] == MARKER
    assert not _protocols(backup_dir)


def test_restore_returns_to_the_backed_up_state_and_writes_a_protocol(
    populated: Database, backup_service: BackupService, backup_dir: Path
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "changed later")
    SettingsRepository(populated).set("extra", 1)

    protocol = backup_service.restore_management_backup(result.path)

    assert _state(populated) == {"marker": MARKER}
    assert protocol.result == "restored"
    assert protocol.level == "management"
    assert protocol.backup == result.path.name
    assert [check["name"] for check in protocol.checks] == ["checksum", "compatibility", "key", "integrity"]
    assert all(check["ok"] for check in protocol.checks)
    assert "audit_log" in protocol.restored
    assert protocol.safety_backup is not None
    assert (backup_dir / protocol.safety_backup).exists()
    assert _protocols(backup_dir)[-1]["result"] == "restored"
    SettingsRepository(populated).set("after", True)
    assert _state(populated)["after"] is True


def test_restore_creates_a_private_backup_directory_for_a_fresh_instance(
    populated: Database, backup_service: BackupService, keyring: KeyRing, tmp_path: Path
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "changed later")
    restore_directory = tmp_path / "fresh-backup-directory"
    assert not restore_directory.exists()

    protocol = _service(populated, restore_directory, keyring).restore_management_backup(result.path)

    assert _state(populated) == {"marker": MARKER}
    assert protocol.result == "restored"
    assert protocol.safety_backup is not None
    assert (restore_directory / protocol.safety_backup).is_file()
    assert _protocols(restore_directory)[-1]["result"] == "restored"
    assert stat.S_IMODE(restore_directory.stat().st_mode) & 0o077 == 0


MANAGEMENT_QUERIES = (
    "SELECT * FROM app_users ORDER BY 1",
    "SELECT * FROM api_keys ORDER BY 1",
    "SELECT * FROM settings_values ORDER BY 1",
    "SELECT * FROM desired_state_snapshots ORDER BY 1",
    "SELECT * FROM change_sets ORDER BY 1",
    "SELECT * FROM change_items ORDER BY 1",
    "SELECT * FROM start_setting_generations ORDER BY 1",
)
# A restore keeps audit entries written after the backup, so audit_log is compared as a superset.
AUDIT_QUERY = "SELECT * FROM audit_log ORDER BY 1"


def _dump(database: Database) -> list[list[dict[str, Any]]]:
    return [[dict(row) for row in database.query_all(query)] for query in MANAGEMENT_QUERIES]


def _audit(database: Database) -> list[dict[str, Any]]:
    return [dict(row) for row in database.query_all(AUDIT_QUERY)]


def _seed_related_records(database: Database) -> None:
    user_id = UserRepository(database).create("operator", "$6$seed$hash", "admin")
    ApiKeyRepository(database).create("key-hash-1", "admin", label="ci")
    change_set_id = ChangeSetRepository(database).create("operator", None)
    ChangeSetRepository(database).add_item(change_set_id, "spam.greylisting.enabled", True, False, "runtime_change")
    ChangeSetRepository(database).add_reset_item(change_set_id, "mail.mailbox_size_limit", 5, "mail_server_recreate")
    generations = StartGenerationRepository(database)
    generations.add(change_set_id, "mail.message_size_limit", WRITTEN, GenerationTarget(True, 1, "user_override"))
    generations.add(change_set_id, "mail.mailbox_size_limit", WRITTEN, GenerationTarget(False, None, "never_set"))
    DesiredStateRepository(database).append("bootstrap", "operator", {"values": {"k": user_id}})
    AuditLogRepository(database).append(
        AuditEvent(actor="operator", action="changeset.create", result="success", change_set_id=change_set_id)
    )


def test_restore_returns_every_management_table_and_its_relations_to_the_backed_up_state(
    populated: Database, backup_service: BackupService
) -> None:
    _seed_related_records(populated)
    expected = _dump(populated)
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "changed later")
    populated.execute("DELETE FROM api_keys")
    UserRepository(populated).create("intruder", "$6$other$hash", "admin")
    DesiredStateRepository(populated).append("apply", "intruder", {"values": {}}, base_revision=1, change_set_id=1)
    AuditLogRepository(populated).append(AuditEvent(actor="intruder", action="x", result="success"))
    assert _dump(populated) != expected
    audit_before_restore = _audit(populated)

    backup_service.restore_management_backup(result.path)

    revoked_after_backup: list[dict[str, Any]] = []
    expected[MANAGEMENT_QUERIES.index("SELECT * FROM api_keys ORDER BY 1")] = revoked_after_backup
    assert _dump(populated) == expected
    assert [row["kind"] for row in populated.query_all("SELECT kind FROM change_items ORDER BY id")] == ["set", "reset"]
    assert [row["logical_key"] for row in StartGenerationRepository(populated).latest_per_key().values()] == [
        "mail.mailbox_size_limit",
        "mail.message_size_limit",
    ]
    audit_after = _audit(populated)
    assert all(row in audit_after for row in audit_before_restore)
    assert populated.query_all("PRAGMA foreign_key_check") == []


def test_restore_does_not_revive_older_credentials_grants_or_deleted_identities(
    populated: Database, backup_service: BackupService
) -> None:
    users = UserRepository(populated)
    keys = ApiKeyRepository(populated)
    demoted = users.create("demoted", "$6$old$hash", "admin")
    deleted = users.create("deleted", "$6$gone$hash", "admin")
    key_id = keys.create("key-hash-kept", "admin", label="ci")
    result = backup_service.create_management_backup()
    rotated_hash = "$6$new$hash"
    users.update(demoted, pwd_hash=rotated_hash, role="readonly")
    users.delete(deleted)
    reused = users.create("Deleted", "$6$other$hash", "readonly")
    expiry = datetime(2026, 1, 1, tzinfo=UTC)
    keys.update(key_id, ApiKeyUpdate(role="readonly", active=False, expires_at=expiry))

    backup_service.restore_management_backup(result.path)

    rows = {row["name"]: dict(row) for row in populated.query_all("SELECT * FROM app_users")}
    assert (rows["demoted"]["pwd_hash"], rows["demoted"]["role"]) == (rotated_hash, "readonly")
    assert rows["deleted"]["active"] == 0
    assert reused not in {row["id"] for row in rows.values() if row["active"]}
    key = keys.get(key_id)
    assert key is not None
    assert (key["role"], key["active"], key["expires_at"]) == ("readonly", 0, expiry.isoformat())


def test_a_rejected_restore_leaves_every_management_table_unchanged(
    populated: Database, backup_service: BackupService
) -> None:
    _seed_related_records(populated)
    result = backup_service.create_management_backup()
    damaged = bytearray(result.path.read_bytes())
    damaged[-10] ^= 0xFF
    result.path.write_bytes(bytes(damaged))
    SettingsRepository(populated).set("marker", "current")
    before = _dump(populated)

    with pytest.raises(BackupError):
        backup_service.restore_management_backup(result.path)

    assert _dump(populated) == before


def test_restore_after_the_database_was_emptied_of_user_data(
    populated: Database, backup_service: BackupService
) -> None:
    result = backup_service.create_management_backup()
    populated.execute("DELETE FROM settings_values")

    backup_service.restore_management_backup(result.path)

    assert _state(populated) == {"marker": MARKER}


def test_damaged_backup_is_rejected_without_a_change(
    populated: Database, backup_service: BackupService, backup_dir: Path
) -> None:
    result = backup_service.create_management_backup()
    damaged = bytearray(result.path.read_bytes())
    damaged[-10] ^= 0xFF
    result.path.write_bytes(bytes(damaged))
    SettingsRepository(populated).set("marker", "current")

    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(result.path)

    assert caught.value.code == "checksum_mismatch"
    assert _state(populated) == {"marker": "current"}
    protocol = _protocols(backup_dir)[-1]
    assert protocol["result"] == "aborted"
    assert protocol["checks"][0]["name"] == "checksum"


@pytest.mark.usefixtures("populated")
def test_missing_checksum_file_is_rejected(backup_service: BackupService) -> None:
    result = backup_service.create_management_backup()
    result.checksum_path.unlink()

    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(result.path)

    assert caught.value.code == "checksum_missing"


def test_tampered_backup_with_a_fixed_checksum_still_fails_authentication(
    populated: Database, backup_service: BackupService
) -> None:
    result = backup_service.create_management_backup()
    tampered = bytearray(result.path.read_bytes())
    tampered[-10] ^= 0xFF
    result.path.write_bytes(bytes(tampered))
    result.checksum_path.write_text(f"{backup_module.sha256_file(result.path)}  {result.path.name}\n")
    SettingsRepository(populated).set("marker", "current")

    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(result.path)

    assert caught.value.code == "authentication_failed"
    assert _state(populated) == {"marker": "current"}


def test_missing_key_rejects_the_restore_without_a_change(
    populated: Database, backup_service: BackupService, backup_dir: Path
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "current")

    with pytest.raises(BackupError) as caught:
        _service(populated, backup_dir, None).restore_management_backup(result.path)

    assert caught.value.code == "missing_key"
    assert _state(populated) == {"marker": "current"}


def test_wrong_key_rejects_the_restore_without_a_change(
    populated: Database, backup_service: BackupService, backup_dir: Path
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "current")
    stranger = KeyRing(EncryptionKey.from_text(generate_key_text()))

    with pytest.raises(BackupError) as caught:
        _service(populated, backup_dir, stranger).restore_management_backup(result.path)

    assert caught.value.code == "unknown_key"
    assert _state(populated) == {"marker": "current"}
    assert _protocols(backup_dir)[-1]["result"] == "aborted"


def test_backup_stays_restorable_after_key_rotation(
    populated: Database, backup_service: BackupService, backup_dir: Path, keyring: KeyRing
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "current")
    rotated = KeyRing(EncryptionKey.from_text(generate_key_text()), previous=(keyring.active,))

    _service(populated, backup_dir, rotated).restore_management_backup(result.path)

    assert _state(populated) == {"marker": MARKER}


def test_incompatible_schema_is_rejected_before_anything_is_replaced(
    populated: Database, backup_service: BackupService, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "current")
    monkeypatch.setattr(backup_module, "SCHEMA_VERSION", SCHEMA_VERSION - 1)

    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(result.path)

    assert caught.value.code == "incompatible"
    assert _state(populated) == {"marker": "current"}


def _assert_refused_without_side_effects(populated: Database, backup_service: BackupService, artifact: Path) -> None:
    SettingsRepository(populated).set("marker", "current")
    before = _dump(populated)
    backups = sorted(path.name for path in artifact.parent.glob("management-backup-*"))
    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(artifact)
    assert caught.value.code == "incompatible"
    assert _dump(populated) == before
    assert sorted(path.name for path in artifact.parent.glob("management-backup-*")) == backups


def test_a_backup_of_an_older_schema_is_refused_while_the_service_runs(
    populated: Database, backup_service: BackupService, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = backup_service.create_management_backup()
    monkeypatch.setattr(backup_module, "SCHEMA_VERSION", SCHEMA_VERSION + 1)
    _assert_refused_without_side_effects(populated, backup_service, result.path)


@pytest.mark.parametrize(
    "statements",
    [
        ["ALTER TABLE settings_values ADD COLUMN old_development_column TEXT"],
        # The schema before the generations table and the typed item kind.
        ["DROP TABLE start_setting_generations", "ALTER TABLE change_items DROP COLUMN kind"],
    ],
    ids=["extra-column", "schema-before-generations-and-item-kind"],
)
def test_a_backup_payload_with_a_different_schema_is_refused_before_live_replacement(
    populated: Database, backup_service: BackupService, keyring: KeyRing, tmp_path: Path, statements: list[str]
) -> None:
    result = backup_service.create_management_backup()
    SettingsRepository(populated).set("marker", "current")
    data = result.path.read_bytes()
    header = read_header(result.path)
    header_bytes = json.dumps(header, sort_keys=True).encode()
    prefix_end = data.index(header_bytes) + len(header_bytes)
    aad = data[:prefix_end]
    plaintext = unseal(keyring.active, data[prefix_end:], aad)
    incompatible = tmp_path / "incompatible-schema.db"
    incompatible.write_bytes(plaintext)
    connection = sqlite3.connect(incompatible)
    try:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    finally:
        connection.close()
    result.path.write_bytes(aad + seal(keyring.active, incompatible.read_bytes(), aad))
    digest = backup_module.sha256_file(result.path)
    backup_module.sidecar_path(result.path).write_text(f"{digest}  {result.path.name}\n", encoding="ascii")

    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(result.path)

    assert caught.value.code == "incompatible"
    assert _state(populated) == {"marker": "current"}
    assert not list(result.path.parent.glob("*pre-restore*"))


@pytest.mark.usefixtures("populated")
def test_unrelated_file_is_not_a_backup(backup_service: BackupService, tmp_path: Path) -> None:
    fake = tmp_path / "fake.dmsbak"
    fake.write_bytes(b"not a backup")
    Path(str(fake) + ".sha256").write_text(f"{backup_module.sha256_file(fake)}  fake.dmsbak\n")

    with pytest.raises(BackupError) as caught:
        backup_service.restore_management_backup(fake)

    assert caught.value.code == "format_invalid"


# Restoration through the regular Apply and recovery after a failed Apply

QUOTA_ANNA = "mailbox.anna@example.org.quota"
ALIAS_SALES = "alias.sales@example.org.targets"
CHANGED_QUOTA = 4096
CHECKER = Actor("checker", "10.0.0.5")


def _snapshot_of(database: Database, change_set_id: int) -> int:
    row = database.query_one("SELECT id FROM config_snapshots WHERE change_set_id = ?", (change_set_id,))
    assert row is not None
    return int(row["id"])


def test_a_configuration_snapshot_is_restored_as_a_change_set_through_the_regular_apply(database: Database) -> None:
    world = build_world(options=WorldOptions(database=database, users={CHECKER.name: Role.OPERATOR}))
    world.initialize()
    applied = world.apply({QUOTA_ANNA: CHANGED_QUOTA, ALIAS_SALES: ["anna@example.org"]})
    assert applied.status == "succeeded"
    snapshot_id = _snapshot_of(database, applied.change_set_id)
    stored = database.query_one("SELECT * FROM config_snapshots WHERE id = ?", (snapshot_id,))
    assert stored is not None

    restored = world.engine.restore_snapshot(CHECKER, snapshot_id)

    assert restored.change_set.creator == "checker"
    assert {item.logical_key: item.new_value for item in restored.change_set.items} == {QUOTA_ANNA: 0, ALIAS_SALES: []}
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == CHANGED_QUOTA  # staging changed nothing
    _, confirmation = world.review(restored.change_set.id)
    outcome = world.engine.apply(ADMIN, restored.change_set.id, confirmation)

    assert outcome.status == "succeeded"
    assert world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] is None
    assert (AliasKind.ADDRESS.value, "sales@example.org") not in world.adapter.state.aliases
    assert [row["origin"] for row in world.snapshots()] == ["bootstrap", "apply", "apply"]
    finalize = database.query_all(
        "SELECT * FROM audit_log WHERE action = 'apply.finalize' AND change_set_id = ?", (restored.change_set.id,)
    )
    assert [row["actor"] for row in finalize] == ["admin"]
    assert "creator:checker" in finalize[0]["target"]  # creator and confirmer are audited apart
    unchanged = database.query_one("SELECT * FROM config_snapshots WHERE id = ?", (snapshot_id,))
    assert unchanged is not None
    assert dict(unchanged) == dict(stored)


def test_values_a_snapshot_cannot_carry_are_reported_not_invented(database: Database) -> None:
    world = build_world(options=WorldOptions(database=database))
    world.initialize()
    applied = world.apply(
        {"mailbox.carl@example.org.exists": True}, {"carl@example.org": "Correct-horse-battery-staple-9"}
    )
    snapshot_id = _snapshot_of(database, applied.change_set_id)
    world.adapter.state.mailboxes["carl@example.org"]["quota_bytes"] = 1

    restored = world.engine.restore_snapshot(ADMIN, snapshot_id)

    keys = {item.logical_key: item.new_value for item in restored.change_set.items}
    assert keys == {"mailbox.carl@example.org.exists": False}  # the earlier state: the mailbox did not exist
    assert all("password" not in key for key in keys)  # a password hash was never part of the snapshot


def test_after_a_failed_apply_the_configuration_is_recovered_through_the_regular_apply(database: Database) -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    world = build_world(adapter, WorldOptions(database=database))
    world.initialize()
    adapter.fail.add("set-alias")
    failed = world.apply({QUOTA_ANNA: CHANGED_QUOTA, ALIAS_SALES: ["anna@example.org"]})
    assert failed.status == "partial"
    assert adapter.state.mailboxes["anna@example.org"]["quota_bytes"] == CHANGED_QUOTA
    snapshots_after_failure = world.snapshots()
    assert [row["origin"] for row in snapshots_after_failure] == ["bootstrap"]  # the failed Apply left the baseline
    adapter.fail.clear()

    restored = world.engine.restore_snapshot(ADMIN, _snapshot_of(database, failed.change_set_id))
    _, confirmation = world.review(restored.change_set.id)
    outcome = world.engine.apply(ADMIN, restored.change_set.id, confirmation)

    assert outcome.status == "succeeded"
    assert adapter.state.mailboxes["anna@example.org"]["quota_bytes"] is None
    report = world.drift.check("after_apply")
    assert report is not None
    assert report.has_drift is False
    assert [row["origin"] for row in world.snapshots()] == ["bootstrap", "apply"]


def test_a_management_backup_taken_before_an_apply_restores_the_management_state_after_it_failed(
    database: Database, backup_service: BackupService
) -> None:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    world = build_world(adapter, WorldOptions(database=database))
    world.initialize()
    change_set = world.stage({QUOTA_ANNA: CHANGED_QUOTA})
    package, confirmation = world.review(change_set)
    assert package.plan is not None
    backup = backup_service.create_management_backup()
    expected = _dump(database)
    adapter.fail.add("set-quota-target")

    outcome = world.engine.apply(ADMIN, change_set, confirmation)
    assert outcome.status == "failed"
    assert _dump(database) != expected

    protocol = backup_service.restore_management_backup(backup.path)

    assert protocol.result == "restored"
    assert _dump(database) == expected
    assert world.status(change_set) == "in_review"  # the state before the failed Apply, ready for a new try
    adapter.fail.clear()
    assert world.engine.apply(ADMIN, change_set, confirmation).status == "succeeded"
