#!/usr/bin/env python3
#
# tests/provisioning/test_installation_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Installation state (fresh, partial, existing) and the preparation job that needs no DMS, domain or hostname."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from app.adapters.v17.start_set import DMS_MANAGED_MOUNT, TLS_MOUNT
from app.config.volume import LOCK_NAME, ManagedVolume
from app.provisioning import keys, master
from app.provisioning import prepare as prepare_module
from app.provisioning.__main__ import EXIT_OK, EXIT_STATE, EXIT_STORAGE, main
from app.provisioning.keys import BACKUP_KEY_FILE, MARKER_FILE, SESSION_KEY_FILE
from app.provisioning.service import MARKER_FILE as PROVISIONING_MARKER
from app.provisioning.state import InstallationState, config_state, detect_installation_state

if TYPE_CHECKING:
    from collections.abc import Callable

UID = os.getuid()
GID = os.getgid()
MANAGED_MODE = 0o1775
TLS_MODE = 0o755


@pytest.fixture
def layout(tmp_path: Path) -> dict[str, Path]:
    paths = {
        "data": tmp_path / "data",
        "backups": tmp_path / "backups",
        "managed": tmp_path / "managed",
        "secrets": tmp_path / "secrets",
        "config": tmp_path / "config",
    }
    for path in paths.values():
        path.mkdir()
    return paths


def detect(layout: dict[str, Path]) -> InstallationState:
    owned = [layout["data"], layout["backups"], layout["managed"]]
    return detect_installation_state(owned, layout["secrets"], layout["config"])


def test_empty_directories_are_a_fresh_installation(layout: dict[str, Path]) -> None:
    assert detect(layout) is InstallationState.FRESH


def test_missing_directories_are_a_fresh_installation(tmp_path: Path) -> None:
    state = detect_installation_state([tmp_path / "a"], tmp_path / "b", tmp_path / "c")
    assert state is InstallationState.FRESH


def test_manager_data_makes_an_existing_installation(layout: dict[str, Path]) -> None:
    (layout["data"] / "manager.sqlite").write_text("")
    assert detect(layout) is InstallationState.EXISTING


def test_dms_config_data_makes_an_existing_installation(layout: dict[str, Path]) -> None:
    (layout["config"] / "postfix-accounts.cf").write_text("")
    assert detect(layout) is InstallationState.EXISTING


def test_both_keys_and_nothing_else_is_partial(layout: dict[str, Path]) -> None:
    for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE):
        (layout["secrets"] / name).write_text("k")
    assert detect(layout) is InstallationState.PARTIAL


def test_one_key_and_nothing_else_is_partial(layout: dict[str, Path]) -> None:
    (layout["secrets"] / SESSION_KEY_FILE).write_text("k")
    assert detect(layout) is InstallationState.PARTIAL


def test_an_interrupted_key_step_is_partial_even_with_data(layout: dict[str, Path]) -> None:
    (layout["secrets"] / MARKER_FILE).write_text("")
    (layout["data"] / "manager.sqlite").write_text("")
    assert detect(layout) is InstallationState.PARTIAL


def test_a_pending_dms_provisioning_is_partial(layout: dict[str, Path]) -> None:
    (layout["config"] / PROVISIONING_MARKER).write_text(_marker("pending"))
    assert detect(layout) is InstallationState.PARTIAL


def test_keys_with_manager_data_are_existing(layout: dict[str, Path]) -> None:
    for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE):
        (layout["secrets"] / name).write_text("k")
    (layout["data"] / "manager.sqlite").write_text("")
    assert detect(layout) is InstallationState.EXISTING


def test_an_unreadable_directory_is_never_fresh(layout: dict[str, Path]) -> None:
    layout["data"].chmod(0)
    try:
        if os.access(layout["data"], os.R_OK):
            pytest.skip("directory permissions are not enforced for this user")
        assert detect(layout) is InstallationState.EXISTING
    finally:
        layout["data"].chmod(0o700)


def test_detection_is_read_only_and_repeatable(layout: dict[str, Path]) -> None:
    before = sorted(path.name for path in layout["secrets"].iterdir())
    assert detect(layout) is detect(layout)
    assert sorted(path.name for path in layout["secrets"].iterdir()) == before


