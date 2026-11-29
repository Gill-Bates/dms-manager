#!/usr/bin/env python3
#
# app/api/health.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Unauthenticated health endpoint; it reports only that the application runs (Requirement 22.2)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    """Liveness probe without authentication and without internal details."""
    return {"status": "ok"}
