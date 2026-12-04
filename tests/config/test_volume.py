#!/usr/bin/env python3
#
# tests/config/test_volume.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""ManagedVolume: lock, ledger and compare-and-swap as the gate proved them."""

from __future__ import annotations

import fcntl
import hashlib
from pathlib import Path

import pytest

from app.config.manager import ConflictError, UnsafeTargetError
from app.config.volume import (
    ABSENT_HASH,
    LOCK_NAME,
    ExternalChangeError,
    LockTimeoutError,
    ManagedVolume,
    SnapshotScopeError,
)
from app.config.volume_journal import ConfigSnapshotJournal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ConfigSnapshotRepository
from app.security.crypto import KeyRing, MissingKeyError

NAME = "postfix-accounts.cf"


def _volume(root: Path, **options: float) -> ManagedVolume:
    return ManagedVolume(root, [NAME, "dovecot-quotas.cf"], **options)


def test_a_missing_file_is_created_and_then_updated(tmp_path: Path) -> None:
    volume = _volume(tmp_path)
    volume.update(NAME, lambda text: text + "a\n")
    volume.update(NAME, lambda text: text + "b\n")
    assert (tmp_path / NAME).read_text() == "a\nb\n"
    assert [p.name for p in tmp_path.iterdir() if p.name != LOCK_NAME] == [NAME]


def test_a_foreign_write_before_the_swap_aborts_and_keeps_the_foreign_content(tmp_path: Path) -> None:
    (tmp_path / NAME).write_text("a\n")
    volume = _volume(tmp_path)
    volume.update(NAME, lambda text: text + "b\n")

    def racing(_text: str) -> str:
        (tmp_path / NAME).write_text("foreign\n")
        return _text + "c\n"

    with pytest.raises(ConflictError):
        volume.update(NAME, racing)
    assert (tmp_path / NAME).read_text() == "foreign\n"
    assert not list(tmp_path.glob(".mgr-*"))


def test_an_edit_between_two_updates_is_noticed_by_the_ledger(tmp_path: Path) -> None:
    volume = _volume(tmp_path)
    volume.update(NAME, lambda text: text + "a\n")
    (tmp_path / NAME).write_text("a\nadmin\n")
    with pytest.raises(ConflictError):
        volume.update(NAME, lambda text: text + "b\n")
    assert (tmp_path / NAME).read_text() == "a\nadmin\n"


def test_a_file_created_by_a_foreign_writer_during_creation_is_not_overwritten(tmp_path: Path) -> None:
    volume = _volume(tmp_path)

    def racing(_text: str) -> str:
        (tmp_path / NAME).write_text("foreign\n")
        return "mine\n"

    with pytest.raises(ConflictError):
        volume.update(NAME, racing)
    assert (tmp_path / NAME).read_text() == "foreign\n"


def test_a_symbolic_link_is_not_followed(tmp_path: Path) -> None:
    target = tmp_path / "outside"
    target.write_text("secret\n")
    (tmp_path / NAME).symlink_to(target)
    with pytest.raises(UnsafeTargetError):
        _volume(tmp_path).read(NAME)


def test_a_name_outside_the_managed_set_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UnsafeTargetError):
        _volume(tmp_path).update("user-patches.sh", lambda text: text)


def test_a_held_lock_ends_the_update_after_the_timeout_without_a_change(tmp_path: Path) -> None:
    volume = _volume(tmp_path, lock_timeout=0.2)
    with (tmp_path / LOCK_NAME).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(LockTimeoutError):
            volume.update(NAME, lambda _text: "x\n")
    assert not (tmp_path / NAME).exists()


def test_the_fingerprint_changes_with_any_managed_file(tmp_path: Path) -> None:
    volume = _volume(tmp_path)
    first = volume.fingerprint()
    (tmp_path / "dovecot-quotas.cf").write_text("a@b.c:1B\n")
    assert volume.fingerprint() != first


@pytest.fixture
def journaled(tmp_path: Path, database: Database) -> tuple[Path, ConfigSnapshotRepository, int]:
    return tmp_path, ConfigSnapshotRepository(database), ChangeSetRepository(database).create("op", None)


def _journaled_volume(root: Path, snapshots: ConfigSnapshotRepository, keyring: KeyRing) -> ManagedVolume:
    journal = ConfigSnapshotJournal(snapshots, secret_files=[NAME], keyring=keyring)
    return ManagedVolume(root, [NAME, "dovecot-quotas.cf"], journal=journal)


