#!/usr/bin/env python3
#
# tests/config/test_inplace_volume.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The protected quota file: in-place write (not atomic), symlink and owner checks, crash recovery."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from app.adapters import registry
from app.adapters.formats.base import ConfigFormatError
from app.adapters.v17 import IN_PLACE_FILES, QUOTAS_FILE
from app.config import inplace
from app.config.inplace import InPlaceError, InPlaceRecoveryError, PendingWrite, ProtectedFiles
from app.config.manager import ConfigManagerError, ConflictError, UnsafeTargetError
from app.config.volume import ManagedVolume, VolumeJournal

OLD = "a@example.org:1G\n"
NEW = "a@example.org:2G\n"
OWNER = os.geteuid()
STALLED_CALL = 2
STICKY_DIR = stat.S_ISVTX | stat.S_IRWXU | stat.S_IRWXG | stat.S_IROTH | stat.S_IXOTH


def _volume(root: Path, *, lock_timeout: float = 10.0, journal: VolumeJournal | None = None) -> ManagedVolume:
    root.mkdir(exist_ok=True)
    root.chmod(STICKY_DIR)
    (root / QUOTAS_FILE).write_text(OLD)
    return _reopen(root, lock_timeout=lock_timeout, journal=journal)


def _reopen(root: Path, *, lock_timeout: float = 10.0, journal: VolumeJournal | None = None) -> ManagedVolume:
    """A volume object on an existing directory, as a restarted manager process builds it."""
    protected = ProtectedFiles(IN_PLACE_FILES, OWNER)
    return ManagedVolume(
        root, [QUOTAS_FILE, "postfix-accounts.cf"], lock_timeout=lock_timeout, journal=journal, in_place=protected
    )


class _Journal:
    """In-memory journal: the last-known hash only moves when record_after succeeds."""

    def __init__(self) -> None:
        self.after: dict[str, str] = {}
        self.fail_after = False

    def last_known(self, name: str) -> str | None:
        return self.after.get(name)

    def last_change_set(self, name: str) -> int | None:
        return 1 if name in self.after else None

    def record_before(self, _change_set_id: int, _name: str, _content: bytes | None) -> None:
        """The previous content is not needed here."""

    def record_after(self, _change_set_id: int, name: str, digest: str) -> None:
        if self.fail_after:
            raise OSError(5, "journal unavailable")
        self.after[name] = digest


def _set(text: str) -> Callable[[str], str]:
    return lambda _old: text


def test_an_update_rewrites_the_same_inode_and_leaves_no_pending_record(tmp_path: Path) -> None:
    volume = _volume(tmp_path / "m")
    path = tmp_path / "m" / QUOTAS_FILE
    inode = path.stat().st_ino
    volume.update(QUOTAS_FILE, _set(NEW))
    assert path.read_text() == NEW
    assert path.stat().st_ino == inode
    assert not (tmp_path / "m" / inplace.pending_name(QUOTAS_FILE)).exists()


def test_a_shrinking_update_cuts_the_old_tail(tmp_path: Path) -> None:
    volume = _volume(tmp_path / "m")
    volume.update(QUOTAS_FILE, _set("b@example.org:1M\n"))
    assert (tmp_path / "m" / QUOTAS_FILE).read_text() == "b@example.org:1M\n"


def test_other_managed_files_keep_the_atomic_replace(tmp_path: Path) -> None:
    volume = _volume(tmp_path / "m")
    path = tmp_path / "m" / "postfix-accounts.cf"
    path.write_text("x\n")
    inode = path.stat().st_ino
    volume.update("postfix-accounts.cf", _set("y\n"))
    assert path.read_text() == "y\n"
    assert path.stat().st_ino != inode


def test_short_writes_are_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    volume = _volume(tmp_path / "m")
    real = os.pwrite
    monkeypatch.setattr(inplace.os, "pwrite", lambda fd, data, offset: real(fd, bytes(data)[:3], offset))
    volume.update(QUOTAS_FILE, _set("long-address@example.org:10G\n"))
    assert (tmp_path / "m" / QUOTAS_FILE).read_text() == "long-address@example.org:10G\n"


