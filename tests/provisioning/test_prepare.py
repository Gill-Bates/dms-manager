#!/usr/bin/env python3
#
# tests/provisioning/test_prepare.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The prepare step hands the manager directories to the manager user (Requirements 4.4, 34.6, 52)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.provisioning import prepare as prepare_module
from app.provisioning.__main__ import EXIT_OK, EXIT_STORAGE, main
from app.provisioning.keys import installation_is_new
from app.provisioning.prepare import (
    DEFAULT_OWNED_DIRS,
    MANAGED_DIR_MODE,
    MANAGER_GID,
    MANAGER_UID,
    OWNED_DIRS_ENV,
    PRIVATE_DIR_MODE,
    owned_directories,
    prepare,
)
from app.provisioning.service import StorageError

OTHER_UID = os.getuid() + 1
OTHER_GID = os.getgid() + 1


@pytest.fixture
def chowns(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int, int]]:
    """Record every ownership change as (inode path or name, uid, gid); an unprivileged test user cannot chown."""
    calls: list[tuple[str, int, int]] = []
    monkeypatch.setattr(prepare_module, "_chown_path", lambda path, uid, gid: calls.append((path, uid, gid)))
    monkeypatch.setattr(prepare_module, "_chown_at", lambda _fd, name, uid, gid: calls.append((name, uid, gid)))
    return calls


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def test_default_directories_are_the_three_manager_paths() -> None:
    assert [str(path) for path in owned_directories({})] == list(DEFAULT_OWNED_DIRS)
    assert [str(path) for path in owned_directories({OWNED_DIRS_ENV: "/a:/b"})] == ["/a", "/b"]


def test_missing_directory_is_created_private_and_given_to_the_manager(
    tmp_path: Path, chowns: list[tuple[str, int, int]]
) -> None:
    target = tmp_path / "var" / "lib" / "dms-manager"
    report = prepare([target], uid=OTHER_UID, gid=OTHER_GID)
    assert report.created == [target]
    assert target.is_dir()
    assert mode_of(target) == PRIVATE_DIR_MODE
    assert [(uid, gid) for _, uid, gid in chowns] == [(OTHER_UID, OTHER_GID)]


def test_wrong_owner_and_mode_of_an_existing_directory_are_fixed(
    tmp_path: Path, chowns: list[tuple[str, int, int]]
) -> None:
    target = tmp_path / "data"
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    report = prepare([target], uid=OTHER_UID, gid=OTHER_GID)
    assert report.changed == [target]
    assert mode_of(target) == PRIVATE_DIR_MODE
    assert chowns[-1][1:] == (OTHER_UID, OTHER_GID)


def test_the_managed_directory_is_sticky_group_writable_and_root_owned_in_production(tmp_path: Path) -> None:
    assert prepare_module.DIR_MODES["/srv/dms-managed"] == MANAGED_DIR_MODE
    assert MANAGED_DIR_MODE & stat.S_ISVTX
    assert not MANAGED_DIR_MODE & stat.S_IWOTH
    assert "/srv/dms-managed" in prepare_module.ROOT_OWNED_DIRS
    managed = tmp_path / "managed"
    managed.mkdir()
    prepare_module.DIR_MODES[str(managed)] = MANAGED_DIR_MODE
    try:
        prepare([managed], uid=os.getuid(), gid=os.getgid())
    finally:
        del prepare_module.DIR_MODES[str(managed)]
    assert mode_of(managed) == MANAGED_DIR_MODE


def test_existing_files_with_the_wrong_owner_are_fixed_but_only_directly_inside(
    tmp_path: Path, chowns: list[tuple[str, int, int]]
) -> None:
    target = tmp_path / "data"
    target.mkdir()
    (target / "manager.sqlite").write_bytes(b"db")
    (target / "nested").mkdir()
    (target / "nested" / "foreign.txt").write_bytes(b"x")
    report = prepare([target], uid=OTHER_UID, gid=OTHER_GID)
    assert [path.name for path in report.fixed_files] == ["manager.sqlite"]
    assert [path.name for path in report.skipped] == ["nested"]
    assert ("manager.sqlite", OTHER_UID, OTHER_GID) in chowns
    assert all(name != "foreign.txt" for name, _, _ in chowns)


