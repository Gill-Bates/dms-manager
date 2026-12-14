#!/usr/bin/env python3
#
# tests/config/test_inplace_volume.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The managed files the executor installs: the manager stages, the executor writes, the live file is only read."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from app.adapters.formats.base import ConfigFormatError
from app.adapters.v17 import IN_PLACE_FILES, MANAGED_FILES, QUOTAS_FILE
from app.config import inplace
from app.config.inplace import InPlaceError, ProtectedFiles
from app.config.manager import ConfigManagerError, ConflictError, UnsafeTargetError
from app.config.volume import InstallError, ManagedInstaller, ManagedVolume, VolumeJournal
from app.executor_link import ExecutorLink, install_managed
from tests.executor_world import ExecutorWorld

OLD = "a@example.org:1G\n"
NEW = "a@example.org:2G\n"
ACCOUNTS = "postfix-accounts.cf"
OWNER = os.geteuid()
STICKY_DIR = stat.S_ISVTX | stat.S_IRWXU | stat.S_IRWXG | stat.S_IROTH | stat.S_IXOTH


@pytest.fixture
def world(tmp_path: Path) -> Iterator[ExecutorWorld]:
    world = ExecutorWorld(tmp_path / "world")
    world.paths.managed_dir.chmod(STICKY_DIR)
    (world.paths.managed_dir / QUOTAS_FILE).write_text(OLD)
    (world.paths.managed_dir / ACCOUNTS).write_text("")
    world.serve()
    yield world
    world.stop()


def _volume(
    world: ExecutorWorld,
    *,
    install: Callable[[str], Mapping[str, Any]] | None = None,
    link: ExecutorLink | None = None,
    journal: VolumeJournal | None = None,
    lock_timeout: float = 10.0,
) -> ManagedVolume:
    installer = ManagedInstaller.from_link(link or world.link, MANAGED_FILES)
    if install is not None:
        installer = ManagedInstaller(installer.names, installer.staging, install)
    volume = ManagedVolume(
        world.paths.managed_dir,
        MANAGED_FILES,
        lock_timeout=lock_timeout,
        journal=journal,
        in_place=ProtectedFiles(IN_PLACE_FILES, OWNER),
    )
    volume.install_through(installer)
    return volume


def _set(text: str) -> Callable[[str], str]:
    return lambda _old: text


def test_an_update_is_staged_and_installed_by_the_executor_and_the_manager_never_writes_the_live_file(
    world: ExecutorWorld,
) -> None:
    live = world.paths.managed_dir / QUOTAS_FILE
    inode = live.stat().st_ino
    seen: dict[str, str] = {}

    def spy(name: str) -> Mapping[str, Any]:
        seen["live"] = live.read_text()
        seen["staged"] = (world.paths.managed_staging / name).read_text()
        return install_managed(world.link, name)

    _volume(world, install=spy).update(QUOTAS_FILE, _set(NEW))

    assert seen == {"live": OLD, "staged": NEW}
    assert live.read_text() == NEW
    assert live.stat().st_ino == inode
    assert list(world.paths.managed_staging.iterdir()) == []
    assert not (world.paths.managed_dir / inplace.pending_name(QUOTAS_FILE)).exists()


def test_an_account_file_goes_through_the_executor_as_well(world: ExecutorWorld) -> None:
    calls: list[str] = []

    def spy(name: str) -> Mapping[str, Any]:
        calls.append(name)
        return install_managed(world.link, name)

    line = "a@example.org|{SHA512-CRYPT}$6$salt$hash\n"
    _volume(world, install=spy).update(ACCOUNTS, _set(line))

    assert calls == [ACCOUNTS]
    assert (world.paths.managed_dir / ACCOUNTS).read_text() == line


def test_a_refusal_of_the_executor_fails_the_update_with_its_line_message(world: ExecutorWorld) -> None:
    with pytest.raises(InstallError, match=rf"{ACCOUNTS}:2: control character"):
        _volume(world).update(ACCOUNTS, _set("a@example.org|{SHA512-CRYPT}$6$s$h\nb@example.org|x\x07y\n"))

    assert (world.paths.managed_dir / ACCOUNTS).read_text() == ""
    assert list(world.paths.managed_staging.iterdir()) == []


