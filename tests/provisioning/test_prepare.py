#!/usr/bin/env python3
#
# tests/provisioning/test_prepare.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The prepare step hands the manager directories to the manager user (Requirements 4.4, 34.6, 52)."""

from __future__ import annotations

import errno
import os
import stat
import struct
from pathlib import Path

import pytest

from app.adapters.v17.start_set import DMS_MANAGED_MOUNT
from app.provisioning import master as master_module
from app.provisioning import prepare as prepare_module
from app.provisioning.__main__ import EXIT_OK, EXIT_STORAGE, main
from app.provisioning.keys import installation_is_new
from app.provisioning.prepare import (
    DEFAULT_OWNED_DIRS,
    LOG_ACCESS_ACL,
    LOG_ACCESS_FOREIGN_OWNER,
    LOG_ACCESS_NOT_MOUNTED,
    LOG_ACCESS_SETGID,
    LOG_ACCESS_UNSUPPORTED,
    MANAGED_DIR_MODE,
    MANAGER_GID,
    MANAGER_UID,
    OWNED_DIRS_ENV,
    PRIVATE_DIR_MODE,
    grant_log_access,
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


def test_the_managed_directory_is_sticky_group_writable_and_root_owned_in_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert prepare_module.DIR_MODES[DMS_MANAGED_MOUNT] == MANAGED_DIR_MODE
    assert MANAGED_DIR_MODE & stat.S_ISVTX
    assert not MANAGED_DIR_MODE & stat.S_IWOTH
    assert DMS_MANAGED_MOUNT in prepare_module.ROOT_OWNED_DIRS
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setitem(prepare_module.DIR_MODES, str(managed), MANAGED_DIR_MODE)
    prepare([managed], uid=os.getuid(), gid=os.getgid())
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
    mode_before = mode_of(real)
    with pytest.raises(StorageError, match="symbolic link or not a directory"):
        prepare([link], uid=OTHER_UID, gid=OTHER_GID)
    assert chowns == []
    assert mode_of(real) == mode_before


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
    for candidate in (protected, protected / "inner", protected / "managed" / "inner", tmp_path):
        with pytest.raises(StorageError, match="never touches"):
            prepare([candidate], protected=[protected])
    assert chowns == []


def test_the_managed_mount_inside_the_config_root_is_prepared_and_the_root_is_not(tmp_path: Path) -> None:
    config = tmp_path / "dms-config"
    (config / "operator").mkdir(parents=True)
    before = [(path.stat().st_mode, path.stat().st_uid) for path in (config, config / "operator")]
    report = prepare([config / "managed"], protected=[config], uid=os.getuid(), gid=os.getgid())
    assert report.created == [config / "managed"]
    assert [(path.stat().st_mode, path.stat().st_uid) for path in (config, config / "operator")] == before


def test_relative_paths_are_refused() -> None:
    with pytest.raises(StorageError, match="absolute"):
        prepare([Path("data")])


def test_permission_errors_name_the_path_and_the_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "data"
    target.mkdir()

    def deny(*_: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(prepare_module, "_chown_path", deny)
    with pytest.raises(
        StorageError, match=r"cannot prepare .*data: Operation not permitted; the image bootstrap needs"
    ):
        prepare([target], uid=OTHER_UID, gid=OTHER_GID)


def test_the_command_exits_with_storage_code_and_leaves_protected_volumes_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "dms-config"
    config.mkdir()
    (config / "postfix-accounts.cf").write_bytes(b"x")
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(config))
    monkeypatch.setenv(OWNED_DIRS_ENV, str(config))
    assert main(["bootstrap"]) == EXIT_STORAGE
    monkeypatch.setenv(OWNED_DIRS_ENV, str(tmp_path / "data"))
    monkeypatch.setattr(prepare_module, "MANAGER_UID", os.getuid())
    monkeypatch.setattr(prepare_module, "MANAGER_GID", os.getgid())
    assert main(["bootstrap"]) == EXIT_OK
    assert (tmp_path / "data").is_dir()
    assert (config / "postfix-accounts.cf").read_bytes() == b"x"
    assert not (config / "postfix-accounts.cf").is_symlink()


def test_the_manager_uid_matches_the_dockerfile() -> None:
    dockerfile = (Path(__file__).resolve().parents[2] / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert f"--gid {MANAGER_GID} dmsmanager" in dockerfile
    assert f"--uid {MANAGER_UID} --gid {MANAGER_GID}" in dockerfile
    # Root is PID 1 for DMS; the manager drops to its UID in the launch wrapper, not through USER.
    launcher = Path(__file__).resolve().parents[2] / "docker" / "image" / "wrappers" / "manager-launch"
    assert f"--reuid={MANAGER_UID} --regid={MANAGER_GID}" in launcher.read_text(encoding="utf-8")
    assert "\nUSER " not in dockerfile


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


ACL_ACCESS = "system.posix_acl_access"
ACL_DEFAULT = "system.posix_acl_default"
READ_ONLY, READ_SEARCH = 4, 5
FOREIGN_UID = 12345
ACL_USER = 2


def acl_entries(path: Path, attribute: str = ACL_ACCESS) -> dict[tuple[int, int], int]:
    """(tag, id) to permission bits of an ACL attribute; empty when the inode has no extended ACL."""
    try:
        raw = os.getxattr(path, attribute)
    except OSError:
        return {}
    return {
        (tag, qualifier): perm
        for tag, perm, qualifier in (struct.unpack_from("<HHI", raw, offset) for offset in range(4, len(raw), 8))
    }


def make_acl(base_mode: int, uid: int, permission: int) -> bytes:
    """A valid access ACL for a file of ``base_mode`` with one named-user entry (kernel binary format, version 2)."""
    undefined = 0xFFFFFFFF
    group = (base_mode >> 3) & 7
    entries = [
        (1, (base_mode >> 6) & 7, undefined),
        (ACL_USER, permission, uid),
        (4, group, undefined),
        (0x10, group | permission, undefined),
        (0x20, base_mode & 7, undefined),
    ]
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)


def user_perm(path: Path, attribute: str = ACL_ACCESS, uid: int = MANAGER_UID) -> int | None:
    return acl_entries(path, attribute).get((ACL_USER, uid))


@pytest.fixture
def log_directory(tmp_path: Path) -> Path:
    directory = tmp_path / "logs"
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    try:
        os.setxattr(directory, ACL_DEFAULT, make_acl(0o755, FOREIGN_UID, READ_ONLY))
    except OSError as error:
        pytest.skip(f"the test filesystem has no POSIX ACLs: {error}")
    os.removexattr(directory, ACL_DEFAULT)
    return directory


def test_the_manager_gets_read_access_by_acl_on_the_directory_its_default_and_existing_files(
    log_directory: Path, chowns: list[tuple[str, int, int]]
) -> None:
    mail_log = log_directory / "mail.log"
    mail_log.write_text("line\n")
    mail_log.chmod(0o640)
    result = grant_log_access(log_directory, uid=MANAGER_UID)
    assert result.state == LOG_ACCESS_ACL
    assert user_perm(log_directory) == READ_SEARCH
    assert user_perm(log_directory, ACL_DEFAULT) == READ_ONLY
    assert user_perm(mail_log) == READ_ONLY
    # Owner, mode bits for others and content of the DMS file stay as they were.
    assert stat.S_IMODE(mail_log.stat().st_mode) & 0o007 == 0
    assert mail_log.read_text() == "line\n"
    assert chowns == []
    later = log_directory / "mail.log.1"
    later.write_text("x")
    assert user_perm(later) == READ_ONLY


def test_a_second_run_changes_nothing_and_keeps_other_entries(
    log_directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (log_directory / "mail.log").write_text("x")
    os.setxattr(log_directory, ACL_ACCESS, make_acl(0o755, FOREIGN_UID, READ_ONLY))
    grant_log_access(log_directory, uid=MANAGER_UID)
    assert user_perm(log_directory, uid=FOREIGN_UID) == READ_ONLY
    writes: list[str] = []
    monkeypatch.setattr(os, "setxattr", lambda _path, attribute, _value: writes.append(attribute))
    result = grant_log_access(log_directory, uid=MANAGER_UID)
    assert result.state == LOG_ACCESS_ACL
    assert "already set" in result.detail
    assert writes == []


def test_nothing_beyond_read_is_ever_granted_to_the_manager(log_directory: Path) -> None:
    plain = log_directory / "plain.log"
    plain.write_text("x")
    plain.chmod(0o600)
    os.setxattr(plain, ACL_ACCESS, make_acl(0o600, MANAGER_UID, 7))
    grant_log_access(log_directory, uid=MANAGER_UID)
    assert user_perm(plain) == READ_ONLY
    assert user_perm(log_directory) & 0o2 == 0
    assert user_perm(log_directory, ACL_DEFAULT) & 0o2 == 0


def test_a_hard_linked_file_is_left_alone_and_named(log_directory: Path) -> None:
    original = log_directory / "mail.log"
    original.write_text("x")
    (log_directory / "second-name.log").hardlink_to(original)
    result = grant_log_access(log_directory, uid=MANAGER_UID)
    assert result.state == LOG_ACCESS_ACL
    assert "mail.log" in result.detail
    assert user_perm(original) is None


def test_a_filesystem_without_acls_falls_back_to_a_setgid_directory_in_the_manager_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    directory.chmod(0o750)
    order: list[str] = []
    monkeypatch.setattr(
        prepare_module, "_chmod_path", lambda path, mode: (order.append("chmod"), Path(path).chmod(mode))
    )
    monkeypatch.setattr(os, "getxattr", lambda *_args: (_ for _ in ()).throw(OSError(errno.EOPNOTSUPP, "no ACLs")))
    result = grant_log_access(directory, uid=MANAGER_UID, gid=os.getgid())
    assert result.state == LOG_ACCESS_SETGID
    assert stat.S_IMODE(directory.stat().st_mode) == 0o2750 | 0o050
    assert order == ["chmod"]


def test_the_setgid_group_is_set_after_the_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    order: list[str] = []
    monkeypatch.setattr(os, "getxattr", lambda *_args: (_ for _ in ()).throw(OSError(errno.EOPNOTSUPP, "no ACLs")))
    monkeypatch.setattr(prepare_module, "_chmod_path", lambda *_args: order.append("chmod"))
    monkeypatch.setattr(prepare_module, "_chown_path", lambda _path, uid, gid: order.append(f"chown {uid} {gid}"))
    result = grant_log_access(directory, uid=MANAGER_UID, gid=OTHER_GID)
    assert order == ["chmod", f"chown -1 {OTHER_GID}"]
    assert result.state == LOG_ACCESS_UNSUPPORTED
    assert "did not take effect" in result.detail


@pytest.mark.parametrize("code", [errno.EPERM, errno.EINVAL])
def test_an_acl_call_that_fails_for_another_reason_is_reported_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    monkeypatch.setattr(os, "getxattr", lambda *_args: (_ for _ in ()).throw(OSError(code, "refused")))
    result = grant_log_access(directory, uid=MANAGER_UID)
    assert result.state == LOG_ACCESS_UNSUPPORTED
    assert "refused" in result.detail


def test_a_directory_of_another_owner_is_not_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    monkeypatch.setattr(prepare_module, "_effective_uid", lambda: os.getuid() + 1)
    monkeypatch.setattr(prepare_module, "_holds_fowner", lambda: False)
    monkeypatch.setattr(os, "setxattr", lambda *_args: pytest.fail("the ACL of a foreign directory was written"))
    assert grant_log_access(directory, uid=MANAGER_UID).state == LOG_ACCESS_FOREIGN_OWNER


def test_a_directory_of_another_owner_is_granted_when_the_job_holds_cap_fowner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    monkeypatch.setattr(prepare_module, "_effective_uid", lambda: os.getuid() + 1)
    monkeypatch.setattr(prepare_module, "_holds_fowner", lambda: True)
    assert grant_log_access(directory, uid=MANAGER_UID).state != LOG_ACCESS_FOREIGN_OWNER


def test_cap_fowner_is_read_from_the_effective_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    status = tmp_path / "status"
    monkeypatch.setattr(prepare_module, "Path", lambda _name: status)
    for effective, expected in (("0000000000000008", True), ("00000000000000f7", False)):
        status.write_text(f"Name:\tx\nCapEff:\t{effective}\n")
        assert vars(prepare_module)["_holds_fowner"]() is expected
    status.unlink()
    assert vars(prepare_module)["_holds_fowner"]() is False


def test_a_missing_log_mount_and_a_symlink_are_states_not_errors(tmp_path: Path) -> None:
    assert grant_log_access(tmp_path / "absent", uid=MANAGER_UID).state == LOG_ACCESS_NOT_MOUNTED
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    assert grant_log_access(tmp_path / "link", uid=MANAGER_UID).state == LOG_ACCESS_UNSUPPORTED
    assert acl_entries(real) == {}


def test_the_command_logs_the_log_access_state_and_never_fails_on_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "dms-config").mkdir()
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(tmp_path / "dms-config"))
    monkeypatch.setenv(OWNED_DIRS_ENV, str(tmp_path / "data"))
    monkeypatch.setenv("DMS_MANAGER_LOG_ACCESS_DIR", str(tmp_path / "absent-logs"))
    monkeypatch.setattr(prepare_module, "MANAGER_UID", os.getuid())
    monkeypatch.setattr(prepare_module, "MANAGER_GID", os.getgid())
    with caplog.at_level("INFO", logger="dms-provisioning"):
        assert main(["bootstrap"]) == EXIT_OK
    assert "mail log access for the manager: not-mounted" in caplog.text


