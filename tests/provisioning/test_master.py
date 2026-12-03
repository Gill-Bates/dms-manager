#!/usr/bin/env python3
#
# tests/provisioning/test_master.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dovecot master account of the quota read: the helpers and the operator command (Requirements 12.12, 52.27)."""

from __future__ import annotations

import io
import json
import stat
from pathlib import Path

import pytest

from app.provisioning import master
from app.provisioning.__main__ import EXIT_INPUT, EXIT_OK, main
from app.provisioning.master import CREDENTIAL_FILE, MASTER_USER

MANAGER_READ_ONLY = 0o440
DIR_MODE = 0o755


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    result = {"manager-secrets": tmp_path / "manager-secrets"}
    result["manager-secrets"].mkdir()
    return result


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


def test_quota_master_command_stores_the_operator_password_for_the_manager(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_MANAGER_SECRETS_DIR", str(dirs["manager-secrets"]))
    chosen = "operator-chosen-password-0123456789"
    monkeypatch.setattr("sys.stdin", io.StringIO(chosen + "\n"))
    assert main(["quota-master", "--password-stdin"]) == EXIT_OK
    stored = json.loads((dirs["manager-secrets"] / CREDENTIAL_FILE).read_text())
    assert stored == {"username": MASTER_USER, "password": chosen}
    assert stat.S_IMODE((dirs["manager-secrets"] / CREDENTIAL_FILE).stat().st_mode) == MANAGER_READ_ONLY


def test_quota_master_command_refuses_a_short_password(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_MANAGER_SECRETS_DIR", str(dirs["manager-secrets"]))
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert main(["quota-master", "--password-stdin"]) == EXIT_INPUT
    assert not (dirs["manager-secrets"] / CREDENTIAL_FILE).exists()


def test_the_generated_password_never_appears_in_the_material_repr() -> None:
    material = master.build_master()
    assert material.password not in repr(material)
