#!/usr/bin/env python3
#
# tests/security/test_crypto.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Authenticated encryption: no plaintext fallback, wrong or missing keys are rejected."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.security.crypto import (
    KEY_ENV,
    KEY_FILE_ENV,
    PREVIOUS_KEY_FILES_ENV,
    AuthenticationError,
    EncryptionKey,
    KeyFormatError,
    KeyRing,
    MissingKeyError,
    UnknownKeyError,
    decrypt_blob,
    encrypt_blob,
    generate_key_text,
    load_keyring,
    seal,
    unseal,
)

CONTEXT = b"config-snapshot:postfix-accounts.cf"


def _key() -> EncryptionKey:
    return EncryptionKey.from_text(generate_key_text())


@settings(max_examples=100, deadline=None)
@given(st.binary(max_size=2048), st.binary(max_size=64))
def test_seal_round_trip_and_tamper_detection(plaintext: bytes, aad: bytes) -> None:
    key = _key()
    sealed = seal(key, plaintext, aad)
    assert unseal(key, sealed, aad) == plaintext
    flipped = sealed[:-1] + bytes([sealed[-1] ^ 1])
    with pytest.raises(AuthenticationError):
        unseal(key, flipped, aad)
    with pytest.raises(AuthenticationError):
        unseal(key, sealed, aad + b"x")


def test_ciphertext_hides_the_plaintext_and_differs_per_message() -> None:
    key = _key()
    first, second = seal(key, b"secret value", b""), seal(key, b"secret value", b"")
    assert b"secret value" not in first
    assert first != second


def test_wrong_key_does_not_decrypt() -> None:
    sealed = seal(_key(), b"data", b"")
    with pytest.raises(AuthenticationError):
        unseal(_key(), sealed, b"")


def test_blob_is_bound_to_its_context_and_key_ring() -> None:
    key = _key()
    blob = encrypt_blob(key, b"data", CONTEXT)
    assert decrypt_blob(KeyRing(key), blob, CONTEXT) == b"data"
    with pytest.raises(AuthenticationError):
        decrypt_blob(KeyRing(key), blob, b"config-snapshot:other.cf")
    with pytest.raises(UnknownKeyError):
        decrypt_blob(KeyRing(_key()), blob, CONTEXT)
    with pytest.raises(AuthenticationError):
        decrypt_blob(KeyRing(key), b"plaintext without header", CONTEXT)


def test_key_ring_finds_a_previous_key_after_rotation() -> None:
    old, new = _key(), _key()
    blob = encrypt_blob(old, b"data", CONTEXT)
    assert decrypt_blob(KeyRing(new, (old,)), blob, CONTEXT) == b"data"


@pytest.mark.parametrize("text", ["", "not base64!!", "c2hvcnQ="])
def test_malformed_keys_are_rejected(text: str) -> None:
    with pytest.raises(KeyFormatError):
        EncryptionKey.from_text(text)


def test_keyring_loading_from_environment_and_files(tmp_path: Path) -> None:
    active, previous = generate_key_text(), generate_key_text()
    active_file = tmp_path / "active.key"
    previous_file = tmp_path / "previous.key"
    active_file.write_text(active + "\n")
    previous_file.write_text(previous)

    from_env = load_keyring({KEY_ENV: active})
    from_file = load_keyring({KEY_FILE_ENV: str(active_file), PREVIOUS_KEY_FILES_ENV: str(previous_file)})

    assert from_env.active == EncryptionKey.from_text(active)
    assert from_file.previous == (EncryptionKey.from_text(previous),)


def test_keyring_loading_refuses_without_a_usable_key(tmp_path: Path) -> None:
    with pytest.raises(MissingKeyError):
        load_keyring({})
    with pytest.raises(MissingKeyError):
        load_keyring({KEY_FILE_ENV: str(tmp_path / "missing.key")})
    with pytest.raises(KeyFormatError):
        load_keyring({KEY_ENV: generate_key_text(), KEY_FILE_ENV: "x"})
    with pytest.raises(KeyFormatError):
        load_keyring({KEY_ENV: "tooshort"})
    assert os.pathsep not in generate_key_text()