def test_config_state_follows_the_provisioning_marker(layout: dict[str, Path]) -> None:
    assert config_state(layout["config"]) == "fresh"
    (layout["config"] / PROVISIONING_MARKER).write_text(_marker("pending"))
    assert config_state(layout["config"]) == "pending"
    (layout["config"] / PROVISIONING_MARKER).write_text(_marker("complete"))
    assert config_state(layout["config"]) == "complete"
    (layout["config"] / PROVISIONING_MARKER).unlink()
    (layout["config"] / "dovecot.cf").write_text("")
    assert config_state(layout["config"]) == "existing"


def test_only_the_prepare_links_keep_the_config_root_fresh(layout: dict[str, Path]) -> None:
    prepare_module.link_managed_files(layout["config"])
    assert config_state(layout["config"]) == "fresh"
    assert detect(layout) is InstallationState.FRESH
    (layout["config"] / "managed").mkdir()
    assert config_state(layout["config"]) == "fresh"


def test_manager_artifacts_below_managed_keep_the_config_root_fresh(layout: dict[str, Path]) -> None:
    prepare_module.link_managed_files(layout["config"])
    managed = layout["config"] / "managed"
    (managed / "start").mkdir(parents=True)
    (managed / "start" / "OVERRIDE_HOSTNAME").write_text("mail.example.test")
    (managed / "dovecot-masters.cf").write_text("master:{SHA512-CRYPT}x\n")
    (managed / LOCK_NAME).write_text("")
    assert config_state(layout["config"]) == "fresh"
    (managed / LOCK_NAME).unlink()
    (managed / LOCK_NAME).symlink_to("/etc/passwd")
    assert config_state(layout["config"]) == "existing"


@pytest.mark.parametrize(
    "plant",
    [
        pytest.param(lambda c: (c / "user-patches.sh").write_text("#!/bin/bash\n"), id="operator-file"),
        pytest.param(lambda c: (c / "dovecot.cf").write_text(""), id="dms-config"),
        pytest.param(lambda c: (c / "managed" / "stray.txt").write_text("x"), id="unknown-file-below-managed"),
        pytest.param(lambda c: (c / "managed" / "start").symlink_to("/etc"), id="start-is-a-link"),
        pytest.param(lambda c: (c / "managed").rmdir() or (c / "managed").symlink_to("/etc"), id="managed-is-a-link"),
    ],
)
def test_anything_besides_prepared_entries_is_an_existing_installation(
    layout: dict[str, Path], plant: Callable[[Path], object]
) -> None:
    prepare_module.link_managed_files(layout["config"])
    (layout["config"] / "managed").mkdir()
    plant(layout["config"])
    assert config_state(layout["config"]) == "existing"
    assert detect(layout) is InstallationState.EXISTING


def test_a_link_pointing_elsewhere_or_a_real_file_is_existing(layout: dict[str, Path]) -> None:
    config = layout["config"]
    (config / "postfix-accounts.cf").symlink_to("/etc/passwd")
    assert config_state(config) == "existing"
    (config / "postfix-accounts.cf").unlink()
    (config / "postfix-accounts.cf").write_text("user@example.test|{SHA512-CRYPT}x\n")
    assert config_state(config) == "existing"
    (config / "postfix-accounts.cf").unlink()
    (config / "postfix-accounts.cf").write_text("")
    assert config_state(config) == "existing"


def test_a_prepare_link_name_for_an_unknown_file_is_existing(layout: dict[str, Path]) -> None:
    (layout["config"] / "postfix-bcc.cf").symlink_to("managed/postfix-bcc.cf")
    assert config_state(layout["config"]) == "existing"


