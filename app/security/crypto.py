#!/usr/bin/env python3
#
# app/security/crypto.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Authenticated encryption for backups and secret snapshots (Requirements 27.2, 46.12).

Procedure: AES-256-GCM with a random 96-bit nonce per message, library `cryptography`
(Apache-2.0 OR BSD-3-Clause, pinned in pyproject.toml). The 256-bit key is random, not derived
from a password, and is supplied outside of the database and the backup directory. A key is
identified by a key id (a hash of the key), so the right key of a key ring is found and a missing
or wrong key is rejected before any data is touched. There is no plaintext fallback: without a
usable key, encryption and decryption raise an error. A lost key means the encrypted data cannot
be recovered. Rotation: a new active key encrypts from then on; earlier keys stay in the ring
(`DMS_MANAGER_BACKUP_PREVIOUS_KEY_FILES`) until the last backup that needs them is retired.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.startup import SECRETS_DIR_ENV

KEY_ENV = "DMS_MANAGER_BACKUP_KEY"
KEY_FILE_ENV = "DMS_MANAGER_BACKUP_KEY_FILE"
KEY_FILE_NAME = "backup-key"
PREVIOUS_KEY_FILES_ENV = "DMS_MANAGER_BACKUP_PREVIOUS_KEY_FILES"

KEY_BYTES = 32
NONCE_BYTES = 12
KEY_ID_BYTES = 8
MAX_PLAINTEXT_BYTES = 1 << 30
_MAX_KEY_FILE_BYTES = 4096
_KEY_ID_DOMAIN = b"dms-manager encryption key id v1"
_BLOB_MAGIC = b"DMSENC1\n"


class CryptoError(Exception):
    """Base class: the operation was refused and nothing was decrypted or written."""


class MissingKeyError(CryptoError):
    """No encryption key is available."""


class KeyFormatError(CryptoError):
    """A key is not 32 random bytes in base64."""


class UnknownKeyError(CryptoError):
    """The data was encrypted with a key that is not in the key ring."""


class AuthenticationError(CryptoError):
    """The data is damaged or was changed: the authentication tag does not match."""


@dataclass(frozen=True)
class EncryptionKey:
    material: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.material) != KEY_BYTES:
            message = f"a key has exactly {KEY_BYTES} bytes"
            raise KeyFormatError(message)

    @classmethod
    def from_text(cls, text: str) -> EncryptionKey:
        try:
            material = base64.b64decode(text.strip(), altchars=b"-_", validate=True)
        except (binascii.Error, ValueError) as exc:
            message = "a key is base64 text of 32 bytes"
            raise KeyFormatError(message) from exc
        return cls(material)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(_KEY_ID_DOMAIN + self.material).hexdigest()[: KEY_ID_BYTES * 2]


def generate_key_text() -> str:
    """A new random key as text, for example for `DMS_MANAGER_BACKUP_KEY_FILE`."""
    return base64.b64encode(secrets.token_bytes(KEY_BYTES)).decode()


@dataclass(frozen=True)
class KeyRing:
    active: EncryptionKey
    previous: tuple[EncryptionKey, ...] = ()

    def lookup(self, key_id: str) -> EncryptionKey:
        for key in (self.active, *self.previous):
            if secrets.compare_digest(key.key_id, key_id):
                return key
        message = "the data was encrypted with a key that is not available"
        raise UnknownKeyError(message)


def load_keyring(environ: Mapping[str, str]) -> KeyRing:
    """Read the active key (inline or file, exactly one) and the previous key files; refuse without a key."""
    inline = environ.get(KEY_ENV, "")
    file_name = environ.get(KEY_FILE_ENV, "")
    secrets_dir = environ.get(SECRETS_DIR_ENV, "")
    if not inline and not file_name and secrets_dir:
        file_name = str(Path(secrets_dir) / KEY_FILE_NAME)
    if inline and file_name:
        message = f"set only one of {KEY_ENV} and {KEY_FILE_ENV}"
        raise KeyFormatError(message)
    if not inline and not file_name:
        message = f"no backup key: set {KEY_ENV} or {KEY_FILE_ENV}"
        raise MissingKeyError(message)
    active = EncryptionKey.from_text(inline or _read_key_file(Path(file_name)))
    previous = tuple(
        EncryptionKey.from_text(_read_key_file(Path(name)))
        for name in environ.get(PREVIOUS_KEY_FILES_ENV, "").split(os.pathsep)
        if name
    )
    return KeyRing(active, previous)


def _read_key_file(path: Path) -> str:
    try:
        if path.stat().st_size > _MAX_KEY_FILE_BYTES:
            message = f"the key file {path.name} is too large"
            raise KeyFormatError(message)
        return path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as exc:
        message = f"cannot read the key file {path.name}"
        raise MissingKeyError(message) from exc


def seal(key: EncryptionKey, plaintext: bytes, aad: bytes) -> bytes:
    """Encrypt and authenticate; the result is nonce + ciphertext + tag, `aad` is authenticated but not stored."""
    if len(plaintext) > MAX_PLAINTEXT_BYTES:
        message = "the data is larger than the supported size of one encrypted message"
        raise CryptoError(message)
    nonce = secrets.token_bytes(NONCE_BYTES)
    return nonce + AESGCM(key.material).encrypt(nonce, plaintext, aad)


def unseal(key: EncryptionKey, sealed: bytes, aad: bytes) -> bytes:
    if len(sealed) < NONCE_BYTES + 16:
        message = "the encrypted data is truncated"
        raise AuthenticationError(message)
    nonce, body = sealed[:NONCE_BYTES], sealed[NONCE_BYTES:]
    try:
        return AESGCM(key.material).decrypt(nonce, body, aad)
    except InvalidTag as exc:
        message = "the encrypted data is damaged or the key does not match"
        raise AuthenticationError(message) from exc


def encrypt_blob(key: EncryptionKey, plaintext: bytes, context: bytes) -> bytes:
    """Self-describing encrypted blob (magic, key id, sealed data); `context` binds it to its purpose."""
    header = _BLOB_MAGIC + bytes.fromhex(key.key_id)
    return header + seal(key, plaintext, header + context)


def decrypt_blob(ring: KeyRing, blob: bytes, context: bytes) -> bytes:
    header_size = len(_BLOB_MAGIC) + KEY_ID_BYTES
    if not blob.startswith(_BLOB_MAGIC) or len(blob) < header_size:
        message = "not an encrypted blob of this application"
        raise AuthenticationError(message)
    header = blob[:header_size]
    key = ring.lookup(header[len(_BLOB_MAGIC) :].hex())
    return unseal(key, blob[header_size:], header + context)