def test_a_write_that_makes_no_progress_fails_and_restores_the_old_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume = _volume(tmp_path / "m")
    calls = {"count": 0}
    real = os.pwrite

    def failing(fd: int, data: memoryview, offset: int) -> int:
        calls["count"] += 1
        if calls["count"] == 1:
            return real(fd, bytes(data)[:4], offset)
        return 0 if calls["count"] == STALLED_CALL else real(fd, data, offset)

    monkeypatch.setattr(inplace.os, "pwrite", failing)
    with pytest.raises(OSError, match="no progress"):
        volume.update(QUOTAS_FILE, _set(NEW + NEW))
    monkeypatch.undo()
    assert (tmp_path / "m" / QUOTAS_FILE).read_text() == OLD
    assert not (tmp_path / "m" / inplace.pending_name(QUOTAS_FILE)).exists()


def test_when_the_rollback_fails_too_the_record_stays_and_recovery_completes_the_torn_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    pending = root / inplace.pending_name(QUOTAS_FILE)

    def torn_then_failing(descriptor: int, data: bytes) -> None:
        if not pending.exists() or (root / QUOTAS_FILE).read_text() != OLD:
            raise OSError(5, "I/O error")
        os.pwrite(descriptor, data[-4:], len(data) - 4)
        raise OSError(5, "I/O error")

    monkeypatch.setattr(inplace, "write_all", torn_then_failing)
    with pytest.raises(OSError, match="I/O error"):
        volume.update(QUOTAS_FILE, _set(NEW))
    monkeypatch.undo()
    assert pending.exists()
    assert (root / QUOTAS_FILE).read_text() != OLD
    assert volume.recover_in_place() == [QUOTAS_FILE]
    assert (root / QUOTAS_FILE).read_text() == NEW
    assert not pending.exists()


def test_a_missing_layout_refuses_quota_writes_and_changes_nothing(tmp_path: Path) -> None:
    for label, mode in (
        ("not sticky", STICKY_DIR & ~stat.S_ISVTX),
        ("world-writable", STICKY_DIR | stat.S_IWOTH),
    ):
        root = tmp_path / label.replace(" ", "-")
        volume = _volume(root)
        root.chmod(mode)
        assert volume.layout_problem() is not None, label
        with pytest.raises(UnsafeTargetError, match="dms-prepare"):
            volume.update(QUOTAS_FILE, _set(NEW))
        assert (root / QUOTAS_FILE).read_text() == OLD
        assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()
    root = tmp_path / "foreign-owner"
    _volume(root)
    wrong_owner = ManagedVolume(root, [QUOTAS_FILE], in_place=ProtectedFiles(IN_PLACE_FILES, OWNER + 1))
    assert "owned by uid" in (wrong_owner.layout_problem() or "")


def test_the_protection_is_off_only_when_the_operator_says_so() -> None:
    spec = registry.REAL_ADAPTERS["17.0.0"]
    assert registry.protected_files({}, spec).validators == IN_PLACE_FILES
    assert registry.protected_files({registry.PROTECTION_ENV: "off"}, spec).validators == {}


