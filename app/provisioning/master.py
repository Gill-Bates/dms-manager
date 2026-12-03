#!/usr/bin/env python3
#
# app/provisioning/master.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dovecot master account for the quota read (Requirements 12.12, 52.27).

The `dms-prepare` job generates the credential on a demonstrably first installation, before the wizard runs,
and stores it as `quota-master.json` (owner root, group manager, mode 0440) in the root-owned `manager-secrets`
directory: the manager reads it through its group and can neither replace it nor change its mode. The wizard
later installs the matching salted SHA512-CRYPT entry in `dovecot-masters.cf`. An existing installation is
never changed; the quota read then reports "master account not provisioned".
"""

from __future__ import annotations

import json
import os
import secrets
import stat
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from passlib.hash import sha512_crypt

from app.security.dms_password_hash import Sha512CryptHasher

from .service import MANAGER_GID, ProvisioningError

MASTERS_FILE = "dovecot-masters.cf"
MASTER_USER = "dms-manager-quota"
CREDENTIAL_FILE = "quota-master.json"
HASH_PREFIX = "{SHA512-CRYPT}"
_PASSWORD_BYTES = 24
_SECRET_MODE = 0o440
MIN_PASSWORD_LENGTH = 24
_DIR_MODE = 0o755


@dataclass(frozen=True)
class MasterMaterial:
    """The file content for DMS and the credential for the manager; the password never leaves this object."""

    masters_file: bytes
    username: str
    password: str = field(repr=False)


class QuotaMasterError(ProvisioningError):
    """The quota master credential contradicts the installation; nothing is changed, the message says how to recover."""


class CredentialState(StrEnum):
    ABSENT = "absent"
    VALID = "valid"


def build_master(password: str | None = None) -> MasterMaterial:
    """The `dovecot-masters.cf` line for `password`, or for a fresh random credential when none is given."""
    chosen = secrets.token_urlsafe(_PASSWORD_BYTES) if password is None else password
    password_hash = HASH_PREFIX + Sha512CryptHasher().hash(chosen)
    return MasterMaterial(f"{MASTER_USER}|{password_hash}\n".encode(), MASTER_USER, chosen)


def verify_masters_file(content: bytes, password: str) -> bool:
    """True when the file holds exactly one master entry whose hash matches the password."""
    lines = [line for line in content.decode().splitlines() if line.strip()]
    if len(lines) != 1:
        return False
    login, _, stored = lines[0].partition("|")
    if login != MASTER_USER or not stored.startswith(HASH_PREFIX) or "|" in stored:
        return False
    return sha512_crypt.verify(password, stored.removeprefix(HASH_PREFIX))


def store_secret(
    secrets_dir: Path,
    material: MasterMaterial,
    *,
    uid: int | None = None,
    gid: int | None = None,
    exclusive: bool = False,
) -> None:
    """Write the credential as the job user's file, readable for the manager group only (mode 0440).

    With `exclusive` an existing credential is never replaced; the write fails with FileExistsError instead.
    """
    payload = json.dumps({"username": material.username, "password": material.password}).encode()
    _write_owned(
        secrets_dir / CREDENTIAL_FILE,
        payload,
        os.geteuid() if uid is None else uid,
        MANAGER_GID if gid is None else gid,
        exclusive=exclusive,
    )


def read_credential(secrets_dir: Path) -> tuple[CredentialState, str]:
    """ABSENT, or VALID with the password; anything else raises QuotaMasterError and changes nothing."""
    path = secrets_dir / CREDENTIAL_FILE
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return CredentialState.ABSENT, ""
    except OSError as error:
        raise QuotaMasterError(_recovery(path, f"cannot inspect it: {error.strerror or error}")) from error
    if not stat.S_ISREG(info.st_mode):
        raise QuotaMasterError(_recovery(path, "it is a symbolic link or not a regular file"))
    expected = (os.geteuid(), MANAGER_GID, _SECRET_MODE)
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != expected:
        found = f"{info.st_uid}:{info.st_gid} mode {stat.S_IMODE(info.st_mode):04o}"
        problem = f"owner, group and mode are {found}, expected {expected[0]}:{expected[1]} mode {expected[2]:04o}"
        raise QuotaMasterError(_recovery(path, problem))
    try:
        data = json.loads(path.read_bytes())
        username, password = data["username"], data["password"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise QuotaMasterError(_recovery(path, "its content is not a credential")) from error
    if username != MASTER_USER or not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise QuotaMasterError(_recovery(path, "it does not hold the expected master user and password"))
    return CredentialState.VALID, password


def provision_credential(secrets_dir: Path, *, first_install: bool, masters_file: Path | None = None) -> bool:
    """Generate the credential on a first installation; True when it was created.

    A valid existing credential is never regenerated, and a new one is published create-only. A damaged one, or
    one that disagrees with a readable `dovecot-masters.cf`, aborts. Without a credential an installation that is
    not provably first gets none.
    """
    state, password = read_credential(secrets_dir)
    if state is CredentialState.VALID:
        _require_matching_masters(secrets_dir / CREDENTIAL_FILE, password, masters_file)
        return False
    if not first_install:
        return False
    store_secret(secrets_dir, build_master(), exclusive=True)
    return True


def _require_matching_masters(credential: Path, password: str, masters_file: Path | None) -> None:
    if masters_file is None:
        return
    try:
        content = masters_file.read_bytes()
    except OSError:
        return
    if content.strip() and not verify_masters_file(content, password):
        raise QuotaMasterError(_recovery(credential, f"{masters_file} holds a master entry that does not match it"))


def _recovery(path: Path, problem: str) -> str:
    return (
        f"the quota master credential {path} is unusable: {problem}. Nothing was changed. Restore it from the recovery "
        f"copy, or remove it together with the master entry in {MASTERS_FILE}; docker compose up generates a new "
        "one only on a fresh installation"
    )


def prepare_secret_dir(secrets_dir: Path) -> None:
    """Create the directory root-owned and traversable; the manager gets group-readable files, never write access."""
    info = _lstat(secrets_dir)
    if info is None:
        secrets_dir.mkdir(mode=_DIR_MODE, parents=True)
        secrets_dir.chmod(_DIR_MODE)
        return
    if not stat.S_ISDIR(info.st_mode):
        message = f"{secrets_dir} is a symbolic link or not a directory"
        raise NotADirectoryError(message)
    if stat.S_IMODE(info.st_mode) != _DIR_MODE and info.st_uid == os.geteuid():
        secrets_dir.chmod(_DIR_MODE)


def _write_owned(path: Path, data: bytes, uid: int, gid: int, *, exclusive: bool) -> None:
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _SECRET_MODE)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), _SECRET_MODE)
            os.fchown(stream.fileno(), uid, gid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            os.link(temporary, path)
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
