#!/usr/bin/env python3
#
# app/startup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Start-up checks that refuse to start the application (Requirement 27.5)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

SESSION_KEY_ENV = "DMS_MANAGER_SESSION_KEY"
SESSION_KEY_FILE_ENV = "DMS_MANAGER_SESSION_KEY_FILE"
SECRETS_DIR_ENV = "DMS_MANAGER_SECRETS_DIR"
SESSION_KEY_NAME = "session-key"
MIN_SESSION_KEY_LENGTH = 32
MIN_DISTINCT_KEY_CHARACTERS = 10
_MAX_KEY_FILE_BYTES = 4096
MAX_PORT = 65535


class StartupError(RuntimeError):
    """The application must not start; the message names the missing or invalid setting."""

    @classmethod
    def ambiguous_key(cls) -> StartupError:
        return cls(f"set only one of {SESSION_KEY_ENV} and {SESSION_KEY_FILE_ENV}")

    @classmethod
    def missing_key(cls) -> StartupError:
        return cls(f"no session signing key: set {SESSION_KEY_ENV} or {SESSION_KEY_FILE_ENV}")

    @classmethod
    def weak_key(cls) -> StartupError:
        return cls(f"the session signing key must use at least {MIN_DISTINCT_KEY_CHARACTERS} distinct characters")

    @classmethod
    def short_key(cls) -> StartupError:
        return cls(f"the session signing key must have at least {MIN_SESSION_KEY_LENGTH} characters")

    @classmethod
    def oversized_key_file(cls) -> StartupError:
        return cls(f"{SESSION_KEY_FILE_ENV} points to a file larger than {_MAX_KEY_FILE_BYTES} bytes")

    @classmethod
    def undecodable_key_file(cls) -> StartupError:
        return cls.unreadable_key_file("the file is not valid UTF-8 text")

    @classmethod
    def unreadable_key_file(cls, reason: str) -> StartupError:
        return cls(f"cannot read the session key file named by {SESSION_KEY_FILE_ENV}: {reason}")


def load_session_key(environ: Mapping[str, str]) -> bytes:
    """Read the session signing key from the environment or a secret file; refuse to start without one."""
    inline = environ.get(SESSION_KEY_ENV, "").strip()
    file_name = environ.get(SESSION_KEY_FILE_ENV, "")
    secrets_dir = environ.get(SECRETS_DIR_ENV, "")
    if not inline and not file_name and secrets_dir:
        # Installations that bring the key through the environment keep working; the directory is the fallback.
        file_name = str(Path(secrets_dir) / SESSION_KEY_NAME)
    if inline and file_name:
        raise StartupError.ambiguous_key()
    if inline:
        key = inline
    elif file_name:
        key = _read_secret_file(Path(file_name))
    else:
        raise StartupError.missing_key()
    if len(key) < MIN_SESSION_KEY_LENGTH:
        raise StartupError.short_key()
    if len(set(key)) < MIN_DISTINCT_KEY_CHARACTERS:
        raise StartupError.weak_key()
    return key.encode()


def _read_secret_file(path: Path) -> str:
    try:
        if path.stat().st_size > _MAX_KEY_FILE_BYTES:
            raise StartupError.oversized_key_file()
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise StartupError.unreadable_key_file(exc.strerror) from exc
    except UnicodeDecodeError as exc:
        raise StartupError.undecodable_key_file() from exc


def parse_port(name: str, text: str) -> int:
    """The TCP port in ``text`` (ASCII digits only); anything else is a StartupError naming ``name``."""
    digits = text.lstrip("0")
    if text.isascii() and text.isdigit() and digits and len(digits) <= len(str(MAX_PORT)) and int(digits) <= MAX_PORT:
        return int(digits)
    message = f"{name} must be a port number between 1 and {MAX_PORT}"
    raise StartupError(message)
