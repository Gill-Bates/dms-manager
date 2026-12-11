#!/usr/bin/env python3
#
# app/provisioning/rspamd.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Rspamd controller access for the spam statistics (Amendments 3 and 4 of the compose-unification task).

The image bootstrap generates the read credential, stores it as `rspamd-controller-password` (owner root,
group manager, mode 0440) and writes only `$1$` password hashes into a root-owned custom-commands file in the
managed directory. The file reaches DMS through a link `rspamd/custom-commands.conf` in the config root; the link
is created last, so nothing is activated unless every step before it succeeded. `enable_password` guards the
privileged actions and is a second random credential whose plaintext is discarded: the manager never holds it.
An existing foreign configuration is never replaced.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import logging
import os
import secrets
import stat
from enum import StrEnum
from pathlib import Path

from . import master
from .service import ProvisioningError

CREDENTIAL_FILE = "rspamd-controller-password"
COMMANDS_FILE = "rspamd-custom-commands.conf"
LINK_DIR_NAME = "rspamd"
LINK_NAME = "custom-commands.conf"
LINK_TARGET = f"../managed/{COMMANDS_FILE}"

# Parameters of `$1$` (PBKDF2-blake2b) in Rspamd 4.1.5, the version of the pinned DMS 17 image.
HASH_ID = "1"
_HASH_PARTS = 4
_COMMAND_LINES = 3
ROUNDS = 16000
SALT_BYTES = 20
KEY_BYTES = 32
_ALPHABET = "ybndrfg8ejkmcpqxot1uwisza345h769"
_CREDENTIAL_BYTES = 24
_SECRET_MODE = 0o440
_COMMANDS_MODE = 0o600
_DIR_MODE = 0o755
_READ_COMMAND = "set-option-for-controller password"
# `password` must precede `enable_password`: DMS matches option names by substring when it rewrites a line.
_ENABLE_COMMAND = "set-option-for-controller enable_password"
_FILE_INPUT_COMMAND = "set-option-for-controller allow_file_and_shm_inputs false"

# Produced by `rspamadm pw -e -t pbkdf2 -p testtest` of the pinned DMS 17 image.
KNOWN_INPUT = "testtest"
KNOWN_HASH = "$1$nrcd1pt4dtsdgs5oxnqp5a5b9n6qkh1t$4gdajb1sagbacf6qe959onpcpc18y17dhpsi4m8xbtejo7j8gj3y"

log = logging.getLogger("dms-provisioning")


class RspamdError(ProvisioningError):
    """The Rspamd access contradicts the installation or cannot be proven; nothing was activated."""


class RspamdOutcome(StrEnum):
    CREATED = "created"
    VERIFIED = "verified"
    FOREIGN = "foreign"