def test_an_unreachable_executor_fails_the_write_and_nothing_is_written_directly(
    world: ExecutorWorld, tmp_path: Path
) -> None:
    gone = ExecutorLink(run_dir=tmp_path / "no-run", data_dir=world.paths.data_dir, timeout=1.0)

    with pytest.raises(InstallError, match="not reachable"):
        _volume(world, link=gone).update(QUOTAS_FILE, _set(NEW))

    assert (world.paths.managed_dir / QUOTAS_FILE).read_text() == OLD
    assert list(world.paths.managed_staging.iterdir()) == []


def test_an_answer_that_does_not_confirm_the_content_is_a_failure(world: ExecutorWorld) -> None:
    def unconfirmed(name: str) -> Mapping[str, Any]:
        return {**install_managed(world.link, name), "sha256": "0" * 64}

    with pytest.raises(InstallError, match="did not confirm"):
        _volume(world, install=unconfirmed).update(QUOTAS_FILE, _set(NEW))


def test_a_volume_without_an_installer_refuses_to_write_the_protected_file(world: ExecutorWorld) -> None:
    volume = ManagedVolume(world.paths.managed_dir, MANAGED_FILES, in_place=ProtectedFiles(IN_PLACE_FILES, OWNER))

    with pytest.raises(InstallError, match="none is configured"):
        volume.update(QUOTAS_FILE, _set(NEW))

    assert (world.paths.managed_dir / QUOTAS_FILE).read_text() == OLD


def test_invalid_content_is_refused_before_anything_is_staged(world: ExecutorWorld) -> None:
    volume = _volume(world)
    with pytest.raises(InPlaceError, match="NUL"):
        volume.update(QUOTAS_FILE, _set("a\x00b\n"))
    with pytest.raises(ConfigFormatError):
        volume.update(QUOTAS_FILE, _set("no-colon-here\n"))

    assert (world.paths.managed_dir / QUOTAS_FILE).read_text() == OLD
    assert list(world.paths.managed_staging.iterdir()) == []


def test_a_foreign_change_is_not_overwritten_and_nothing_is_staged(world: ExecutorWorld) -> None:
    live = world.paths.managed_dir / QUOTAS_FILE
    volume = _volume(world)
    volume.update(QUOTAS_FILE, _set(NEW))
    live.write_text("foreign@example.org:1G\n")

    with pytest.raises(ConflictError):
        volume.update(QUOTAS_FILE, _set(OLD))

    assert live.read_text() == "foreign@example.org:1G\n"
    assert list(world.paths.managed_staging.iterdir()) == []


def test_a_symbolic_link_in_place_of_the_quota_file_is_neither_followed_nor_installed_over(
    world: ExecutorWorld, tmp_path: Path
) -> None:
    victim = tmp_path / "victim"
    victim.write_text("keep\n")
    live = world.paths.managed_dir / QUOTAS_FILE
    live.unlink()
    live.symlink_to(victim)

    with pytest.raises(UnsafeTargetError):
        _volume(world).update(QUOTAS_FILE, _set(NEW))

    assert victim.read_text() == "keep\n"
    assert live.is_symlink()


def test_a_missing_quota_file_is_not_created(world: ExecutorWorld) -> None:
    (world.paths.managed_dir / QUOTAS_FILE).unlink()

    with pytest.raises(InPlaceError, match="image bootstrap"):
        _volume(world).update(QUOTAS_FILE, _set(NEW))

    assert not (world.paths.managed_dir / QUOTAS_FILE).exists()


def test_a_protected_file_is_never_removed_or_restored_by_the_manager(world: ExecutorWorld) -> None:
    with pytest.raises(UnsafeTargetError, match="protected file"):
        _volume(world).remove(QUOTAS_FILE)


def test_concurrent_updates_serialize_and_lose_nothing(world: ExecutorWorld) -> None:
    volume = _volume(world, lock_timeout=30.0)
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
    lines = (world.paths.managed_dir / QUOTAS_FILE).read_text().splitlines()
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
