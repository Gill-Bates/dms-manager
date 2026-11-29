#!/usr/bin/env python3
#
# app/auth/cookies.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Attributes of the session cookie (Requirement 24.2): HttpOnly, Secure over HTTPS, SameSite=Strict."""

from __future__ import annotations

from datetime import datetime
from typing import Any

SESSION_COOKIE = "dms_session"


def session_cookie_options(*, secure: bool, expires_at: datetime, now: datetime) -> dict[str, Any]:
    """Keyword arguments for `Response.set_cookie`; `secure` follows the scheme the client used."""
    return {
        "key": SESSION_COOKIE,
        "httponly": True,
        "secure": secure,
        "samesite": "strict",
        "path": "/",
        "max_age": max(0, int((expires_at - now).total_seconds())),
    }