def _encode(data: bytes) -> str:
    value = int.from_bytes(data, "little")
    return "".join(_ALPHABET[(value >> (5 * index)) & 31] for index in range(-(-len(data) * 8 // 5)))


def decode_base32(text: str) -> bytes | None:
    if any(char not in _ALPHABET for char in text):
        return None
    value = sum(_ALPHABET.index(char) << (5 * index) for index, char in enumerate(text))
    size = len(text) * 5 // 8
    return (value & ((1 << (size * 8)) - 1)).to_bytes(size, "little")


def _derive(password: str, salt: bytes) -> bytes:
    secret = password.encode()
    if len(secret) > hashlib.blake2b.MAX_KEY_SIZE:
        secret = hashlib.blake2b(secret).digest()
    block = hashlib.blake2b(salt + (1).to_bytes(4, "big"), key=secret).digest()
    accumulator = int.from_bytes(block, "big")
    for _ in range(ROUNDS - 1):
        block = hashlib.blake2b(block, key=secret).digest()
        accumulator ^= int.from_bytes(block, "big")
    return accumulator.to_bytes(len(block), "big")[:KEY_BYTES]


def hash_password(password: str, salt: bytes | None = None) -> str:
    """The `$1$<salt>$<key>` string Rspamd accepts for `password` and `enable_password`; salt random by default."""
    chosen = secrets.token_bytes(SALT_BYTES) if salt is None else salt
    return f"${HASH_ID}${_encode(chosen)}${_encode(_derive(password, chosen))}"


def _split(stored: str) -> tuple[bytes, bytes] | None:
    parts = stored.split("$")
    if len(parts) != _HASH_PARTS or parts[0] or parts[1] != HASH_ID:
        return None
    salt, key = decode_base32(parts[2]), decode_base32(parts[3])
    if salt is None or key is None or len(salt) != SALT_BYTES or len(key) != KEY_BYTES:
        return None
    if _encode(salt) != parts[2] or _encode(key) != parts[3]:
        return None
    return salt, key


def is_well_formed(stored: str) -> bool:
    """True when `stored` has the exact `$1$<salt>$<key>` shape with canonical encodings."""
    return _split(stored) is not None


def verify_hash(stored: str, password: str) -> bool:
    """True when `stored` is a well-formed `$1$` hash of `password`."""
    parts = _split(stored)
    return parts is not None and hmac.compare_digest(_derive(password, parts[0]), parts[1])


def self_test() -> None:
    """Known-answer test against a hash made by the real rspamadm; a mismatch aborts before anything is written."""
    salt = decode_base32(KNOWN_HASH.split("$")[2])
    if salt is None or hash_password(KNOWN_INPUT, salt) != KNOWN_HASH or not verify_hash(KNOWN_HASH, KNOWN_INPUT):
        message = "the Rspamd password hash does not reproduce the reference hash; no Rspamd configuration was written"
        raise RspamdError(message)


def build_commands(password: str, enable_hash: str | None = None) -> str:
    """The custom-commands content: hashes only. A fresh unknown enable credential is hashed when none is given."""
    read_hash = hash_password(password)
    privileged = enable_hash or hash_password(secrets.token_urlsafe(_CREDENTIAL_BYTES))
    return f'{_READ_COMMAND} "{read_hash}"\n{_ENABLE_COMMAND} "{privileged}"\n{_FILE_INPUT_COMMAND}\n'


def commands_match(content: str, password: str) -> bool:
    """True when the file is exactly the expected three commands and the read hash verifies the password."""
    lines = content.splitlines()
    if len(lines) != _COMMAND_LINES or lines[2] != _FILE_INPUT_COMMAND:
        return False
    hashes = []
    for line, prefix in zip(lines[:2], (_READ_COMMAND, _ENABLE_COMMAND), strict=True):
        if not (line.startswith(f'{prefix} "') and line.endswith('"')):
            return False
        hashes.append(line[len(prefix) + 2 : -1])
    read_hash, enable_hash = hashes
    return verify_hash(read_hash, password) and is_well_formed(enable_hash) and not verify_hash(enable_hash, password)


def read_credential(secrets_dir: Path) -> str | None:
    """The stored read credential, None when absent; a damaged file raises RspamdError and changes nothing."""
    path = secrets_dir / CREDENTIAL_FILE
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RspamdError(_recovery(path, f"cannot inspect it: {error.strerror or error}")) from error
    expected = (os.geteuid(), master.MANAGER_GID, _SECRET_MODE)
    if not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != expected:
        raise RspamdError(_recovery(path, "it is not a regular file owned by root, group manager, mode 0440"))
    try:
        password = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError) as error:
        raise RspamdError(_recovery(path, "it is not readable text")) from error
    if len(password) < master.MIN_PASSWORD_LENGTH:
        raise RspamdError(_recovery(path, "it does not hold a credential"))
    return password


def provision_rspamd(secrets_dir: Path, managed_dir: Path, config_dir: Path) -> RspamdOutcome:
    """Set up the controller access once; never replaces an existing configuration or credential.

    Both files are published create-only, so a concurrent run fails instead of mixing its files with ours. Any
    failure raises before the link into the config root exists, so DMS never sees a half-written setup.
    """
    self_test()
    link = _link_state(config_dir)
    if link is _Link.FOREIGN:
        log.warning("%s/%s is not ours; the Rspamd statistics access is not provisioned", config_dir, LINK_DIR_NAME)
        return RspamdOutcome.FOREIGN
    password = read_credential(secrets_dir)
    existing = _read_commands(managed_dir)
    if existing is not None and password is None:
        raise RspamdError(_recovery(secrets_dir / CREDENTIAL_FILE, f"{COMMANDS_FILE} exists without it"))
    if existing is not None and password is not None:
        if not commands_match(existing, password):
            raise RspamdError(_recovery(managed_dir / COMMANDS_FILE, "its read hash does not verify the credential"))
        _ensure_link(config_dir)
        return RspamdOutcome.VERIFIED
    created = password is None
    chosen = secrets.token_urlsafe(_CREDENTIAL_BYTES) if password is None else password
    content = build_commands(chosen)
    if not commands_match(content, chosen):
        message = "the generated Rspamd hash does not verify; no Rspamd configuration was activated"
        raise RspamdError(message)
    try:
        if created:
            _write_atomic(secrets_dir, CREDENTIAL_FILE, f"{chosen}\n".encode(), _SECRET_MODE, master.MANAGER_GID)
        _write_atomic(managed_dir, COMMANDS_FILE, content.encode(), _COMMANDS_MODE, os.getegid())
        _ensure_link(config_dir)
    except OSError as error:
        message = f"cannot write the Rspamd controller access: {error.strerror or error}"
        raise RspamdError(message) from error
    log.info("provisioned the Rspamd controller access (credential in %s, hashes only in DMS)", secrets_dir)
    return RspamdOutcome.CREATED


class _Link(StrEnum):
    ABSENT = "absent"
    OURS = "ours"
    FOREIGN = "foreign"


def _link_state(config_dir: Path) -> _Link:
    directory = config_dir / LINK_DIR_NAME
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return _Link.ABSENT
    except OSError as error:
        message = f"cannot inspect {directory}: {error.strerror or error}"
        raise RspamdError(message) from error
    if not stat.S_ISDIR(info.st_mode):
        return _Link.FOREIGN
    try:
        target = (directory / LINK_NAME).readlink()
    except FileNotFoundError:
        return _Link.ABSENT
    except OSError:
        return _Link.FOREIGN
    return _Link.OURS if str(target) == LINK_TARGET else _Link.FOREIGN


def _ensure_link(config_dir: Path) -> None:
    try:
        handle = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        message = f"cannot open the DMS config root {config_dir}: {error.strerror or error}"
        raise RspamdError(message) from error
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(LINK_DIR_NAME, _DIR_MODE, dir_fd=handle)
        sub = os.open(LINK_DIR_NAME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
        try:
            with contextlib.suppress(FileExistsError):
                os.symlink(LINK_TARGET, LINK_NAME, dir_fd=sub)
        finally:
            os.close(sub)
    except OSError as error:
        message = f"cannot link the Rspamd configuration: {error.strerror or error}"
        raise RspamdError(message) from error
    finally:
        os.close(handle)
    if _link_state(config_dir) is not _Link.OURS:
        message = f"{config_dir / LINK_DIR_NAME / LINK_NAME} exists and is not the Rspamd link; it was left as it is"
        raise RspamdError(message)


def _read_commands(managed_dir: Path) -> str | None:
    path = managed_dir / COMMANDS_FILE
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RspamdError(_recovery(path, f"cannot inspect it: {error.strerror or error}")) from error
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise RspamdError(_recovery(path, "it is not a regular, root-owned, unlinked file"))
    if stat.S_IMODE(info.st_mode) != _COMMANDS_MODE:
        found = f"mode {stat.S_IMODE(info.st_mode):04o}, expected {_COMMANDS_MODE:04o}"
        raise RspamdError(_recovery(path, f"its {found}"))
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        raise RspamdError(_recovery(path, "it is not readable text")) from error


def _write_atomic(directory: Path, name: str, data: bytes, mode: int, gid: int) -> None:
    temporary = directory / f".{name}.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), os.geteuid(), gid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # A hard link publishes create-only: a file another run placed meanwhile is never replaced.
        os.link(temporary, directory / name)
    finally:
        temporary.unlink(missing_ok=True)


def _recovery(path: Path, problem: str) -> str:
    return (
        f"the Rspamd controller access at {path} is unusable: {problem}. Nothing was activated or changed. Remove "
        f"{CREDENTIAL_FILE}, {COMMANDS_FILE} and the link {LINK_DIR_NAME}/{LINK_NAME} together (after saving them), "
        "then restart the container so the image bootstrap generates a new access"
    )
