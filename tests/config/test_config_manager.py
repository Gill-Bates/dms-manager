#!/usr/bin/env python3
#
# tests/config/test_config_manager.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Config_Manager against temporary directories only: replace, snapshot, validation, conflicts, rights."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from app.config.manager import (
    ABSENT,
    REGULAR,
    SECRET_FILE_MODE,
    ConfigManager,
    ConfigValidationError,
    ConflictError,
    DurabilityUnconfirmedError,
    FileMutation,
    FileRevision,
    PermissionPolicyError,
    UnsafeTargetError,
)
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ConfigSnapshotRepository
from app.security.crypto import KeyRing, MissingKeyError, decrypt_blob

SECRET_MODE = 0o600
GROUP_READABLE_MODE = 0o640
DEFAULT_MODE = 0o644
FILE = "postfix-accounts.cf"
OLD = b"old@example.org|{SHA512-CRYPT}$6$a$b\n"
NEW = b"old@example.org|{SHA512-CRYPT}$6$a$b\nnew@example.org|{SHA512-CRYPT}$6$c$d\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    directory = tmp_path / "managed"
    directory.mkdir()
    return directory


@pytest.fixture
def change_set(database: Database) -> int:
    return ChangeSetRepository(database).create("op", None)


@pytest.fixture
def snapshots(database: Database) -> ConfigSnapshotRepository:
    return ConfigSnapshotRepository(database)


@pytest.fixture
def manager(root: Path, snapshots: ConfigSnapshotRepository, keyring: KeyRing) -> ConfigManager:
    return ConfigManager(root, snapshots, keyring, allowed_files=[FILE, "dovecot-quotas.cf"])


def _accept(_content: bytes) -> None:
    return None


def _mutation(
    manager: ConfigManager,
    content: bytes = NEW,
    *,
    validate: Callable[[bytes], None] = _accept,
    secret: bool = False,
    mode: int | None = None,
) -> FileMutation:
    base, _ = manager.read(FILE)
    return FileMutation(FILE, base, lambda _current: content, validate, secret=secret, mode=mode)


def test_write_replaces_the_file_atomically_with_a_new_inode(
    manager: ConfigManager, root: Path, change_set: int
) -> None:
    (root / FILE).write_bytes(OLD)
    before = (root / FILE).stat().st_ino

    result = manager.write(_mutation(manager), change_set_id=change_set)

    assert (root / FILE).read_bytes() == NEW
    assert (root / FILE).stat().st_ino != before  # replaced, not edited in place
    assert manager.read(FILE)[0] == result.revision
    assert sorted(path.name for path in root.iterdir()) == [FILE]  # no temporary file left


def test_failed_write_keeps_the_old_file_and_removes_the_temporary(
    manager: ConfigManager, root: Path, change_set: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / FILE).write_bytes(OLD)
    mutation = _mutation(manager)

    def broken_fsync(_descriptor: int) -> None:
        message = "disk full"
        raise OSError(message)

    monkeypatch.setattr(os, "fsync", broken_fsync)
    with pytest.raises(OSError, match="disk full"):
        manager.write(mutation, change_set_id=change_set)

    assert (root / FILE).read_bytes() == OLD
    assert [path.name for path in root.iterdir()] == [FILE]


def test_a_failed_directory_sync_after_the_replace_is_reported_not_swallowed(
    manager: ConfigManager, root: Path, change_set: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / FILE).write_bytes(OLD)
    mutation = _mutation(manager)
    real_fsync = os.fsync
    calls: list[int] = []

    def fsync_failing_on_the_directory(descriptor: int) -> None:
        calls.append(descriptor)
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            message = "input/output error"
            raise OSError(message)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fsync_failing_on_the_directory)
    with pytest.raises(DurabilityUnconfirmedError, match="could not be synced"):
        manager.write(mutation, change_set_id=change_set)

    assert (root / FILE).read_bytes() == NEW
    assert [path.name for path in root.iterdir()] == [FILE]