def test_a_journaled_write_snapshots_the_previous_content_encrypted_for_a_secret_file(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    (root / NAME).write_text("a|{SHA512-CRYPT}$6$x$y\n")
    volume = _journaled_volume(root, snapshots, keyring)
    with volume.change_set(change_set):
        volume.update(NAME, lambda text: text + "b\n")
    stored = snapshots.for_change_set(change_set)
    before = next(row for row in stored if row["file"] == NAME)
    assert before["encrypted"] == 1
    assert b"SHA512-CRYPT" not in bytes(before["content_before"])
    assert snapshots.latest_for_file(NAME + "@after") is not None


def test_a_new_process_refuses_to_adopt_content_changed_since_the_last_manager_write(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    first = _journaled_volume(root, snapshots, keyring)
    with first.change_set(change_set):
        first.update(NAME, lambda text: text + "a\n")
    (root / NAME).write_text("a\nforeign\n")
    restarted = _journaled_volume(root, snapshots, keyring)
    with restarted.change_set(change_set), pytest.raises(ExternalChangeError):
        restarted.update(NAME, lambda text: text + "b\n")
    assert (root / NAME).read_text() == "a\nforeign\n"


def test_an_unchanged_file_is_updated_by_a_new_process_and_an_accepted_change_becomes_the_baseline(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    first = _journaled_volume(root, snapshots, keyring)
    with first.change_set(change_set):
        first.update(NAME, lambda text: text + "a\n")
    second = _journaled_volume(root, snapshots, keyring)
    with second.change_set(change_set):
        second.update(NAME, lambda text: text + "b\n")
    (root / NAME).write_text("changed\n")
    third = _journaled_volume(root, snapshots, keyring)
    with third.change_set(change_set):
        with pytest.raises(ExternalChangeError):
            third.update(NAME, lambda text: text)
        third.accept_external_change(NAME)
        third.update(NAME, lambda text: text + "c\n")
    assert (root / NAME).read_text() == "changed\nc\n"
    assert _journaled_volume(root, snapshots, keyring).fingerprint() == third.fingerprint()


def test_a_journaled_volume_is_not_written_outside_a_change_set(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, _change_set = journaled
    volume = _journaled_volume(root, snapshots, keyring)
    with pytest.raises(SnapshotScopeError):
        volume.update(NAME, lambda text: text + "a\n")
    assert not (root / NAME).exists()


def test_a_secret_file_is_not_written_when_no_key_can_encrypt_its_snapshot(
    journaled: tuple[Path, ConfigSnapshotRepository, int],
) -> None:
    root, snapshots, change_set = journaled
    volume = ManagedVolume(root, [NAME], journal=ConfigSnapshotJournal(snapshots, secret_files=[NAME], keyring=None))
    with volume.change_set(change_set), pytest.raises(MissingKeyError):
        volume.update(NAME, lambda text: text + "a\n")
    assert not (root / NAME).exists()


def test_a_file_changed_after_the_last_manager_write_is_listed_until_the_decision_adopts_it(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    first = _journaled_volume(root, snapshots, keyring)
    with first.change_set(change_set):
        first.update(NAME, lambda text: text + "a\n")
    assert first.external_changes() == []
    (root / NAME).write_text("a\nforeign\n")
    restarted = _journaled_volume(root, snapshots, keyring)
    assert [change.name for change in restarted.external_changes()] == [NAME]
    assert restarted.accept_external_changes([NAME]) == [NAME]
    assert restarted.external_changes() == []
    assert _journaled_volume(root, snapshots, keyring).external_changes() == []
    with restarted.change_set(change_set):
        restarted.update(NAME, lambda text: text + "b\n")
    assert (root / NAME).read_text() == "a\nforeign\nb\n"


def test_a_missing_file_is_journaled_as_absent_and_an_empty_file_is_not(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    (root / "dovecot-quotas.cf").write_bytes(b"")
    volume = _journaled_volume(root, snapshots, keyring)
    with volume.change_set(change_set):
        volume.update(NAME, lambda text: text + "a\n")
        volume.update("dovecot-quotas.cf", lambda text: text + "q\n")
    before = {row["file"]: row for row in snapshots.for_change_set(change_set)}
    assert before[NAME]["content_sha256"] == ABSENT_HASH
    assert before["dovecot-quotas.cf"]["content_sha256"] == hashlib.sha256(b"").hexdigest()


def test_a_failed_creation_leaves_its_before_row_but_no_baseline(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    volume = _journaled_volume(root, snapshots, keyring)

    def racing(_text: str) -> str:
        (root / NAME).write_text("foreign\n")
        return "mine\n"

    with volume.change_set(change_set), pytest.raises(ConflictError):
        volume.update(NAME, racing)
    assert snapshots.latest_for_file(NAME) is not None
    assert snapshots.latest_for_file(NAME + "@after") is None
    assert _journaled_volume(root, snapshots, keyring).external_changes() == []


def test_a_removed_file_is_a_recorded_baseline_that_an_operator_can_adopt(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    first = _journaled_volume(root, snapshots, keyring)
    with first.change_set(change_set):
        first.update(NAME, lambda text: text + "a\n")
    (root / NAME).unlink()
    restarted = _journaled_volume(root, snapshots, keyring)
    assert [(change.name, change.found) for change in restarted.external_changes()] == [(NAME, ABSENT_HASH)]
    assert restarted.accept_external_changes([NAME]) == [NAME]
    latest = snapshots.latest_for_file(NAME + "@after")
    assert latest is not None
    assert latest["content_sha256"] == ABSENT_HASH
    again = _journaled_volume(root, snapshots, keyring)
    assert again.external_changes() == []
    (root / NAME).write_text("foreign\n")
    assert [change.recorded for change in again.external_changes()] == [ABSENT_HASH]
    with again.change_set(change_set), pytest.raises(ExternalChangeError):
        again.update(NAME, lambda text: text + "b\n")
