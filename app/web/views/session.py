#!/usr/bin/env python3
#
# app/web/views/session.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Login page, logout and the Pending-Changes indicator of the layout (Requirement 24, 32.13)."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.api.v1.deps import ServicesDep, client_ip
from app.auth.cookies import SESSION_COOKIE, session_cookie_options
from app.auth.service import AuthError, AuthErrorCode, Principal
from app.middleware.csrf import CSRF_COOKIE, csrf_token_for
from app.web.support import (
    FRAGMENT_HEADER,
    HOME_URL,
    LOGIN_URL,
    REQUIRED_CHANGE_URL,
    TEMPLATES,
    Ctx,
    first,
    form_values,
    pending_count,
    raw_value,
    render,
)

router = APIRouter()
# A name no browser or password manager autofills; only a script that fills every field sends a value.
HONEYPOT_FIELD = "contact_reference"


def _login_page(
    request: Request, message: str | None, status: int = HTTPStatus.OK, headers: dict[str, str] | None = None
) -> HTMLResponse:
    """The full page, or only the error notice when htmx submitted the form."""
    context = {"page_title": "Sign in", "navigation_items": [], "user": None, "pending": None, "error": message}
    headers = {"Cache-Control": "no-store", **(headers or {})}
    template = "web/login.html"
    if message and request.headers.get("HX-Request"):
        template = "web/login_error.html"
        headers[FRAGMENT_HEADER] = "1"
    return TEMPLATES.TemplateResponse(request, template, context, status_code=status, headers=headers)


def _refused_page(request: Request, error: AuthError) -> HTMLResponse:
    if error.code is AuthErrorCode.LOCKED and error.retry_after is not None:
        seconds = max(1, math.ceil(error.retry_after.total_seconds()))
        return _login_page(request, error.message, HTTPStatus.TOO_MANY_REQUESTS, {"Retry-After": str(seconds)})
    return _login_page(request, error.message, HTTPStatus.UNAUTHORIZED)


def _landing_url(principal: Principal) -> str:
    return REQUIRED_CHANGE_URL if principal.must_change_password else HOME_URL


@router.get("/login", response_model=None)
def login_page(request: Request, services: ServicesDep) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    principal = services.auth.authenticate_session(token)
    if principal is not None:
        return RedirectResponse(_landing_url(principal), status_code=HTTPStatus.SEE_OTHER)
    response = _login_page(request, None)
    if token:
        # A dead session cookie would make the CSRF check refuse the plain form post.
        response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.post("/login", response_model=None)
async def login(request: Request, services: ServicesDep) -> Response:
    values = await form_values(request)
    source = client_ip(request)
    name = first(values, "name")
    try:
        if raw_value(values, HONEYPOT_FIELD):
            await run_in_threadpool(services.auth.refuse_automated_login, name, source_ip=source)
        result = await run_in_threadpool(
            services.auth.login,
            name,
            raw_value(values, "password"),
            source_ip=source,
            previous_token=request.cookies.get(SESSION_COOKIE),
        )
    except AuthError as error:
        return await run_in_threadpool(_refused_page, request, error)
    secure = request.url.scheme == "https"
    target = _landing_url(result.principal)
    if request.headers.get("HX-Request"):
        response = Response(status_code=HTTPStatus.NO_CONTENT, headers={"HX-Redirect": target})
    else:
        response = RedirectResponse(target, status_code=HTTPStatus.SEE_OTHER)
    response.set_cookie(
        value=result.token, **session_cookie_options(secure=secure, expires_at=result.expires_at, now=datetime.now(UTC))
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token_for(request.app.state.session_key, result.token),
        samesite="strict",
        secure=secure,
        path="/",
    )
    return response


@router.post("/logout")
def logout(request: Request, ctx: Ctx) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        ctx.services.auth.logout(token, source_ip=ctx.principal.source_ip)
    response = Response(status_code=HTTPStatus.NO_CONTENT, headers={"HX-Redirect": LOGIN_URL})
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return response


def _password_form(request: Request, errors: dict[str, str]) -> Response:
    """The form fragment with its field errors; nothing was changed."""
    return TEMPLATES.TemplateResponse(
        request,
        "web/change_password_form.html",
        {"errors": errors},
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/change-password")
def change_password_page(request: Request, ctx: Ctx) -> Response:
    if not ctx.principal.must_change_password:
        return RedirectResponse(HOME_URL, status_code=HTTPStatus.SEE_OTHER)
    return TEMPLATES.TemplateResponse(request, "web/change_password.html", {})


@router.post("/change-password")
async def complete_required_password_change(request: Request, ctx: Ctx) -> Response:
    if not ctx.principal.must_change_password:
        return RedirectResponse(HOME_URL, status_code=HTTPStatus.SEE_OTHER)
    values = await form_values(request)
    password = raw_value(values, "new_password")
    if password != raw_value(values, "confirm_password"):
        return _password_form(request, {"confirm_password": "The passwords do not match."})
    try:
        await run_in_threadpool(ctx.services.auth.complete_required_password_change, ctx.principal, password)
    except AuthError as error:
        field = "new_password" if error.code is AuthErrorCode.INVALID_INPUT else "form"
        return _password_form(request, {field: error.message[:1].upper() + error.message[1:]})
    response = Response(status_code=HTTPStatus.NO_CONTENT, headers={"HX-Redirect": LOGIN_URL})
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return response


@router.get("/fragments/pending-changes")
def pending_fragment(ctx: Ctx) -> HTMLResponse:
    return render(ctx, "layout/pending.html", {"pending_count": pending_count(ctx)})
