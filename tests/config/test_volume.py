#!/usr/bin/env python3
#
# tests/config/test_volume.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""ManagedVolume: lock, ledger and compare-and-swap as the gate proved them."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import os
import stat
from pathlib import Path

import pytest

from app.adapters.registry import REAL_ADAPTERS
from app.adapters.v17.start_set import PROFILE_FIXED_VARIABLES, START_VALUE_DIR, WIZARD_FIXED_VARIABLES
from app.config import volume as volume_module
from app.config.manager import ConflictError, UnsafeTargetError
from app.config.volume import (
    ABSENT_HASH,
    EXECUTOR_INSTALLED,
    LOCK_NAME,
    ExternalChangeError,
    InstallError,
    LockTimeoutError,
    ManagedVolume,
    SnapshotScopeError,
)
from app.config.volume_journal import ConfigSnapshotJournal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import ChangeSetRepository, ConfigSnapshotRepository
from app.security.crypto import KeyRing, MissingKeyError
from tests.fake_installer import attached

NAME = "postfix-accounts.cf"
PLAIN = "plain-managed.cf"


def _volume(root: Path, **options: float) -> ManagedVolume:
    return attached(ManagedVolume(root, [NAME, PLAIN, "dovecot-quotas.cf"], **options), root)


def test_a_missing_file_is_created_and_then_updated(tmp_path: Path) -> None:
    volume = _volume(tmp_path)
    volume.update(NAME, lambda text: text + "a\n")
    volume.update(NAME, lambda text: text + "b\n")
    assert (tmp_path / NAME).read_text() == "a\nb\n"
    assert [p.name for p in tmp_path.iterdir() if p.name != LOCK_NAME] == [NAME]


def test_a_foreign_write_before_the_swap_aborts_and_keeps_the_foreign_content(tmp_path: Path) -> None:
    (tmp_path / PLAIN).write_text("a\n")
    volume = _volume(tmp_path)
    volume.update(PLAIN, lambda text: text + "b\n")

    def racing(_text: str) -> str:
        (tmp_path / PLAIN).write_text("foreign\n")
        return _text + "c\n"

    with pytest.raises(ConflictError):
        volume.update(PLAIN, racing)
    assert (tmp_path / PLAIN).read_text() == "foreign\n"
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
        (tmp_path / PLAIN).write_text("foreign\n")
        return "mine\n"

    with pytest.raises(ConflictError):
        volume.update(PLAIN, racing)
    assert (tmp_path / PLAIN).read_text() == "foreign\n"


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
    return attached(ManagedVolume(root, [NAME, PLAIN, "dovecot-quotas.cf"], journal=journal), root)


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
    volume = attached(
        ManagedVolume(root, [NAME], journal=ConfigSnapshotJournal(snapshots, secret_files=[NAME], keyring=None)), root
    )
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
        (root / PLAIN).write_text("foreign\n")
        return "mine\n"

    with volume.change_set(change_set), pytest.raises(ConflictError):
        volume.update(PLAIN, racing)
    assert snapshots.latest_for_file(PLAIN) is not None
    assert snapshots.latest_for_file(PLAIN + "@after") is None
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


START = "start/RSPAMD_LEARN"


def _start_volume(root: Path, **options: object) -> ManagedVolume:
    return attached(ManagedVolume(root, [NAME, PLAIN, START], **options), root)  # type: ignore[arg-type]


def _start_dir(root: Path, mode: int = 0o755) -> Path:
    directory = root / "start"
    directory.mkdir()
    directory.chmod(mode)
    return directory


def test_a_start_file_is_written_below_an_existing_directory_and_the_directory_is_never_created(
    tmp_path: Path,
) -> None:
    volume = _start_volume(tmp_path)
    assert volume.read_optional(START) is None
    with pytest.raises(UnsafeTargetError):
        volume.update(START, lambda _text: "1")
    assert not (tmp_path / "start").exists()
    directory = _start_dir(tmp_path)
    volume.update(START, lambda _text: "1")
    assert volume.read_optional(START) == "1"
    assert [p.name for p in directory.iterdir()] == ["RSPAMD_LEARN"]
    assert START not in volume.files


@pytest.mark.parametrize(("before", "after"), [(0o600, 0o600), (0o640, 0o640), (0o644, 0o644), (0o400, 0o400)])
def test_an_atomic_replace_keeps_a_restrictive_mode(tmp_path: Path, before: int, after: int) -> None:
    _start_dir(tmp_path)
    target = tmp_path / START
    target.write_text("old")
    target.chmod(before)
    volume = _start_volume(tmp_path)
    volume.update(START, lambda _text: "new")
    assert target.read_text() == "new"
    assert stat.S_IMODE(target.stat().st_mode) == after