def test_bootstrap_provisions_every_root_step_and_survives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    managed = tmp_path / "managed"
    secrets = tmp_path / "secrets"
    config = tmp_path / "dms-config"
    config.mkdir()
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(config))
    monkeypatch.setenv("DMS_MANAGER_DMS_MANAGED_DIR", str(managed))
    monkeypatch.setenv("DMS_MANAGER_SECRETS_DIR", str(secrets))
    monkeypatch.setenv("DMS_MANAGER_LOG_ACCESS_DIR", str(tmp_path / "absent-logs"))
    monkeypatch.setenv(OWNED_DIRS_ENV, os.pathsep.join([str(tmp_path / "data"), str(managed)]))
    assert main(["bootstrap"]) == EXIT_OK
    first = {path.name: path.read_bytes() for path in secrets.iterdir()}
    assert {"session-key", "backup-key", "quota-master.json"} <= set(first)
    assert (managed / "dovecot-quotas.cf").is_file()
    assert main(["bootstrap"]) == EXIT_OK
    assert {path.name: path.read_bytes() for path in secrets.iterdir()} == first


def test_the_bootstrap_creates_the_postfix_files_empty_with_the_protected_owner_and_mode(tmp_path: Path) -> None:
    created = prepare_module.precreate_postfix_files(tmp_path, uid=os.getuid(), gid=os.getgid())
    assert created == list(prepare_module.POSTFIX_MANAGED_FILES)
    assert len(created) == len(prepare_module.POSTFIX_MANAGED_FILES)
    for name in created:
        info = (tmp_path / name).lstat()
        assert info.st_size == 0
        assert stat.S_IMODE(info.st_mode) == prepare_module.POSTFIX_FILE_MODE
        assert (info.st_uid, info.st_gid) == (os.getuid(), os.getgid())


