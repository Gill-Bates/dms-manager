#!/usr/bin/env python3
#
# app/middleware/security_headers.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Security headers on every response (Requirements 25.3, 25.7, 25.8).

Content-Security-Policy follows option A of design C.7: `script-src 'self'` and `style-src 'self'`
without `unsafe-inline` and `unsafe-eval`, no `style` attributes or `<style>` blocks in templates.
Chart.js and GridStack.js set styles through the CSSOM, which CSP level 3 does not count as inline
style; that is not yet confirmed for the target browsers. For the prototype phase an identically
worded `Content-Security-Policy-Report-Only` header names a report endpoint, so a violation by those
libraries shows up there while the enforcing policy stays strict.

It wraps every application middleware; only the proxy header resolution and the peer recorder sit outside it. It also
dresses the answers of the other middleware (403, 413, 429), unknown paths and an
unhandled error, for which it sends a bare 500 instead of letting the server do it.
"""

from __future__ import annotations

import logging
from http import HTTPStatus

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.middleware.responses import error_response

CSP_REPORT_PATH = "/csp-report"

_ENFORCED_DIRECTIVES = (
    ("default-src", "'self'"),
    ("script-src", "'self'"),
    ("style-src", "'self'"),
    ("img-src", "'self' data:"),
    ("font-src", "'self'"),
    ("connect-src", "'self'"),
    ("object-src", "'none'"),
    ("base-uri", "'self'"),
    ("form-action", "'self'"),
    ("frame-ancestors", "'none'"),
)

STATIC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}

logger = logging.getLogger(__name__)


def enforced_policy() -> str:
    return "; ".join(f"{name} {value}" for name, value in _ENFORCED_DIRECTIVES)


def report_only_policy(report_uri: str = CSP_REPORT_PATH) -> str:
    """The enforced policy word for word plus the report endpoint."""
    return f"{enforced_policy()}; report-uri {report_uri}"


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, report_uri: str = CSP_REPORT_PATH) -> None:
        self._app = app
        self._headers = {
            **STATIC_HEADERS,
            "Content-Security-Policy": enforced_policy(),
            "Content-Security-Policy-Report-Only": report_only_policy(report_uri),
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def dressed_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in self._headers.items():
                    headers[name] = value
            await send(message)

        try:
            await self._app(scope, receive, dressed_send)
        except Exception:
            logger.exception("unhandled error while serving %s", scope.get("path", ""))
            if started:
                raise
            response = error_response(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "internal error")
            await response(scope, receive, dressed_send)