def test_symlinks_and_hard_links_inside_are_never_followed(tmp_path: Path, chowns: list[tuple[str, int, int]]) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    target = tmp_path / "data"
    target.mkdir()
    (target / "link").symlink_to(outside)
    os.link(outside, target / "hard")
    report = prepare([target], uid=OTHER_UID, gid=OTHER_GID)
    assert report.fixed_files == []
    assert {path.name for path in report.skipped} == {"link", "hard"}
    assert all(name.startswith("/proc/self/fd/") for name, _, _ in chowns)


def test_a_symlinked_root_directory_is_refused(tmp_path: Path, chowns: list[tuple[str, int, int]]) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "data"
    link.symlink_to(real)
    with pytest.raises(StorageError, match="symbolic link or not a directory"):
        prepare([link], uid=OTHER_UID, gid=OTHER_GID)
    assert chowns == []
    assert mode_of(real) == stat.S_IMODE(real.stat().st_mode)


def test_a_regular_file_in_place_of_the_directory_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "data"
    target.write_bytes(b"x")
    with pytest.raises(StorageError, match="not a directory"):
        prepare([target])


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    target = tmp_path / "data"
    uid, gid = os.getuid(), os.getgid()
    first = prepare([target], uid=uid, gid=gid)
    (target / "manager.sqlite").write_bytes(b"db")
    before = (target / "manager.sqlite").stat()
    second = prepare([target], uid=uid, gid=gid)
    assert first.created == [target]
    assert second.created == second.changed == second.fixed_files == []
    assert (target / "manager.sqlite").stat() == before


def test_an_already_prepared_directory_is_not_even_opened_for_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Root holds no CAP_DAC_OVERRIDE in the job, so it must not enter a directory the manager already owns.
    target = tmp_path / "data"
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    monkeypatch.setattr(prepare_module, "_fix_entries", lambda *_: pytest.fail("entered a prepared directory"))
    assert prepare([target], uid=os.getuid(), gid=os.getgid()).changed == []


@pytest.mark.parametrize("name", ["dms-config", "dms-tls", "dms-bootstrap-secrets"])
def test_protected_volumes_are_never_prepared(tmp_path: Path, name: str, chowns: list[tuple[str, int, int]]) -> None:
    protected = tmp_path / name
    protected.mkdir()
    for candidate in (protected, protected / "inner", tmp_path):
        with pytest.raises(StorageError, match="never touches"):
            prepare([candidate], protected=[protected])
    assert chowns == []


def test_relative_paths_are_refused() -> None:
    with pytest.raises(StorageError, match="absolute"):
        prepare([Path("data")])


def test_permission_errors_name_the_path_and_the_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "data"
    target.mkdir()

    def deny(*_: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(prepare_module, "_chown_path", deny)
    with pytest.raises(StorageError, match=r"cannot prepare .*data: Operation not permitted; run the dms-prepare"):
        prepare([target], uid=OTHER_UID, gid=OTHER_GID)


def test_the_command_exits_with_storage_code_and_leaves_protected_volumes_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "dms-config"
    config.mkdir()
    (config / "postfix-accounts.cf").write_bytes(b"x")
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(config))
    monkeypatch.setenv(OWNED_DIRS_ENV, str(config))
    assert main(["prepare"]) == EXIT_STORAGE
    monkeypatch.setenv(OWNED_DIRS_ENV, str(tmp_path / "data"))
    monkeypatch.setattr(prepare_module, "MANAGER_UID", os.getuid())
    monkeypatch.setattr(prepare_module, "MANAGER_GID", os.getgid())
    assert main(["prepare"]) == EXIT_OK
    assert (tmp_path / "data").is_dir()
    assert (config / "postfix-accounts.cf").read_bytes() == b"x"
    assert not (config / "postfix-accounts.cf").is_symlink()