def test_an_existing_postfix_file_is_left_untouched(tmp_path: Path) -> None:
    path = tmp_path / prepare_module.POSTFIX_MANAGED_FILES[0]
    path.write_text("a@example.org|{SHA512-CRYPT}x\n")
    path.chmod(prepare_module.QUOTA_FILE_MODE)
    created = prepare_module.precreate_postfix_files(tmp_path, uid=os.getuid(), gid=os.getgid())
    assert path.name not in created
    assert path.read_text() == "a@example.org|{SHA512-CRYPT}x\n"
    assert stat.S_IMODE(path.stat().st_mode) == prepare_module.QUOTA_FILE_MODE


def test_a_link_in_place_of_a_postfix_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    (tmp_path / prepare_module.POSTFIX_MANAGED_FILES[1]).symlink_to(target)
    with pytest.raises(StorageError, match="not replaced"):
        prepare_module.precreate_postfix_files(tmp_path, uid=os.getuid(), gid=os.getgid())
    assert not target.exists()


def test_the_empty_prepared_postfix_files_do_not_make_an_installation_look_used(tmp_path: Path) -> None:
    prepare_module.precreate_postfix_files(tmp_path, uid=os.getuid(), gid=os.getgid())
    assert installation_is_new([tmp_path])
    (tmp_path / prepare_module.POSTFIX_MANAGED_FILES[0]).write_text("a@example.org|x\n")
    assert not installation_is_new([tmp_path])


