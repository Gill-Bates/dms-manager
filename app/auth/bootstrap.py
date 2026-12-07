#!/usr/bin/env python3
#
# app/auth/bootstrap.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Private storage and terminal display for the one-time initial administrator credential."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import TextIO

CREDENTIAL_FILE = ".bootstrap-admin-credentials"
_MAX_FILE_BYTES = 1024
_PRIVATE_MODE = 0o600
_VOWELS = "aeiou"
_CONSONANTS = "bcdfghjklmnpqrstvwxyz"
_SPECIALS = "!?#$%&*+-=@"


def generate_initial_password() -> str:
    """A short, typeable one-time password such as 'Tujoza47!'; the first login forces a change."""
    letters = "".join(secrets.choice(_CONSONANTS) + secrets.choice(_VOWELS) for _ in range(3))
    return f"{letters.capitalize()}{secrets.randbelow(100):02d}{secrets.choice(_SPECIALS)}"


def _sync_directory(directory: Path) -> None:
    """Make the rename durable; without it a crash can lose the directory entry of a committed account."""
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def store(path: Path, username: str, password: str) -> bool:
    """Persist the pending credential atomically in a private file, returning False if storage fails."""
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE_MODE)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"username": username, "password": password}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        temporary.replace(path)
        _sync_directory(path.parent)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        return False
    return True


def load(path: Path) -> tuple[str, str] | None:
    """Read a credential only from a private regular file owned by this service user."""
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > _MAX_FILE_BYTES:
            return None
        if hasattr(os, "geteuid") and (metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077):
            return None
        with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
            descriptor = -1
            value = json.load(stream)
    except OSError, UnicodeError, ValueError, TypeError:
        return None
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not isinstance(value, dict):
        return None
    username, password = value.get("username"), value.get("password")
    return (username, password) if isinstance(username, str) and isinstance(password, str) else None


def discard(path: Path) -> None:
    """Remove the pending credential after it is no longer valid."""
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def display(username: str, password: str, stream: TextIO | None = None) -> None:
    """Show the credential on the startup terminal at every start until changed, never via logging."""
    stream = sys.stdout if stream is None else stream
    stream.write(
        "\n"
        "======================================================================\n"
        " DMS Manager initial administrator\n"
        f"   Username: {username}\n"
        f"   Password: {password}\n"
        " Sign in and change this password before using the application.\n"
        "======================================================================\n"
    )
    stream.flush()


__all__ = ["CREDENTIAL_FILE", "discard", "display", "generate_initial_password", "load", "store"]