def test_the_manager_uid_matches_the_dockerfile() -> None:
    dockerfile = (Path(__file__).resolve().parents[2] / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert f"--gid {MANAGER_GID} dmsmanager" in dockerfile
    assert f"--uid {MANAGER_UID} --gid {MANAGER_GID}" in dockerfile
    assert f"USER {MANAGER_UID}:{MANAGER_GID}" in dockerfile


QUOTA_FILE_NAME = prepare_module.QUOTA_FILE_NAME


def test_the_quota_file_is_created_empty_with_the_protected_owner_and_mode(tmp_path: Path) -> None:
    assert prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid()) == "created"
    info = (tmp_path / QUOTA_FILE_NAME).lstat()
    assert info.st_size == 0
    assert stat.S_IMODE(info.st_mode) == prepare_module.QUOTA_FILE_MODE
    assert (info.st_uid, info.st_gid) == (os.getuid(), os.getgid())


def test_a_correct_quota_file_is_verified_and_a_second_run_changes_nothing(tmp_path: Path) -> None:
    prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid())
    path = tmp_path / QUOTA_FILE_NAME
    path.write_text("a@example.org:1G\n")
    before = path.stat()
    assert prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid()) == "verified"
    assert path.read_text() == "a@example.org:1G\n"
    assert path.stat().st_mtime_ns == before.st_mtime_ns


def test_a_wrong_mode_is_corrected_without_touching_the_content(tmp_path: Path) -> None:
    path = tmp_path / QUOTA_FILE_NAME
    path.write_text("a@example.org:1G\n")
    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IWOTH | stat.S_IROTH)
    assert prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid()) == "fixed"
    assert stat.S_IMODE(path.stat().st_mode) == prepare_module.QUOTA_FILE_MODE
    assert path.read_text() == "a@example.org:1G\n"


def test_a_link_in_place_of_the_quota_file_is_refused_and_not_replaced(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    (tmp_path / QUOTA_FILE_NAME).symlink_to(target)
    with pytest.raises(StorageError, match="not replaced"):
        prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid())
    assert (tmp_path / QUOTA_FILE_NAME).is_symlink()
    assert not target.exists()


def test_a_hard_linked_or_non_regular_quota_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / QUOTA_FILE_NAME
    path.write_text("x")
    os.link(path, tmp_path / "alias")
    with pytest.raises(StorageError, match="not replaced"):
        prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid())
    (tmp_path / "alias").unlink()
    path.unlink()
    path.mkdir()
    with pytest.raises(StorageError, match="not replaced"):
        prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid())


def test_the_empty_prepared_quota_file_does_not_make_an_installation_look_used(tmp_path: Path) -> None:
    prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid())
    assert installation_is_new([tmp_path])
    (tmp_path / QUOTA_FILE_NAME).write_text("a@example.org:1G\n")
    assert not installation_is_new([tmp_path])
    (tmp_path / QUOTA_FILE_NAME).write_text("")
    (tmp_path / "other").write_text("")
    assert not installation_is_new([tmp_path])


def test_a_root_owned_directory_leaves_the_managers_files_inside_with_the_manager(
    tmp_path: Path, chowns: list[tuple[str, int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    managed = tmp_path / "managed"
    managed.mkdir()
    for name in ("postfix-accounts.cf", ".manager.lock", QUOTA_FILE_NAME):
        (managed / name).write_text("x")
    monkeypatch.setattr(prepare_module, "ROOT_OWNED_DIRS", frozenset({str(managed)}))
    monkeypatch.setitem(prepare_module.DIR_MODES, str(managed), MANAGED_DIR_MODE)
    prepare([managed], uid=OTHER_UID, gid=OTHER_GID)
    inside = {name: uid for name, uid, _ in chowns if not name.startswith("/proc/self/fd/")}
    assert inside == {"postfix-accounts.cf": OTHER_UID, ".manager.lock": OTHER_UID}
    assert [uid for name, uid, _ in chowns if name.startswith("/proc/self/fd/")] == [0]


def test_the_hard_link_refusal_names_the_other_name_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / QUOTA_FILE_NAME
    path.write_text("x")
    os.link(path, tmp_path / "alias")
    with pytest.raises(StorageError, match="hard link"):
        prepare_module.protect_quota_file(tmp_path, uid=os.getuid(), gid=os.getgid())