def _credential(secrets: Path) -> str:
    secrets.mkdir()
    material = master_module.build_master()
    master_module.store_secret(secrets, material, uid=os.getuid(), gid=os.getgid())
    return material.password


def test_the_masters_file_is_written_from_the_credential_as_the_protected_owner_and_kept(tmp_path: Path) -> None:
    password = _credential(tmp_path / "secrets")
    managed = tmp_path / "managed"
    managed.mkdir()
    owner = {"uid": os.getuid(), "gid": os.getgid()}
    assert prepare_module.install_masters_file(managed, tmp_path / "secrets", **owner) == "created"
    path = managed / master_module.MASTERS_FILE
    info = path.lstat()
    assert (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid) == (0o640, os.getuid(), os.getgid())
    assert master_module.verify_masters_file(path.read_bytes(), password)
    content = path.read_bytes()
    assert prepare_module.install_masters_file(managed, tmp_path / "secrets", **owner) == "verified"
    assert path.read_bytes() == content
    assert [item.name for item in managed.iterdir()] == [master_module.MASTERS_FILE]


def test_without_a_credential_no_masters_file_is_written(tmp_path: Path) -> None:
    (tmp_path / "secrets").mkdir()
    managed = tmp_path / "managed"
    managed.mkdir()
    assert prepare_module.install_masters_file(managed, tmp_path / "secrets") == "skipped"
    assert list(managed.iterdir()) == []


