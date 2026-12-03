#!/usr/bin/env python3
#
# tests/provisioning/test_rspamd.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Rspamd controller access: the `$1$` hash, hashes-only configuration and safe abort (Amendments 3 and 4)."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import NamedTuple

import pytest

from app.provisioning import rspamd
from app.provisioning.rspamd import (
    COMMANDS_FILE,
    CREDENTIAL_FILE,
    KNOWN_HASH,
    KNOWN_INPUT,
    LINK_NAME,
    LINK_TARGET,
    RspamdError,
    RspamdOutcome,
    provision_rspamd,
)

# Made by `rspamadm pw -e -t pbkdf2` of the pinned DMS 17 image (Rspamd 4.1.5); the gate checks them with the real tool.
REAL_VECTORS = (
    (KNOWN_INPUT, KNOWN_HASH),
    (
        "readpw-0123456789abcdefghij",
        "$1$wcorcfbhcj6x15q8jw58yi4fo3914mza$787jx7frrunhdozew3nmxx1x4xcd51uyo3gi615yogdiy3dkcxib",
    ),
    (
        "Zx9-Qm4_Lp2.Vt7Rk1Bn5Cd8W",
        "$1$ic3c6aewnh3j6sgrg9knn7te4zbw6tgx$18hswatskpcjbh56g3tx9kta3om411yqro5iebnwjn36z86itmbb",
    ),
)
READ_ONLY_FOR_MANAGER = 0o440
COMMANDS_MODE = 0o600


class Tree(NamedTuple):
    secrets: Path
    managed: Path
    config: Path


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    result = Tree(tmp_path / "secrets", tmp_path / "managed", tmp_path / "config")
    for directory in result:
        directory.mkdir()
    return result


def _files(tree: Tree) -> list[str]:
    return sorted(str(path.relative_to(tree.secrets.parent)) for path in tree.secrets.parent.rglob("*"))


@pytest.mark.parametrize(("password", "stored"), REAL_VECTORS)
def test_hashes_made_by_the_real_rspamadm_verify_and_the_same_salt_reproduces_them(password: str, stored: str) -> None:
    assert rspamd.verify_hash(stored, password)
    assert not rspamd.verify_hash(stored, password + "x")
    salt = rspamd.decode_base32(stored.split("$")[2])
    assert salt is not None
    assert rspamd.hash_password(password, salt) == stored


def test_the_reference_hash_made_by_the_real_rspamadm_verifies_and_wrong_input_does_not() -> None:
    assert rspamd.verify_hash(KNOWN_HASH, KNOWN_INPUT)
    assert not rspamd.verify_hash(KNOWN_HASH, "testtesu")
    salt = rspamd.decode_base32(KNOWN_HASH.split("$")[2])
    assert salt is not None
    assert rspamd.hash_password(KNOWN_INPUT, salt) == KNOWN_HASH


@pytest.mark.parametrize(
    "stored",
    ["", "$1$", KNOWN_HASH[:-1], KNOWN_HASH.replace("$1$", "$2$", 1), KNOWN_HASH + "$x", KNOWN_HASH.upper()],
)
def test_a_malformed_hash_never_verifies(stored: str) -> None:
    assert not rspamd.verify_hash(stored, KNOWN_INPUT)


def test_each_generated_hash_has_its_own_salt_and_verifies() -> None:
    first, second = rspamd.hash_password("a-password"), rspamd.hash_password("a-password")
    assert first != second
    assert rspamd.verify_hash(first, "a-password")
    assert rspamd.verify_hash(second, "a-password")


def test_a_first_run_stores_the_credential_for_the_manager_and_only_hashes_in_the_dms_file(tree: Tree) -> None:
    assert provision_rspamd(tree.secrets, tree.managed, tree.config) is RspamdOutcome.CREATED
    credential = tree.secrets / CREDENTIAL_FILE
    assert stat.S_IMODE(credential.stat().st_mode) == READ_ONLY_FOR_MANAGER
    password = credential.read_text().strip()
    content = (tree.managed / COMMANDS_FILE).read_text()
    assert password not in content
    assert rspamd.commands_match(content, password)
    assert "allow_file_and_shm_inputs false" in content
    assert stat.S_IMODE((tree.managed / COMMANDS_FILE).stat().st_mode) == COMMANDS_MODE
    assert (tree.config / "rspamd" / LINK_NAME).readlink() == Path(LINK_TARGET)


