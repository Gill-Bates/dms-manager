#!/usr/bin/env python3
#
# app/middleware/body_limit.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Request body limit with HTTP 413 (Requirement 25.6).

A declared `Content-Length` above the limit is refused before the body is read. A body without it
(chunked) is counted while the application reads it: passing the limit ends in 413 only if no response
has started yet, and a body the application never reads is not counted.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.middleware.responses import error_response

DEFAULT_MAX_BODY_BYTES = 1024 * 1024
_CLOSE = {"Connection": "close"}


class _BodyTooLargeError(Exception):
    """Raised into the application while it reads a body past the limit."""


class BodyLimitMiddleware:
    def __init__(
        self, app: ASGIApp, *, max_bytes: int = DEFAULT_MAX_BODY_BYTES, path_limits: Mapping[str, int] | None = None
    ) -> None:
        if max_bytes < 1:
            message = "the body limit is at least 1 byte"
            raise ValueError(message)
        self._app = app
        self._max_bytes = max_bytes
        self._path_limits = dict(path_limits or {})

    def _limit_for(self, path: str) -> int:
        return self._path_limits.get(path, self._max_bytes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        limit = self._limit_for(scope["path"])
        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            if not declared.isascii() or not declared.isdigit():
                response = error_response(HTTPStatus.BAD_REQUEST, "bad_request", "invalid Content-Length", _CLOSE)
                await response(scope, receive, send)
                return
            # Compare lengths first: int() refuses digit strings beyond sys.int_info's conversion limit.
            digits = declared.lstrip("0") or "0"
            if len(digits) > len(str(limit)) or int(digits) > limit:
                await self._too_large(scope, receive, send, limit)
                return
        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLargeError
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self._app(scope, counting_receive, tracking_send)
        except _BodyTooLargeError:
            if started:
                raise
            await self._too_large(scope, receive, send, limit)

    @staticmethod
    async def _too_large(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        message = f"the request body exceeds {limit} bytes"
        response = error_response(HTTPStatus.CONTENT_TOO_LARGE, "body_too_large", message, _CLOSE)
        await response(scope, receive, send)
