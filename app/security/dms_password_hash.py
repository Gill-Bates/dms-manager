#!/usr/bin/env python3
#
# app/security/dms_password_hash.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Target hash of a mailbox password in the scheme the file-based DMS provisioner documents (Requirement 17.5).

SHA512-CRYPT is the scheme named in the requirements until the integration proof for a supported DMS
version yields another one.
"""

from __future__ import annotations

from passlib.hash import sha512_crypt

DEFAULT_ROUNDS = 5000


class Sha512CryptHasher:
    """Hashes with SHA512-CRYPT; the plaintext is not kept."""

    def __init__(self, rounds: int = DEFAULT_ROUNDS) -> None:
        self._hasher = sha512_crypt.using(rounds=rounds)

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)
