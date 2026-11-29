#!/usr/bin/env python3
#
# tests/provisioning/test_master.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dovecot master account of the quota read: provisioning on temporary volumes (Requirements 12.12, 52.27)."""

from __future__ import annotations

import io
import json
import logging
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest
from passlib.hash import sha512_crypt

from app.provisioning import master, service
from app.provisioning.__main__ import EXIT_INPUT, EXIT_OK, main
from app.provisioning.master import CA_FILE, CREDENTIAL_FILE, MASTER_USER, MASTERS_FILE
from app.provisioning.service import MARKER_FILE, Outcome, provision
from app.provisioning.tls import CERT_FILE

HOST = "mail.mail-test.org"
DOMAIN = "mail-test.org"
MIN_PASSWORD_LENGTH = 32
OWNER_ONLY = 0o400
DIR_MODE = 0o755


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    names = ("config", "tls", "secrets", "manager-secrets", "managed")
    result = {name: tmp_path / name for name in names}
    for directory in result.values():
        directory.mkdir()
    return result


def make_inputs(dirs: dict[str, Path], mode: str = "self-signed") -> service.ProvisioningInputs:
    return service.ProvisioningInputs(
        HOST,
        DOMAIN,
        mode,
        dirs["config"],
        dirs["tls"],
        dirs["secrets"],
        manager_secrets_dir=dirs["manager-secrets"],
        managed_dir=dirs["managed"],
    )


@pytest.fixture(autouse=True)
def own_files(monkeypatch: pytest.MonkeyPatch) -> None:
    # The test user is not uid 10001 and cannot chown to it; the real job runs as root with CAP_CHOWN.
    original = master.store_secret
    monkeypatch.setattr(
        service,
        "store_secret",
        lambda path, material, ca=b"": original(path, material, ca, uid=os.getuid(), gid=os.getgid()),
    )


def test_fresh_installation_gets_a_salted_master_entry_and_a_private_secret(dirs: dict[str, Path]) -> None:
    assert provision(make_inputs(dirs)) is Outcome.PROVISIONED
    secret = json.loads((dirs["manager-secrets"] / CREDENTIAL_FILE).read_text())
    line = (dirs["config"] / MASTERS_FILE).read_text().strip()
    login, stored = line.split("|", 1)
    assert login == secret["username"] == MASTER_USER
    assert stored.startswith("{SHA512-CRYPT}$6$")
    assert sha512_crypt.verify(secret["password"], stored.removeprefix("{SHA512-CRYPT}"))
    assert len(secret["password"]) >= MIN_PASSWORD_LENGTH
    assert stat.S_IMODE((dirs["manager-secrets"] / CREDENTIAL_FILE).stat().st_mode) == OWNER_ONLY
    assert (dirs["manager-secrets"] / CA_FILE).read_bytes() == (dirs["tls"] / CERT_FILE).read_bytes()
    assert json.loads((dirs["config"] / MARKER_FILE).read_text())["masters_sha256"]


def test_rerun_keeps_every_byte(dirs: dict[str, Path]) -> None:
    provision(make_inputs(dirs))
    before = {p: p.read_bytes() for d in dirs.values() for p in d.rglob("*") if p.is_file()}
    assert provision(make_inputs(dirs)) is Outcome.ALREADY_PROVISIONED
    after = {p: p.read_bytes() for d in dirs.values() for p in d.rglob("*") if p.is_file()}
    assert before == after


def test_existing_installation_gets_no_master_account(dirs: dict[str, Path]) -> None:
    (dirs["config"] / "postfix-accounts.cf").write_text("a@b.test|{SHA512-CRYPT}x\n")
    assert provision(make_inputs(dirs)) is Outcome.EXISTING_INSTALLATION
    assert not (dirs["config"] / MASTERS_FILE).exists()
    assert list(dirs["manager-secrets"].iterdir()) == []


def test_installation_provisioned_before_the_feature_is_left_alone(dirs: dict[str, Path]) -> None:
    provision(replace(make_inputs(dirs), manager_secrets_dir=None))
    assert provision(make_inputs(dirs)) is Outcome.ALREADY_PROVISIONED
    assert not (dirs["config"] / MASTERS_FILE).exists()
    assert list(dirs["manager-secrets"].iterdir()) == []


def test_external_tls_mode_writes_no_trust_anchor(dirs: dict[str, Path]) -> None:
    inputs = replace(make_inputs(dirs, "external"), ssl_type="letsencrypt")
    provision(inputs)
    assert (dirs["manager-secrets"] / CREDENTIAL_FILE).is_file()
    assert not (dirs["manager-secrets"] / CA_FILE).exists()