def test_a_fifo_in_place_of_the_record_neither_hangs_nor_is_followed(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    os.mkfifo(root / inplace.pending_name(QUOTAS_FILE))
    assert volume.recover_in_place() == []
    with pytest.raises(InPlaceRecoveryError, match="plain record"):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert (root / QUOTAS_FILE).read_text() == OLD


def test_a_large_non_ascii_record_survives_and_orphaned_temporary_records_are_removed(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    content = "a@example.org:1G\n" + "# " + "é" * 500_000 + "\n"
    record = PendingWrite(QUOTAS_FILE, None, inplace.digest(OLD.encode()), inplace.digest(content.encode()), content)
    inplace.store_pending(root, record)
    (root / f".{QUOTAS_FILE}.deadbeef.pending-tmp").write_text("junk")
    assert volume.recover_in_place() == [QUOTAS_FILE]
    assert (root / QUOTAS_FILE).read_text() == OLD
    assert not list(root.glob("*.pending-tmp"))


def test_a_crash_after_the_record_with_a_torn_file_is_completed_on_start(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    record = PendingWrite(QUOTAS_FILE, None, inplace.digest(OLD.encode()), inplace.digest(NEW.encode()), NEW)
    inplace.store_pending(root, record)
    (root / QUOTAS_FILE).write_text("a@exam")  # the process died in the middle of the write
    assert volume.recover_in_place() == [QUOTAS_FILE]
    assert (root / QUOTAS_FILE).read_text() == NEW
    assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()


def test_a_crash_before_the_file_was_touched_discards_the_record(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    record = PendingWrite(QUOTAS_FILE, None, inplace.digest(OLD.encode()), inplace.digest(NEW.encode()), NEW)
    inplace.store_pending(root, record)
    assert volume.recover_in_place() == [QUOTAS_FILE]
    assert (root / QUOTAS_FILE).read_text() == OLD
    assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()


def test_the_next_update_recovers_first(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    record = PendingWrite(QUOTAS_FILE, None, inplace.digest(OLD.encode()), inplace.digest(NEW.encode()), NEW)
    inplace.store_pending(root, record)
    (root / QUOTAS_FILE).write_text("torn")
    volume.update(QUOTAS_FILE, lambda text: text + "b@example.org:1G\n")
    assert (root / QUOTAS_FILE).read_text() == NEW + "b@example.org:1G\n"


def _failing_remove_pending(_root: Path, _name: str) -> None:
    raise OSError(5, "interrupted before the record was removed")


@pytest.mark.parametrize("boundary", ["journal-entry", "pending-record-removal"])
def test_an_interruption_at_a_commit_boundary_is_completed_after_a_restart_and_blocks_no_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    root = tmp_path / "m"
    journal = _Journal()
    volume = _volume(root, journal=journal)
    with volume.change_set(1):
        volume.update(QUOTAS_FILE, _set(NEW))
    third = "a@example.org:3G\n"
    if boundary == "journal-entry":
        journal.fail_after = True
    else:
        monkeypatch.setattr(inplace, "remove_pending", _failing_remove_pending)
    with volume.change_set(2), pytest.raises(OSError, match=r"unavailable|interrupted"):
        volume.update(QUOTAS_FILE, _set(third))
    monkeypatch.undo()
    journal.fail_after = False
    assert (root / QUOTAS_FILE).read_text() == third
    restarted = _reopen(root, journal=journal)
    assert restarted.recover_in_place() == [QUOTAS_FILE]
    assert journal.after[QUOTAS_FILE] == inplace.digest(third.encode())
    assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()
    with restarted.change_set(3):
        restarted.update(QUOTAS_FILE, _set(NEW))
    assert (root / QUOTAS_FILE).read_text() == NEW


def test_a_roll_forward_validates_the_record_content_again(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    invalid = "no-colon-here\n"
    record = PendingWrite(QUOTAS_FILE, None, inplace.digest(OLD.encode()), inplace.digest(invalid.encode()), invalid)
    inplace.store_pending(root, record)
    (root / QUOTAS_FILE).write_text("torn")
    assert volume.recover_in_place() == []
    with pytest.raises(InPlaceRecoveryError, match="restore the file"):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert (root / QUOTAS_FILE).read_text() == "torn"
    assert (root / inplace.pending_name(QUOTAS_FILE)).exists()


def test_an_unusable_record_is_reported_and_refuses_writes_without_changing_the_file(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    (root / inplace.pending_name(QUOTAS_FILE)).write_text("{not json")
    (root / QUOTAS_FILE).write_text("torn")
    assert volume.recover_in_place() == []
    with pytest.raises(InPlaceRecoveryError, match="restore the file"):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert (root / QUOTAS_FILE).read_text() == "torn"


def test_a_record_with_a_wrong_content_hash_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    record = PendingWrite(QUOTAS_FILE, None, "x", inplace.digest(b"other"), NEW)
    inplace.store_pending(root, record)
    with pytest.raises(InPlaceRecoveryError):
        volume.update(QUOTAS_FILE, _set(NEW))


def test_a_symbolic_link_in_place_of_the_file_is_not_followed_or_written(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    victim = tmp_path / "victim"
    victim.write_text("keep\n")
    (root / QUOTAS_FILE).unlink()
    (root / QUOTAS_FILE).symlink_to(victim)
    with pytest.raises(UnsafeTargetError):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert victim.read_text() == "keep\n"
    assert (root / QUOTAS_FILE).is_symlink()


def test_a_dangling_link_is_not_created_through(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    (root / QUOTAS_FILE).unlink()
    (root / QUOTAS_FILE).symlink_to(tmp_path / "created")
    with pytest.raises(UnsafeTargetError):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert not (tmp_path / "created").exists()


def test_a_missing_file_is_not_created_by_the_manager(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    (root / QUOTAS_FILE).unlink()
    with pytest.raises(InPlaceError, match="dms-prepare"):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert not (root / QUOTAS_FILE).exists()


def test_a_wrong_owner_a_hard_link_and_a_world_writable_file_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    wrong_owner = ManagedVolume(root, [QUOTAS_FILE], in_place=ProtectedFiles(IN_PLACE_FILES, OWNER + 1))
    with pytest.raises(UnsafeTargetError, match="owned by uid"):
        wrong_owner.update(QUOTAS_FILE, _set(NEW))
    assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()
    os.link(root / QUOTAS_FILE, tmp_path / "alias")
    with pytest.raises(UnsafeTargetError, match="hard-linked"):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()
    (tmp_path / "alias").unlink()
    (root / QUOTAS_FILE).chmod(0o666)
    with pytest.raises(UnsafeTargetError, match="writable by everyone"):
        volume.update(QUOTAS_FILE, _set(NEW))
    assert (root / QUOTAS_FILE).read_text() == OLD


def test_invalid_content_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    with pytest.raises(InPlaceError, match="NUL"):
        volume.update(QUOTAS_FILE, _set("a\x00b\n"))
    with pytest.raises(ConfigFormatError):
        volume.update(QUOTAS_FILE, _set("no-colon-here\n"))
    assert (root / QUOTAS_FILE).read_text() == OLD
    assert not (root / inplace.pending_name(QUOTAS_FILE)).exists()


def test_a_foreign_change_is_not_overwritten(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root)
    volume.update(QUOTAS_FILE, _set(NEW))
    (root / QUOTAS_FILE).write_text("foreign@example.org:1G\n")
    with pytest.raises(ConflictError):
        volume.update(QUOTAS_FILE, _set(OLD))
    assert (root / QUOTAS_FILE).read_text() == "foreign@example.org:1G\n"


def test_concurrent_updates_serialize_and_lose_nothing(tmp_path: Path) -> None:
    root = tmp_path / "m"
    volume = _volume(root, lock_timeout=30.0)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            volume.update(QUOTAS_FILE, lambda text, n=index: text + f"user{n}@example.org:1G\n")
        except (OSError, ConfigManagerError) as error:
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(number,)) for number in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    lines = (root / QUOTAS_FILE).read_text().splitlines()
    assert len(lines) == 1 + 12
    assert {f"user{n}@example.org:1G" for n in range(12)} <= set(lines)


def _as_manager(operation: Callable[[], object]) -> bool:
    """Run ``operation`` as uid/gid 10001 in a forked child; True when it succeeded."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.setgroups([])
            os.setgid(10001)
            os.setuid(10001)
            operation()
            code = 0
        except OSError:
            code = 1
        finally:
            os._exit(code)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root to become the manager user")
def test_the_unprivileged_manager_can_write_but_not_remove_rename_or_replace_the_file() -> None:
    # pytest's own base directory is private to its user, so the manager uid needs a directory of its own.
    base = Path(tempfile.mkdtemp(prefix="inplace-"))
    try:
        _check_manager_permissions(base)
    finally:
        shutil.rmtree(base)


def _check_manager_permissions(base: Path) -> None:
    base.chmod(stat.S_IRWXU | stat.S_IXOTH)
    root = base / "m"
    root.mkdir()
    gid = 10001
    os.chown(root, 0, gid)
    root.chmod(stat.S_ISVTX | stat.S_IRWXU | stat.S_IRWXG | stat.S_IROTH | stat.S_IXOTH)
    path = root / QUOTAS_FILE
    path.write_text(OLD)
    os.chown(path, 0, gid)
    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH)
    other = root / "own.tmp"
    other.write_text("x")
    os.chown(other, 10001, 10001)

    def write() -> None:
        descriptor = os.open(path, os.O_WRONLY)
        os.pwrite(descriptor, b"x", 0)

    def own_rename() -> None:
        (root / "mine").write_text("y")
        (root / "mine").replace(root / "mine2")

    assert _as_manager(write)
    assert _as_manager(own_rename)
    assert not _as_manager(path.unlink)
    assert not _as_manager(lambda: other.replace(path))
    assert not _as_manager(lambda: path.rename(root / "moved"))
    assert not _as_manager(lambda: (path.unlink(), path.symlink_to(base / "x")))
    assert not _as_manager(lambda: path.chmod(stat.S_IRUSR))
    assert not _as_manager(lambda: os.chown(path, 10001, 10001))
    assert stat.S_ISREG(path.lstat().st_mode)
    assert path.stat().st_uid == 0
    assert path.read_text().startswith("x")


def test_a_refusal_during_the_write_and_the_rollback_surfaces_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "m"
    volume = _volume(root)

    def refused(*_args: object) -> None:
        message = "not the protected file"
        raise UnsafeTargetError(message)

    monkeypatch.setattr(inplace, "rewrite", refused)
    with pytest.raises(UnsafeTargetError, match="not the protected file"):
        volume.update(QUOTAS_FILE, _set(NEW))
    monkeypatch.undo()
    assert (root / QUOTAS_FILE).read_text() == OLD
