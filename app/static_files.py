#!/usr/bin/env python3
#
# app/static_files.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Static files with an explicit cache lifetime on top of the ETag that Starlette already sends."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

# Own CSS and JS carry no version in their URL, so they revalidate soon after a release; vendor files change rarely.
OWN_MAX_AGE_SECONDS = 300
VENDOR_MAX_AGE_SECONDS = 86400
_VENDOR_MARKERS = ("/vendor/", "/country-flags/")


class CachedStaticFiles(StaticFiles):
    def __init__(self, *, directory: str | os.PathLike[str] | Path, **kwargs: Any) -> None:
        super().__init__(directory=directory, **kwargs)

    def file_response(
        self, full_path: str | os.PathLike[str], stat_result: os.stat_result, scope: Scope, status_code: int = 200
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        vendor = any(marker in scope["path"] for marker in _VENDOR_MARKERS)
        age = VENDOR_MAX_AGE_SECONDS if vendor else OWN_MAX_AGE_SECONDS
        response.headers["Cache-Control"] = f"public, max-age={age}, must-revalidate"
        return response
