#!/usr/bin/env python3
#
# app/api/csp_report.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Report endpoint of the Report-Only Content-Security-Policy (Requirement 25.8, design C.7).

Browsers post violation reports here without credentials. The endpoint accepts a small body, writes
one sanitized log line per report, at most ten per request (directive, blocked origin, document path; no
credentials, query strings or script samples) and answers 204. It stores nothing and changes nothing.
"""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response

from app.middleware.security_headers import CSP_REPORT_PATH

router = APIRouter(tags=["security"])
logger = logging.getLogger(__name__)

MAX_REPORT_BYTES = 16 * 1024
_ACCEPTED_TYPES = frozenset({"application/csp-report", "application/reports+json", "application/json"})
_FIELD_LENGTH = 120


def _clean(value: Any) -> str:
    """One bounded printable token; a URL keeps scheme, host, port and path, never credentials or query."""
    text = str(value) if value is not None else ""
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return "[unparsable]"
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if port is not None:
        host = f"{host}:{port}"
    prefix = f"{parts.scheme}:" if parts.scheme else ""
    text = f"{prefix}//{host}{parts.path}" if parts.netloc else f"{prefix}{parts.path}"
    printable = "".join(char if char.isprintable() else " " for char in text)
    return printable[:_FIELD_LENGTH]


def summarize(payload: Any) -> list[dict[str, str]]:
    """The reports of a `csp-report` object or a `reports+json` list as short, sanitized dictionaries."""
    items = payload if isinstance(payload, list) else [payload]
    summaries = []
    for item in items:
        if not isinstance(item, dict):
            continue
        body = item.get("csp-report") or item.get("body") or item
        if not isinstance(body, dict):
            continue
        directive = body.get("effective-directive") or body.get("effectiveDirective") or body.get("violated-directive")
        summaries.append(
            {
                "directive": _clean(directive or body.get("violatedDirective")),
                "blocked": _clean(body.get("blocked-uri") or body.get("blockedURL")),
                "document": _clean(body.get("document-uri") or body.get("documentURL")),
            }
        )
    return summaries


@router.post(CSP_REPORT_PATH, status_code=HTTPStatus.NO_CONTENT, include_in_schema=False)
async def receive_report(request: Request) -> Response:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().casefold()
    if content_type not in _ACCEPTED_TYPES:
        return Response(status_code=HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > MAX_REPORT_BYTES:
            return Response(status_code=HTTPStatus.CONTENT_TOO_LARGE)
    try:
        payload = json.loads(body)
    except ValueError:
        return Response(status_code=HTTPStatus.BAD_REQUEST)
    for summary in summarize(payload)[:10]:
        logger.warning(
            "CSP report-only violation: directive=%s blocked=%s document=%s",
            summary["directive"],
            summary["blocked"],
            summary["document"],
        )
    return Response(status_code=HTTPStatus.NO_CONTENT)