def test_the_enable_password_is_a_different_credential_the_manager_does_not_hold(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    password = (tree.secrets / CREDENTIAL_FILE).read_text().strip()
    lines = (tree.managed / COMMANDS_FILE).read_text().splitlines()
    assert lines[0].startswith("set-option-for-controller password ")
    assert lines[1].startswith("set-option-for-controller enable_password ")
    read_hash, enable_hash = (line.split('"')[1] for line in lines[:2])
    assert rspamd.verify_hash(read_hash, password)
    assert rspamd.is_well_formed(enable_hash)
    assert not rspamd.verify_hash(enable_hash, password)


def test_a_rerun_keeps_credential_and_configuration_unchanged(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    before = ((tree.secrets / CREDENTIAL_FILE).read_bytes(), (tree.managed / COMMANDS_FILE).read_bytes())
    assert provision_rspamd(tree.secrets, tree.managed, tree.config) is RspamdOutcome.VERIFIED
    assert ((tree.secrets / CREDENTIAL_FILE).read_bytes(), (tree.managed / COMMANDS_FILE).read_bytes()) == before


def test_an_interrupted_run_with_only_the_credential_is_completed_with_the_same_credential(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    password = (tree.secrets / CREDENTIAL_FILE).read_text()
    (tree.managed / COMMANDS_FILE).unlink()
    (tree.config / "rspamd" / LINK_NAME).unlink()
    assert provision_rspamd(tree.secrets, tree.managed, tree.config) is RspamdOutcome.CREATED
    assert (tree.secrets / CREDENTIAL_FILE).read_text() == password
    assert rspamd.commands_match((tree.managed / COMMANDS_FILE).read_text(), password.strip())


def test_an_existing_foreign_configuration_is_left_alone_and_no_credential_is_created(tree: Tree) -> None:
    (tree.config / "rspamd").mkdir()
    foreign = tree.config / "rspamd" / LINK_NAME
    foreign.write_text("disable-module greylisting\n")
    before = _files(tree)
    assert provision_rspamd(tree.secrets, tree.managed, tree.config) is RspamdOutcome.FOREIGN
    assert foreign.read_text() == "disable-module greylisting\n"
    assert _files(tree) == before


def test_a_hash_that_does_not_verify_activates_nothing(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    real = rspamd.build_commands
    monkeypatch.setattr(
        rspamd, "build_commands", lambda _password, enable_hash=None: real("different-0123456789abcdef", enable_hash)
    )
    with pytest.raises(RspamdError, match="does not verify"):
        provision_rspamd(tree.secrets, tree.managed, tree.config)
    assert _files(tree) == ["config", "managed", "secrets"]


def test_a_failing_reference_check_stops_before_anything_is_written(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rspamd, "ROUNDS", 2)
    with pytest.raises(RspamdError, match="reference hash"):
        provision_rspamd(tree.secrets, tree.managed, tree.config)
    assert _files(tree) == ["config", "managed", "secrets"]


def test_a_configuration_whose_hash_does_not_match_the_credential_aborts_and_changes_nothing(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    (tree.managed / COMMANDS_FILE).write_text(rspamd.build_commands("another-credential-0123456789"))
    before = (tree.managed / COMMANDS_FILE).read_bytes()
    with pytest.raises(RspamdError, match="does not verify"):
        provision_rspamd(tree.secrets, tree.managed, tree.config)
    assert (tree.managed / COMMANDS_FILE).read_bytes() == before


def test_a_configuration_without_its_credential_is_not_given_a_new_one(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    (tree.secrets / CREDENTIAL_FILE).unlink()
    (tree.config / "rspamd" / LINK_NAME).unlink()
    with pytest.raises(RspamdError, match="without it"):
        provision_rspamd(tree.secrets, tree.managed, tree.config)
    assert not (tree.secrets / CREDENTIAL_FILE).exists()
    assert not (tree.config / "rspamd" / LINK_NAME).exists()


def test_a_credential_with_the_wrong_mode_is_refused(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    (tree.secrets / CREDENTIAL_FILE).chmod(0o644)
    with pytest.raises(RspamdError, match="mode 0440"):
        provision_rspamd(tree.secrets, tree.managed, tree.config)


def test_a_configuration_with_the_wrong_mode_is_refused_and_left_unchanged(tree: Tree) -> None:
    provision_rspamd(tree.secrets, tree.managed, tree.config)
    commands = tree.managed / COMMANDS_FILE
    foreign_mode = 0o644
    commands.chmod(foreign_mode)
    with pytest.raises(RspamdError, match="mode 0644, expected 0600"):
        provision_rspamd(tree.secrets, tree.managed, tree.config)
    assert stat.S_IMODE(commands.stat().st_mode) == foreign_mode
