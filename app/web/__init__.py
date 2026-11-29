#!/usr/bin/env python3
#
# app/web/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Web_GUI: server-rendered views with HTMX partial updates over the same Service_Layer as the API."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.web.support import (
    HOME_URL,
    LoginRequiredError,
    PasswordChangeRequiredError,
    login_required_handler,
    password_change_required_handler,
)
from app.web.views import build_router


def install(app: FastAPI) -> None:
    """Mount the views and the redirect to the login page for requests without a session."""
    app.add_exception_handler(LoginRequiredError, login_required_handler)
    app.add_exception_handler(PasswordChangeRequiredError, password_change_required_handler)
    app.include_router(build_router())
    app.add_api_route("/", home, include_in_schema=False)


def home() -> RedirectResponse:
    return RedirectResponse(HOME_URL, status_code=303)
