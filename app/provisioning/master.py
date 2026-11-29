#!/usr/bin/env python3
#
# app/provisioning/master.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dovecot master account for the quota read (Requirements 12.12, 52.27).
A fresh installation gets one master entry in `dovecot-masters.cf` (salted SHA512-CRYPT) and the
plaintext credential in the `manager-secrets` volume, which only the manager reads. An existing
installation is never changed; the quota read then reports "master account not provisioned".
"""

from __future__ import annotations

import json
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from passlib.hash import sha512_crypt

from app.security.dms_password_hash import Sha512CryptHasher

MASTERS_FILE = "dovecot-masters.cf"
MASTER_USER = "dms-manager-quota"
CREDENTIAL_FILE = "quota-master.json"
CA_FILE = "imap-ca.pem"
HASH_PREFIX = "{SHA512-CRYPT}"
MANAGER_UID = 10001
MANAGER_GID = 10001
_PASSWORD_BYTES = 24
_SECRET_MODE = 0o400
_DIR_MODE = 0o755


@dataclass(frozen=True)
class MasterMaterial:
    """The file content for DMS and the credential for the manager; the password never leaves this object."""

    masters_file: bytes
    username: str
    password: str


def build_master() -> MasterMaterial:
    """Generate a random credential and the matching `dovecot-masters.cf` line."""
    password = secrets.token_urlsafe(_PASSWORD_BYTES)
    password_hash = HASH_PREFIX + Sha512CryptHasher().hash(password)
    return MasterMaterial(f"{MASTER_USER}|{password_hash}\n".encode(), MASTER_USER, password)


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
    ca_pem: bytes = b"",
    *,
    uid: int = MANAGER_UID,
    gid: int = MANAGER_GID,
) -> None:
    """Write the credential (and the public trust anchor) for the manager; read-only for it, no group or other."""
    payload = json.dumps({"username": material.username, "password": material.password}).encode()
    _write_owned(secrets_dir / CREDENTIAL_FILE, payload, uid, gid)
    if ca_pem:
        _write_owned(secrets_dir / CA_FILE, ca_pem, uid, gid)


def prepare_secret_dir(secrets_dir: Path) -> None:
    """Create the directory root-owned and traversable; the manager gets files, never write access."""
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


def _write_owned(path: Path, data: bytes, uid: int, gid: int) -> None:
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _SECRET_MODE)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), _SECRET_MODE)
            os.fchown(stream.fileno(), uid, gid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