def test_previous_version_is_stored_before_the_file_is_written(
    manager: ConfigManager,
    root: Path,
    change_set: int,
    snapshots: ConfigSnapshotRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (root / FILE).write_bytes(OLD)
    real_fsync = os.fsync
    seen_at_write: list[int] = []

    def spying_fsync(descriptor: int) -> None:
        seen_at_write.append(len(snapshots.for_change_set(change_set)))
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", spying_fsync)
    result = manager.write(_mutation(manager), change_set_id=change_set)

    assert seen_at_write[0] == 1  # the snapshot existed when the first byte was made durable
    stored = snapshots.get(result.snapshot_id)
    assert stored is not None
    assert stored["content_before"] == OLD
    assert (stored["encrypted"], stored["file"]) == (0, FILE)


def test_secret_content_is_stored_encrypted_and_readable_with_the_key(
    manager: ConfigManager, root: Path, change_set: int, snapshots: ConfigSnapshotRepository, keyring: KeyRing
) -> None:
    (root / FILE).write_bytes(OLD)

    result = manager.write(_mutation(manager, secret=True), change_set_id=change_set)

    stored = snapshots.get(result.snapshot_id)
    assert stored is not None
    assert stored["encrypted"] == 1
    assert b"SHA512-CRYPT" not in stored["content_before"]
    assert decrypt_blob(keyring, stored["content_before"], b"config-snapshot:" + FILE.encode()) == OLD


def test_secret_content_without_a_key_is_refused_without_a_change(
    root: Path, change_set: int, snapshots: ConfigSnapshotRepository
) -> None:
    keyless = ConfigManager(root, snapshots, None, allowed_files=[FILE])
    (root / FILE).write_bytes(OLD)

    with pytest.raises(MissingKeyError):
        keyless.write(_mutation(keyless, secret=True), change_set_id=change_set)

    assert (root / FILE).read_bytes() == OLD
    assert snapshots.for_change_set(change_set) == []


def test_validation_error_leaves_file_and_snapshots_unchanged(
    manager: ConfigManager, root: Path, change_set: int, snapshots: ConfigSnapshotRepository
) -> None:
    (root / FILE).write_bytes(OLD)
    before = (root / FILE).stat()

    def reject(_content: bytes) -> None:
        message = "line 2: not an address"
        raise ValueError(message)

    with pytest.raises(ConfigValidationError, match="line 2"):
        manager.write(_mutation(manager, validate=reject), change_set_id=change_set)

    after = (root / FILE).stat()
    assert (root / FILE).read_bytes() == OLD
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert snapshots.for_change_set(change_set) == []
    assert [path.name for path in root.iterdir()] == [FILE]


def test_changed_content_is_a_conflict_and_the_external_change_survives(
    manager: ConfigManager, root: Path, change_set: int
) -> None:
    (root / FILE).write_bytes(OLD)
    mutation = _mutation(manager)
    (root / FILE).write_bytes(OLD + b"external@example.org|{SHA512-CRYPT}$6$e$f\n")

    with pytest.raises(ConflictError, match="content changed"):
        manager.write(mutation, change_set_id=change_set)

    assert b"external@example.org" in (root / FILE).read_bytes()


def test_replaced_file_with_equal_content_is_a_conflict(manager: ConfigManager, root: Path, change_set: int) -> None:
    (root / FILE).write_bytes(OLD)
    mutation = _mutation(manager)
    replacement = root / "other"
    replacement.write_bytes(OLD)
    replacement.replace(root / FILE)  # what an external tool does: same bytes, different inode

    with pytest.raises(ConflictError, match="different inode"):
        manager.write(mutation, change_set_id=change_set)

    assert (root / FILE).read_bytes() == OLD


def test_target_replaced_by_a_symlink_is_refused_and_not_followed(
    manager: ConfigManager, root: Path, change_set: int, tmp_path: Path
) -> None:
    (root / FILE).write_bytes(OLD)
    mutation = _mutation(manager)
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside\n")
    (root / FILE).unlink()
    (root / FILE).symlink_to(outside)

    with pytest.raises(UnsafeTargetError):
        manager.write(mutation, change_set_id=change_set)

    assert (root / FILE).is_symlink()
    assert outside.read_bytes() == b"outside\n"


def test_file_that_appears_after_the_base_revision_is_a_conflict(
    manager: ConfigManager, root: Path, change_set: int
) -> None:
    mutation = _mutation(manager)
    assert mutation.base == FileRevision(ABSENT)
    (root / FILE).write_bytes(b"external\n")

    with pytest.raises(ConflictError, match="absent"):
        manager.write(mutation, change_set_id=change_set)

    assert (root / FILE).read_bytes() == b"external\n"


def test_a_change_made_while_rendering_is_caught_by_the_last_check_before_the_replace(
    manager: ConfigManager, root: Path, change_set: int, snapshots: ConfigSnapshotRepository
) -> None:
    (root / FILE).write_bytes(OLD)
    base, _ = manager.read(FILE)

    def render_and_race(_current: bytes) -> bytes:
        (root / FILE).write_bytes(b"external\n")
        return NEW

    mutation = FileMutation(FILE, base, render_and_race, lambda _content: None)
    with pytest.raises(ConflictError):
        manager.write(mutation, change_set_id=change_set)

    assert (root / FILE).read_bytes() == b"external\n"
    assert [path.name for path in root.iterdir()] == [FILE]
    assert snapshots.for_change_set(change_set) == []


def test_a_listed_secret_file_is_private_and_encrypted_even_when_the_mutation_says_otherwise(
    root: Path, snapshots: ConfigSnapshotRepository, keyring: KeyRing, change_set: int
) -> None:
    manager = ConfigManager(root, snapshots, keyring, allowed_files=[FILE], secret_files=[FILE])
    (root / FILE).write_bytes(OLD)
    (root / FILE).chmod(0o644)
    result = manager.write(_mutation(manager, secret=False), change_set_id=change_set)
    assert stat.S_IMODE((root / FILE).stat().st_mode) == SECRET_FILE_MODE
    assert snapshots.get(result.snapshot_id)["encrypted"] == 1
    with pytest.raises(PermissionPolicyError):
        manager.write(_mutation(manager, mode=0o644), change_set_id=change_set)


def test_new_file_is_created_with_a_revision(manager: ConfigManager, root: Path, change_set: int) -> None:
    result = manager.write(_mutation(manager), change_set_id=change_set)

    assert result.revision.state == REGULAR
    assert (root / FILE).read_bytes() == NEW


def test_secret_files_are_private_even_when_the_old_file_was_open(
    manager: ConfigManager, root: Path, change_set: int
) -> None:
    (root / FILE).write_bytes(OLD)
    (root / FILE).chmod(0o644)

    manager.write(_mutation(manager, secret=True), change_set_id=change_set)

    assert stat.S_IMODE((root / FILE).stat().st_mode) == SECRET_MODE


def test_other_files_keep_their_mode_and_new_ones_get_the_default(
    manager: ConfigManager, root: Path, change_set: int
) -> None:
    (root / FILE).write_bytes(OLD)
    (root / FILE).chmod(0o640)
    manager.write(_mutation(manager), change_set_id=change_set)
    assert stat.S_IMODE((root / FILE).stat().st_mode) == GROUP_READABLE_MODE

    quotas_base, _ = manager.read("dovecot-quotas.cf")
    manager.write(
        FileMutation("dovecot-quotas.cf", quotas_base, lambda _c: b"a@example.org:1G\n", lambda _c: None),
        change_set_id=change_set,
    )
    assert stat.S_IMODE((root / "dovecot-quotas.cf").stat().st_mode) == DEFAULT_MODE


def test_secret_file_with_a_group_readable_mode_is_refused(manager: ConfigManager, root: Path, change_set: int) -> None:
    (root / FILE).write_bytes(OLD)

    with pytest.raises(PermissionPolicyError):
        manager.write(_mutation(manager, secret=True, mode=0o640), change_set_id=change_set)

    assert (root / FILE).read_bytes() == OLD


@pytest.mark.parametrize("name", ["../escape", "sub/file", ".hidden", "not-managed.cf", ""])
def test_only_listed_plain_file_names_are_accepted(manager: ConfigManager, name: str) -> None:
    with pytest.raises(UnsafeTargetError):
        manager.read(name)
