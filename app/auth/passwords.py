#!/usr/bin/env python3
#
# app/auth/passwords.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Password hashing of App_Benutzer (Requirements 24.1, 24.6).

Documented parameters: PBKDF2-HMAC-SHA256 from the standard library, a random 16-byte salt per
password, a 32-byte derived key and 600 000 iterations (the figure the OWASP Password Storage Cheat
Sheet gives for this construction; the design names justUp!'s 300 000 as the lower reference and this
is the stronger of the two). The stored form is self-describing, so the iteration count can be raised
later and `needs_rehash` finds hashes below the current count:

    pbkdf2_sha256$<iterations>$<salt, base64>$<key, base64>

Comparison of the derived key uses `hmac.compare_digest`. A hash with unknown scheme, a damaged field
or an iteration count outside the accepted range never verifies.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass
from typing import ClassVar

SCHEME = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 600_000
MIN_ITERATIONS = 1
MIN_NEW_ITERATIONS = 100_000
MAX_ITERATIONS = 10_000_000
SALT_BYTES = 16
KEY_BYTES = 32
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
_FIELDS = 4
_CONTROL_CATEGORY = "Cc"
_FORMAT_CATEGORY = "Cf"
# ZWNJ and ZWJ are needed to spell some scripts and emoji; every other format character is invisible or reorders text.
_ALLOWED_FORMAT_CHARACTERS = frozenset({"\u200c", "\u200d"})
_REQUIRED_CHARACTER_CLASSES = 3
_CHARACTER_CLASSES = tuple(
    re.compile(pattern) for pattern in (r"[A-Z]", r"[a-z]", r"[0-9]", r"""[!@#$%^&*()\-_=+\[\]{};:'",.<>/?|`~]""")
)
_COMMON_PASSWORDS = frozenset(
    {
        "password",
        "password123",
        "password1",
        "qwerty",
        "qwerty123",
        "admin",
        "admin123",
        "letmein",
        "welcome",
        "welcome123",
        "12345678",
        "123456789",
        "1234567890",
        "abc123",
        "password!",
        "password1!",
        "changeme",
        "trustno1",
        "iloveyou",
    }
)


class PasswordPolicyError(ValueError):
    """A new password does not meet the policy of the Management_App."""


@dataclass(frozen=True)
class PasswordParameters:
    """Parameters for new hashes; verification of stored hashes keeps the wider `MIN_ITERATIONS` tolerance."""

    minimum: ClassVar[int] = MIN_NEW_ITERATIONS
    iterations: int = DEFAULT_ITERATIONS

    def __post_init__(self) -> None:
        if not self.minimum <= self.iterations <= MAX_ITERATIONS:
            message = f"iterations must lie between {self.minimum} and {MAX_ITERATIONS}"
            raise ValueError(message)


def is_common_password(password: str) -> bool:
    return password.lower() in _COMMON_PASSWORDS


def has_required_character_classes(password: str) -> bool:
    """Whether the password uses three of: uppercase, lowercase, digit, special character."""
    return sum(bool(pattern.search(password)) for pattern in _CHARACTER_CLASSES) >= _REQUIRED_CHARACTER_CLASSES


def check_password_policy(password: str, *, user_name: str = "") -> None:
    """Length 8 to 256, three of four character classes, no common password, hidden character or account name.

    Applies only to a new password; verifying a stored hash never calls it, so older passwords keep working.
    """
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        message = f"the password has {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters"
        raise PasswordPolicyError(message)
    if any(_is_hidden(char) for char in password):
        message = "the password must not contain control or invisible formatting characters"
        raise PasswordPolicyError(message)
    if user_name and password.casefold() == user_name.casefold():
        message = "the password must differ from the account name"
        raise PasswordPolicyError(message)
    if is_common_password(password):
        message = "the password is too common"
        raise PasswordPolicyError(message)
    if not has_required_character_classes(password):
        message = "the password needs 3 of: uppercase, lowercase, digit, special character"
        raise PasswordPolicyError(message)


def _is_hidden(char: str) -> bool:
    category = unicodedata.category(char)
    return category == _CONTROL_CATEGORY or (category == _FORMAT_CATEGORY and char not in _ALLOWED_FORMAT_CHARACTERS)


def hash_password(password: str, parameters: PasswordParameters | None = None) -> str:
    iterations = (parameters or PasswordParameters()).iterations
    salt = secrets.token_bytes(SALT_BYTES)
    return _format(iterations, salt, _derive(password, salt, iterations))


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check against a stored hash; False for anything that is not a valid hash."""
    parsed = _parse(stored)
    if parsed is None:
        return False
    iterations, salt, expected = parsed
    return hmac.compare_digest(_derive(password, salt, iterations), expected)


def needs_rehash(stored: str, parameters: PasswordParameters | None = None) -> bool:
    parsed = _parse(stored)
    return parsed is None or parsed[0] < (parameters or PasswordParameters()).iterations


def dummy_hash(parameters: PasswordParameters | None = None) -> str:
    """A valid hash of an unguessable value; verifying against it spends the time of a real check."""
    return hash_password(secrets.token_urlsafe(24), parameters)


def _derive(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations, dklen=KEY_BYTES)


def _format(iterations: int, salt: bytes, key: bytes) -> str:
    return "$".join(
        (SCHEME, str(iterations), base64.b64encode(salt).decode("ascii"), base64.b64encode(key).decode("ascii"))
    )


def _parse(stored: str) -> tuple[int, bytes, bytes] | None:
    fields = stored.split("$")
    if len(fields) != _FIELDS or fields[0] != SCHEME:
        return None
    try:
        iterations = int(fields[1])
        salt = base64.b64decode(fields[2], validate=True)
        key = base64.b64decode(fields[3], validate=True)
    except ValueError, binascii.Error:
        return None
    if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS or len(salt) < SALT_BYTES or len(key) != KEY_BYTES:
        return None
    return iterations, salt, key