def test_an_unreadable_config_root_or_marker_is_never_fresh(layout: dict[str, Path]) -> None:
    prepare_module.link_managed_files(layout["config"])
    marker = layout["config"] / PROVISIONING_MARKER
    # A FIFO marker must be refused without blocking the reader.
    os.mkfifo(marker)
    assert config_state(layout["config"]) == "existing"
    marker.unlink()
    marker.mkdir()
    assert config_state(layout["config"]) == "existing"
    marker.rmdir()
    layout["config"].chmod(0)
    try:
        if os.access(layout["config"], os.R_OK):
            pytest.skip("directory permissions are not enforced for this user")
        assert config_state(layout["config"]) == "existing"
    finally:
        layout["config"].chmod(0o700)


def _marker(state: str) -> str:
    fields = dict.fromkeys(
        ("hostname", "domain", "tls_mode", "address", "accounts_sha256", "cert_sha256", "key_sha256"), "x"
    )
    return json.dumps({**fields, "state": state, "provisioned_at": "", "version": 1, "masters_sha256": ""})


@pytest.fixture
def cli(layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    layout["tls"] = layout["config"].parent / "tls"
    layout["tls"].mkdir()
    owned = os.pathsep.join(str(layout[name]) for name in ("data", "backups", "managed", "tls"))
    monkeypatch.setenv("DMS_MANAGER_OWNED_DIRS", owned)
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(layout["config"]))
    monkeypatch.setenv("DMS_MANAGER_DMS_TLS_DIR", str(layout["tls"]))
    monkeypatch.setenv("DMS_MANAGER_SECRETS_DIR", str(layout["secrets"]))
    monkeypatch.setenv("DMS_MANAGER_DMS_MANAGED_DIR", str(layout["managed"]))
    monkeypatch.setattr(keys, "MANAGER_UID", UID)
    monkeypatch.setattr(keys, "MANAGER_GID", GID)
    monkeypatch.setattr("app.provisioning.prepare.MANAGER_UID", UID)
    monkeypatch.setattr("app.provisioning.prepare.MANAGER_GID", GID)
    return layout


