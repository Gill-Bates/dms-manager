#!/usr/bin/env python3
#
# app/middleware/responses.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Error responses of the middleware in the unified error format (Requirement 9.5)."""

from __future__ import annotations

import uuid
from http import HTTPStatus
from typing import Any

from starlette.responses import JSONResponse


def error_response(
    status: HTTPStatus,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    """Code, message and correlation id (and optional details); the correlation id is also sent as a header."""
    correlation_id = uuid.uuid4().hex
    body: dict[str, Any] = {"code": code, "message": message, "correlation_id": correlation_id}
    if details:
        body["details"] = details
    return JSONResponse(
        body,
        status_code=int(status),
        headers={"X-Correlation-ID": correlation_id, **(headers or {})},
    )
