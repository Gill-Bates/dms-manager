#!/usr/bin/env python3
#
# app/middleware/csrf.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""CSRF protection: signed double-submit cookie plus Origin check (Requirements 25.1, 25.2).

A state-changing request (not GET, HEAD, OPTIONS, TRACE) that carries the session cookie needs

* an `Origin` header whose scheme, host and port match the request (scheme from the connection, resolved
  against trusted proxies before this middleware runs, plus the `Host` header) or an allowed origin, and
* the header `X-CSRF-Token` equal to the cookie `dms_csrf` and to the token expected for that session.

The expected token is an HMAC-SHA256 over the session cookie value with the session signing key, so a
token is bound to one session and cannot be set by an attacker who can write cookies but does not know
the key. The cookie is readable by the page's script on purpose (HTMX copies it into the header); it
is `SameSite=Strict` and `Secure` over HTTPS. A request without a session cookie is not
session-authenticated: API-key calls need no token, and a login request is checked for a foreign
`Origin` only. Forms that cannot set a header are not supported; the Web_GUI uses HTMX and `fetch`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterable
from http import HTTPStatus
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.cookies import SESSION_COOKIE
from app.middleware.responses import error_response
from app.middleware.security_headers import CSP_REPORT_PATH

CSRF_COOKIE = "dms_csrf"
CSRF_HEADER = "x-csrf-token"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
_DOMAIN = b"dms-manager csrf token v1"
_MIN_SECRET_BYTES = 16


def csrf_token_for(secret: bytes, session_value: str) -> str:
    """The token expected for the session cookie value."""
    digest = hmac.new(secret, _DOMAIN + b"|" + session_value.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class CsrfMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        secret: bytes,
        allowed_origins: Iterable[str] = (),
        exempt_paths: Iterable[str] = (CSP_REPORT_PATH,),
    ) -> None:
        if len(secret) < _MIN_SECRET_BYTES:
            message = "the CSRF secret is too short"
            raise ValueError(message)
        self._app = app
        self._secret = secret
        self._allowed = frozenset(origin.casefold().rstrip("/") for origin in allowed_origins)
        self._exempt = frozenset(exempt_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        session = request.cookies.get(SESSION_COOKIE)
        if scope["method"] in _SAFE_METHODS or scope["path"] in self._exempt:
            await self._app(scope, receive, self._with_cookie(send, scope, request, session))
            return
        failure = self._check(request, session)
        if failure is not None:
            response = error_response(HTTPStatus.FORBIDDEN, "csrf_failed", failure)
            await response(scope, receive, send)
            return
        await self._app(scope, receive, self._with_cookie(send, scope, request, session))

    def _check(self, request: Request, session: str | None) -> str | None:
        origin_problem = self._origin_problem(request, required=session is not None)
        if origin_problem is not None:
            return origin_problem
        if session is None:
            return None
        sent = request.headers.get(CSRF_HEADER, "").encode()
        cookie = request.cookies.get(CSRF_COOKIE, "").encode()
        expected = csrf_token_for(self._secret, session).encode()
        if not sent or not hmac.compare_digest(sent, cookie) or not hmac.compare_digest(sent, expected):
            return "the CSRF token is missing or invalid"
        return None

    def _origin_problem(self, request: Request, *, required: bool) -> str | None:
        headers = request.headers
        supplied = headers.get("origin")
        if supplied is None:
            return "the Origin header is missing" if required else None
        origin = _origin_of(supplied)
        if origin is None:
            return "the Origin header is invalid"
        if origin in self._allowed:
            return None
        host = headers.get("host", "")
        target = _origin_key(f"{request.url.scheme}://{host}") if host else None
        if target is None or _origin_key(origin) != target:
            return "the Origin does not match the host"
        return None

    def _with_cookie(self, send: Send, scope: Scope, request: Request, session: str | None) -> Send:
        """Set the token cookie on a response when the client has a session and no valid token cookie yet."""
        if session is None:
            return send
        expected = csrf_token_for(self._secret, session)
        if hmac.compare_digest(request.cookies.get(CSRF_COOKIE, "").encode(), expected.encode()):
            return send
        secure = "; Secure" if scope.get("scheme") in {"https", "wss"} else ""

        async def cookie_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.append("Set-Cookie", f"{CSRF_COOKIE}={expected}; Path=/; SameSite=Strict{secure}")
            await send(message)

        return cookie_send


def _origin_of(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and parts.port != 0
            and parts.username is None
            and not (parts.path or parts.query or parts.fragment)
            and not any(char.isspace() for char in url)
        )
    except ValueError:
        return None
    return f"{parts.scheme}://{parts.netloc}".casefold() if valid else None


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_key(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url.casefold())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port or _DEFAULT_PORTS[parts.scheme]


__all__ = ["CSRF_COOKIE", "CSRF_HEADER", "CsrfMiddleware", "csrf_token_for"]