def test_installation_state_command_prints_the_state_and_writes_nothing(
    cli: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["installation-state"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "fresh"
    assert list(cli["secrets"].iterdir()) == []


def test_bootstrap_needs_no_domain_and_no_hostname(cli: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DMS_HOSTNAME", "DMS_MANAGER_BOOTSTRAP_DOMAIN"):
        monkeypatch.delenv(name, raising=False)
    assert main(["bootstrap"]) == EXIT_OK
    assert (cli["secrets"] / SESSION_KEY_FILE).is_file()
    assert (cli["secrets"] / BACKUP_KEY_FILE).is_file()


def test_bootstrap_hands_over_every_manager_directory_on_every_start(cli: dict[str, Path]) -> None:
    assert main(["bootstrap"]) == EXIT_OK
    for name in ("data", "backups", "managed", "tls"):
        info = cli[name].stat()
        assert (info.st_uid, info.st_gid) == (UID, GID), name
    assert prepare_module.DIR_MODES == {DMS_MANAGED_MOUNT: MANAGED_MODE, TLS_MOUNT: TLS_MODE}


def test_bootstrap_links_the_managed_files_from_the_config_root_and_keeps_foreign_entries(cli: dict[str, Path]) -> None:
    (cli["config"] / "postfix-virtual.cf").write_text("operator\n")
    assert main(["bootstrap"]) == EXIT_OK
    link = cli["config"] / "postfix-accounts.cf"
    assert link.is_symlink()
    assert link.readlink().as_posix() == "managed/postfix-accounts.cf"
    assert (cli["config"] / "dovecot-masters.cf").is_symlink()
    assert not (cli["config"] / "postfix-virtual.cf").is_symlink()
    assert (cli["config"] / "postfix-virtual.cf").read_text() == "operator\n"


def test_bootstrap_twice_changes_no_key_and_no_link(cli: dict[str, Path]) -> None:
    assert main(["bootstrap"]) == EXIT_OK
    first = {name: (cli["secrets"] / name).read_bytes() for name in (SESSION_KEY_FILE, BACKUP_KEY_FILE)}
    links = sorted(path.readlink().as_posix() for path in cli["config"].iterdir() if path.is_symlink())
    assert main(["bootstrap"]) == EXIT_OK
    assert {name: (cli["secrets"] / name).read_bytes() for name in first} == first
    assert sorted(path.readlink().as_posix() for path in cli["config"].iterdir() if path.is_symlink()) == links
    assert not (cli["secrets"] / MARKER_FILE).exists()


def test_the_managers_own_lock_file_keeps_a_prepared_installation_first(cli: dict[str, Path]) -> None:
    assert main(["bootstrap"]) == EXIT_OK
    with ManagedVolume(cli["managed"], []).lock():
        pass
    assert (cli["managed"] / LOCK_NAME).is_file()
    assert detect(cli) is InstallationState.PARTIAL
    (cli["managed"] / LOCK_NAME).unlink()
    (cli["managed"] / LOCK_NAME).symlink_to(cli["data"])
    assert detect(cli) is InstallationState.EXISTING


def test_bootstrap_fails_for_an_existing_key_the_manager_cannot_use_and_leaves_it_alone(cli: dict[str, Path]) -> None:
    key = cli["secrets"] / SESSION_KEY_FILE
    key.write_text("x\n")
    key.chmod(0)
    assert main(["bootstrap"]) == EXIT_STATE
    assert stat.S_IMODE(key.lstat().st_mode) == 0
    assert not (cli["secrets"] / BACKUP_KEY_FILE).exists()


def test_bootstrap_never_creates_keys_for_an_existing_installation(cli: dict[str, Path]) -> None:
    (cli["data"] / "manager.sqlite").write_text("")
    assert main(["bootstrap"]) == EXIT_OK
    assert not (cli["secrets"] / SESSION_KEY_FILE).exists()
    assert not (cli["secrets"] / BACKUP_KEY_FILE).exists()


@pytest.mark.parametrize(("command", "code"), [("bootstrap", EXIT_OK), ("keys", EXIT_STATE)])
def test_existing_dms_config_with_empty_manager_directories_gets_no_new_key(
    cli: dict[str, Path], command: str, code: int
) -> None:
    (cli["config"] / "postfix-accounts.cf").write_text("")
    argv = ["keys", "--directory", str(cli["secrets"])] if command == "keys" else [command]
    assert main(argv) == code
    assert not (cli["secrets"] / SESSION_KEY_FILE).exists()
    assert not (cli["secrets"] / BACKUP_KEY_FILE).exists()


def test_an_unwritable_config_root_fails_with_the_correction(cli: dict[str, Path]) -> None:
    cli["config"].chmod(0o555)
    try:
        if os.access(cli["config"], os.W_OK):
            pytest.skip("directory permissions are not enforced for this user")
        assert main(["bootstrap"]) == EXIT_STORAGE
    finally:
        cli["config"].chmod(0o755)


CREDENTIAL = "quota-master.json"
SECRET_MODE = 0o440
MANAGER_GROUP = 10001


def _credential(layout: dict[str, Path]) -> Path:
    return layout["secrets"] / CREDENTIAL


def test_bootstrap_generates_the_quota_master_credential_for_the_manager_group(cli: dict[str, Path]) -> None:
    assert main(["bootstrap"]) == EXIT_OK
    info = _credential(cli).lstat()
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (UID, GID, SECRET_MODE)
    stored = json.loads(_credential(cli).read_text())
    assert stored["username"] == master.MASTER_USER
    assert len(stored["password"]) >= master.MIN_PASSWORD_LENGTH


@pytest.mark.skipif(os.geteuid() != 0, reason="chown to the manager group needs root")
def test_bootstrap_gives_the_credential_to_root_and_group_10001(
    cli: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    for module in (master, keys, prepare_module):
        monkeypatch.setattr(module, "MANAGER_GID", MANAGER_GROUP)
    assert main(["bootstrap"]) == EXIT_OK
    info = _credential(cli).lstat()
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, MANAGER_GROUP, SECRET_MODE)


def test_the_manager_can_neither_replace_the_credential_nor_create_files_next_to_it(cli: dict[str, Path]) -> None:
    # Simulated: the test may run as root, so the contract is checked through the recorded owner and mode bits.
    assert main(["bootstrap"]) == EXIT_OK
    write_bits = stat.S_IWGRP | stat.S_IWOTH
    assert not _credential(cli).lstat().st_mode & (write_bits | stat.S_IWUSR | stat.S_IROTH)
    assert not cli["secrets"].lstat().st_mode & write_bits


def test_a_second_prepare_run_keeps_the_credential_byte_identical(cli: dict[str, Path]) -> None:
    assert main(["bootstrap"]) == EXIT_OK
    before = (_credential(cli).read_bytes(), _credential(cli).lstat().st_ino)
    assert main(["bootstrap"]) == EXIT_OK
    assert (_credential(cli).read_bytes(), _credential(cli).lstat().st_ino) == before


def test_an_interrupted_first_install_with_only_the_credential_is_resumed_without_regenerating(
    cli: dict[str, Path],
) -> None:
    master.provision_credential(cli["secrets"], first_install=True)
    before = _credential(cli).read_bytes()
    assert main(["bootstrap"]) == EXIT_OK
    assert _credential(cli).read_bytes() == before
    assert (cli["secrets"] / SESSION_KEY_FILE).is_file()


def test_the_prepared_credential_keeps_the_installation_fresh_or_interrupted_never_existing(
    cli: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["bootstrap"]) == EXIT_OK
    assert detect(cli) is InstallationState.PARTIAL
    assert config_state(cli["config"]) == "fresh"
    master.provision_credential(cli["secrets"], first_install=True)
    (cli["secrets"] / SESSION_KEY_FILE).unlink()
    (cli["secrets"] / BACKUP_KEY_FILE).unlink()
    assert detect(cli) is InstallationState.PARTIAL
    capsys.readouterr()
    assert main(["installation-state"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "partial"


def _secrets_state(directory: Path) -> dict[str, tuple[int, int, int, int, int, int, int]]:
    """Everything a write would change; atime is left out because reading a file updates it."""
    return {
        item.name: (
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        for item in directory.iterdir()
        for info in (item.lstat(),)
    }


@pytest.mark.parametrize("damage", ["garbage", "wrong-mode", "symlink", "foreign-master"])
def test_a_contradictory_credential_aborts_with_a_recovery_hint_and_changes_nothing(
    cli: dict[str, Path], damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    master.provision_credential(cli["secrets"], first_install=True)
    path = _credential(cli)
    if damage == "garbage":
        path.chmod(0o600)
        path.write_text("not json")
        path.chmod(SECRET_MODE)
    elif damage == "wrong-mode":
        path.chmod(0o444)
    elif damage == "symlink":
        path.unlink()
        path.symlink_to(cli["secrets"] / "elsewhere")
    else:
        (cli["managed"] / master.MASTERS_FILE).write_bytes(master.build_master().masters_file)
    snapshot = _secrets_state(cli["secrets"])
    assert main(["bootstrap"]) == EXIT_STATE
    assert "Nothing was changed" in caplog.text
    assert _secrets_state(cli["secrets"]) == snapshot
    assert not (cli["secrets"] / SESSION_KEY_FILE).exists()


def test_a_matching_master_entry_is_accepted(cli: dict[str, Path]) -> None:
    master.provision_credential(cli["secrets"], first_install=True)
    password = json.loads(_credential(cli).read_text())["password"]
    (cli["managed"] / master.MASTERS_FILE).write_bytes(master.build_master(password).masters_file)
    (cli["managed"] / master.MASTERS_FILE).chmod(0o640)
    assert main(["bootstrap"]) == EXIT_OK


@pytest.mark.parametrize("evidence", ["data", "config", "secret", "tls"])
def test_an_installation_that_is_not_demonstrably_first_gets_no_credential(cli: dict[str, Path], evidence: str) -> None:
    if evidence == "data":
        (cli["data"] / "dms-manager.db").write_text("x")
    elif evidence == "config":
        (cli["config"] / "postfix-accounts.cf").write_text("a@example.org|{SHA512-CRYPT}x\n")
    elif evidence == "secret":
        (cli["secrets"] / "other-secret").write_text("x")
    else:
        (cli["tls"] / "fullchain.pem").write_text("x")
    assert main(["bootstrap"]) == EXIT_OK
    assert not _credential(cli).exists()