@pytest.mark.parametrize(
    "case", ["linked-directory", "file-as-directory", "group-writable-directory", "fifo", "writable-file", "directory"]
)
def test_an_unsafe_start_path_is_refused_without_a_change(tmp_path: Path, case: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    if case == "linked-directory":
        (tmp_path / "start").symlink_to(outside)
    elif case == "file-as-directory":
        (tmp_path / "start").write_text("not a directory")
    else:
        directory = _start_dir(tmp_path, 0o775 if case == "group-writable-directory" else 0o755)
        if case == "fifo":
            os.mkfifo(directory / "RSPAMD_LEARN")
        elif case == "directory":
            (directory / "RSPAMD_LEARN").mkdir()
        elif case == "writable-file":
            (directory / "RSPAMD_LEARN").write_text("0")
            (directory / "RSPAMD_LEARN").chmod(0o666)
    volume = _start_volume(tmp_path)
    with pytest.raises(UnsafeTargetError):
        volume.update(START, lambda _text: "1")
    with pytest.raises(UnsafeTargetError):
        if case == "group-writable-directory":
            volume.update(START, str)
        else:
            volume.read_optional(START)
    assert not list(outside.iterdir())


def test_one_lock_covers_a_batch_of_updates_and_removals(tmp_path: Path) -> None:
    _start_dir(tmp_path)
    volume = _start_volume(tmp_path, lock_timeout=0.2)
    with volume.lock():
        volume.update(START, lambda _text: "1")
        volume.update(NAME, lambda _text: "a\n")
        assert volume.remove(START) is True
        assert volume.remove(START) is False
    assert not (tmp_path / START).exists()
    assert not list((tmp_path / "start").iterdir())
    with (tmp_path / LOCK_NAME).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(LockTimeoutError), volume.lock():
            pass


def test_a_removal_of_a_changed_file_keeps_the_foreign_content(tmp_path: Path) -> None:
    _start_dir(tmp_path)
    volume = _start_volume(tmp_path)
    volume.update(START, lambda _text: "1")
    (tmp_path / START).write_text("foreign")
    (tmp_path / START).chmod(0o644)
    with pytest.raises(ConflictError):
        volume.remove(START)
    assert (tmp_path / START).read_text() == "foreign"
    assert not list((tmp_path / "start").glob(".mgr-*"))


def test_a_removal_that_moves_foreign_content_aside_puts_it_back_or_keeps_it_reserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _start_dir(tmp_path)
    target = directory / "RSPAMD_LEARN"
    volume = _start_volume(tmp_path)
    moves = []
    real = volume_module.renameat2

    def racing(old_fd: int, old: str, new_fd: int, new: str, flags: int) -> None:
        if flags == volume_module.RENAME_NOREPLACE:
            moves.append(new)
            # A foreign writer replaces the file just before the move aside; for the put-back it takes the name.
            if len(moves) == 1:
                target.write_text("foreign")
            elif taken:
                target.write_text("someone else")
        real(old_fd, old, new_fd, new, flags)

    monkeypatch.setattr(volume_module, "renameat2", racing)
    taken = False
    volume.update(START, lambda _text: "1")
    with pytest.raises(ConflictError):
        volume.remove(START)
    assert target.read_text() == "foreign"
    assert not list(directory.glob(".mgr-*"))
    moves.clear()
    taken = True
    target.write_text("1")
    target.chmod(0o644)
    volume = _start_volume(tmp_path)
    volume.update(START, lambda _text: "1")
    with pytest.raises(ConflictError, match="stays in"):
        volume.remove(START)
    assert target.read_text() == "someone else"
    assert [p.read_text() for p in directory.glob(".mgr-*.rm")] == ["foreign"]


def test_a_removal_is_journaled_and_restore_brings_the_file_back_with_a_compare_and_swap(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    _start_dir(root)
    journal = ConfigSnapshotJournal(snapshots, secret_files=[NAME], keyring=keyring)
    volume = _start_volume(root, journal=journal)
    (root / START).write_text("1")
    (root / START).chmod(0o644)
    with volume.change_set(change_set):
        assert volume.remove(START) is True
    assert snapshots.latest_for_file(START + "@after")["content_sha256"] == ABSENT_HASH  # type: ignore[index]
    assert volume.restore(change_set, [START]) == [START]
    assert (root / START).read_text() == "1"
    assert volume.restore(change_set, [START]) == []
    assert volume.external_changes() == []


def test_restore_removes_a_file_that_was_absent_and_leaves_changed_content_alone(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    _start_dir(root)
    volume = _start_volume(root, journal=ConfigSnapshotJournal(snapshots, secret_files=[PLAIN], keyring=keyring))
    with volume.change_set(change_set):
        volume.update(START, lambda _text: "1")
        volume.update(PLAIN, lambda _text: "a|{SHA512-CRYPT}$6$x$y\n")
    (root / START).write_text("foreign")
    (root / START).chmod(0o644)
    with pytest.raises(ConflictError):
        volume.restore(change_set, [START])
    assert (root / START).read_text() == "foreign"
    (root / START).write_text("1")
    (root / START).chmod(0o644)
    assert volume.restore(change_set, [START, PLAIN]) == [START, PLAIN]
    assert not (root / START).exists()
    assert not (root / PLAIN).exists()
    assert volume.external_changes() == []


@pytest.mark.parametrize("operation", ["read_optional", "update", "remove"])
def test_a_symbolic_link_as_start_value_file_is_refused_and_its_target_stays(tmp_path: Path, operation: str) -> None:
    directory = _start_dir(tmp_path)
    secret = tmp_path / "secret"
    secret.write_text("keep")
    (directory / "RSPAMD_LEARN").symlink_to(secret)
    volume = _start_volume(tmp_path)
    arguments = (START, str) if operation == "update" else (START,)
    with pytest.raises(UnsafeTargetError):
        getattr(volume, operation)(*arguments)
    assert secret.read_text() == "keep"
    assert (directory / "RSPAMD_LEARN").is_symlink()


def test_only_a_managed_start_variable_is_reachable_below_start(tmp_path: Path) -> None:
    spec = REAL_ADAPTERS["17.0.0"]
    directory = _start_dir(tmp_path)
    volume = ManagedVolume(tmp_path, [NAME, *spec.start_files])
    refused = [
        "user-patches.sh",
        "start/NOT_A_VARIABLE",
        *(f"{START_VALUE_DIR}/{name}" for name in sorted(WIZARD_FIXED_VARIABLES | PROFILE_FIXED_VARIABLES)),
    ]
    for name in refused:
        assert name not in spec.start_files
        with pytest.raises(UnsafeTargetError):
            volume.read_optional(name)
        with pytest.raises(UnsafeTargetError):
            volume.update(name, str)
        with pytest.raises(UnsafeTargetError):
            volume.remove(name)
    assert list(directory.iterdir()) == []
    volume.update(spec.start_files[0], lambda _text: "1")
    assert volume.read_optional(spec.start_files[0]) == "1"


def test_an_external_change_of_a_start_value_file_stops_update_and_removal_without_overwriting(
    journaled: tuple[Path, ConfigSnapshotRepository, int], keyring: KeyRing
) -> None:
    root, snapshots, change_set = journaled
    _start_dir(root)
    journal = ConfigSnapshotJournal(snapshots, secret_files=[NAME], keyring=keyring)
    first = _start_volume(root, journal=journal)
    with first.change_set(change_set):
        first.update(START, lambda _text: "1")
    (root / START).write_text("0")
    (root / START).chmod(0o644)
    restarted = _start_volume(root, journal=journal)
    with restarted.change_set(change_set):
        with pytest.raises(ExternalChangeError):
            restarted.update(START, lambda _text: "1")
        with pytest.raises(ExternalChangeError):
            restarted.remove(START)
    assert (root / START).read_text() == "0"
    assert not list((root / "start").glob(".mgr-*"))


def test_a_failed_replacement_keeps_the_old_content_and_mode_and_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / PLAIN
    target.write_text("old\n")
    target.chmod(0o600)
    volume = _start_volume(tmp_path)

    def failing(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "rename failed")

    monkeypatch.setattr(volume_module, "renameat2", failing)
    with pytest.raises(OSError, match="rename failed"):
        volume.update(PLAIN, lambda _text: "new\n")
    assert target.read_text() == "old\n"
    assert stat.S_IMODE(target.stat().st_mode) == volume_module.PRIVATE_FILE_MODE
    assert sorted(path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")) == []


@pytest.mark.parametrize("name", sorted(EXECUTOR_INSTALLED))
def test_a_managed_file_is_never_written_without_an_installer(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_text("old\n")
    volume = ManagedVolume(tmp_path, [name])
    with pytest.raises(InstallError):
        volume.update(name, lambda text: text + "new\n")
    with pytest.raises(UnsafeTargetError):
        volume.remove(name)
    assert (tmp_path / name).read_text() == "old\n"
    assert {path.name for path in tmp_path.iterdir()} <= {name, LOCK_NAME}


def test_a_staged_file_is_not_readable_by_group_or_others(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    installer = volume_module.ManagedInstaller(frozenset({"postfix-accounts.cf"}), staging, lambda _name: {})
    staged = installer.stage("postfix-accounts.cf", b"user@example.org|{SHA512-CRYPT}x\n")
    assert stat.S_IMODE(staged.stat().st_mode) & (stat.S_IRWXG | stat.S_IRWXO) == 0
