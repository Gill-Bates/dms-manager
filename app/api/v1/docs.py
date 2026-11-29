#!/usr/bin/env python3
#
# app/api/v1/docs.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The OpenAPI document and the interactive API documentation (Requirements 9.2, 33.3).

Both need an authenticated caller: a session or an API key. The page loads only files of this
application: the style sheet and the library from `/static/vendor/swagger-ui/` and the initialization
from `/static/js/api-docs.js`. It has no inline script and no inline style, so the
enforced Content-Security-Policy admits it unchanged.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.api.v1.deps import PrincipalDep

router = APIRouter(include_in_schema=False)
SPEC_PATH = "/api/v1/openapi.json"

_PAGE = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DMS Manager API</title>
<link rel="stylesheet" href="/static/vendor/swagger-ui/swagger-ui.css">
</head>
<body>
<main id="swagger-ui" data-spec-url="{SPEC_PATH}"></main>
<script src="/static/vendor/swagger-ui/swagger-ui-bundle.js"></script>
<script src="/static/js/api-docs.js"></script>
</body>
</html>
"""


@router.get("/openapi.json")
def openapi_document(request: Request, _principal: PrincipalDep) -> JSONResponse:
    return JSONResponse(request.app.openapi())


@router.get("/docs")
def interactive_docs(_principal: PrincipalDep) -> HTMLResponse:
    return HTMLResponse(_PAGE)