@pytest.mark.parametrize("damage", ["mode", "content", "link"])
def test_an_unusable_existing_masters_file_is_a_startup_error_and_stays_unchanged(tmp_path: Path, damage: str) -> None:
    _credential(tmp_path / "secrets")
    managed = tmp_path / "managed"
    managed.mkdir()
    path = managed / master_module.MASTERS_FILE
    if damage == "link":
        path.symlink_to(tmp_path / "elsewhere")
    else:
        path.write_bytes(master_module.build_master().masters_file if damage == "content" else b"")
        path.chmod(0o644 if damage == "mode" else 0o640)
    if damage == "mode":
        path.write_bytes(
            master_module.build_master(master_module.read_credential(tmp_path / "secrets")[1]).masters_file
        )
    before = path.read_bytes() if damage != "link" else None
    owner = {"uid": os.getuid(), "gid": os.getgid()}
    with pytest.raises(StorageError, match=r"unusable.*Remove it"):
        prepare_module.install_masters_file(managed, tmp_path / "secrets", **owner)
    assert (path.read_bytes() if damage != "link" else None) == before


def test_the_bootstrap_masters_file_does_not_make_an_installation_look_used(tmp_path: Path) -> None:
    _credential(tmp_path / "secrets")
    managed = tmp_path / "managed"
    managed.mkdir()
    prepare_module.install_masters_file(managed, tmp_path / "secrets", uid=os.getuid(), gid=os.getgid())
    assert installation_is_new([managed])