def test_interrupted_run_resumes_with_the_same_master_credential(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*_args: object) -> None:
        message = "simulated crash"
        raise OSError(5, message)

    monkeypatch.setattr(service, "_install", crash)
    with pytest.raises(service.StorageError):
        provision(make_inputs(dirs))
    secret = (dirs["manager-secrets"] / CREDENTIAL_FILE).read_bytes()
    monkeypatch.undo()
    assert provision(make_inputs(dirs)) is Outcome.RESUMED
    assert (dirs["manager-secrets"] / CREDENTIAL_FILE).read_bytes() == secret
    stored = (dirs["config"] / MASTERS_FILE).read_text().strip().split("|", 1)[1]
    assert sha512_crypt.verify(json.loads(secret)["password"], stored.removeprefix("{SHA512-CRYPT}"))


def test_master_password_is_not_in_logs_marker_or_bootstrap_secrets(
    dirs: dict[str, Path], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        provision(make_inputs(dirs))
    password = json.loads((dirs["manager-secrets"] / CREDENTIAL_FILE).read_text())["password"]
    assert password not in caplog.text
    assert password not in (dirs["config"] / MARKER_FILE).read_text()
    assert password not in (dirs["config"] / MASTERS_FILE).read_text()
    assert all(password not in p.read_text() for p in dirs["secrets"].rglob("*") if p.is_file())


def test_verify_rejects_wrong_password_and_extra_entries() -> None:
    material = master.build_master()
    assert master.verify_masters_file(material.masters_file, material.password)
    assert not master.verify_masters_file(material.masters_file, "other")
    assert not master.verify_masters_file(material.masters_file + b"x|{SHA512-CRYPT}y\n", material.password)


def test_prepare_secret_dir_creates_a_traversable_root_directory(tmp_path: Path) -> None:
    target = tmp_path / "new" / "manager-secrets"
    master.prepare_secret_dir(target)
    assert stat.S_IMODE(target.stat().st_mode) == DIR_MODE
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(NotADirectoryError):
        master.prepare_secret_dir(link)


def test_cli_provision_prepares_the_volume_and_exits_zero(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secrets_dir = tmp_path / "later-secrets"
    values = {
        "DMS_HOSTNAME": HOST,
        "DMS_MANAGER_BOOTSTRAP_DOMAIN": DOMAIN,
        "DMS_MANAGER_BOOTSTRAP_CONFIG_DIR": str(dirs["config"]),
        "DMS_MANAGER_BOOTSTRAP_TLS_DIR": str(dirs["tls"]),
        "DMS_MANAGER_BOOTSTRAP_SECRETS_DIR": str(dirs["secrets"]),
        "DMS_MANAGER_BOOTSTRAP_MANAGER_SECRETS_DIR": str(secrets_dir),
        "DMS_MANAGER_BOOTSTRAP_MANAGED_DIR": str(dirs["managed"]),
        "DMS_MANAGER_OWNED_DIRS": str(tmp_path / "owned"),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("app.provisioning.__main__.prepare", lambda *_a, **_k: None)
    assert main(["provision"]) == EXIT_OK
    assert (secrets_dir / CREDENTIAL_FILE).is_file()


def test_quota_master_command_stores_the_operator_password_for_the_manager(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_MANAGER_BOOTSTRAP_MANAGER_SECRETS_DIR", str(dirs["manager-secrets"]))
    monkeypatch.setattr(master, "MANAGER_UID", os.getuid())
    monkeypatch.setattr(master, "MANAGER_GID", os.getgid())
    monkeypatch.setattr(
        "app.provisioning.__main__.store_secret",
        lambda path, material, ca=b"": master.store_secret(path, material, ca, uid=os.getuid(), gid=os.getgid()),
    )
    chosen = "operator-chosen-password-0123456789"
    monkeypatch.setattr("sys.stdin", io.StringIO(chosen + "\n"))
    assert main(["quota-master", "--password-stdin"]) == EXIT_OK
    stored = json.loads((dirs["manager-secrets"] / CREDENTIAL_FILE).read_text())
    assert stored == {"username": MASTER_USER, "password": chosen}
    assert stat.S_IMODE((dirs["manager-secrets"] / CREDENTIAL_FILE).stat().st_mode) == OWNER_ONLY


def test_quota_master_command_refuses_a_short_password(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_MANAGER_BOOTSTRAP_MANAGER_SECRETS_DIR", str(dirs["manager-secrets"]))
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert main(["quota-master", "--password-stdin"]) == EXIT_INPUT
    assert not (dirs["manager-secrets"] / CREDENTIAL_FILE).exists()
