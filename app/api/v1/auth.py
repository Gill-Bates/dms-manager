#!/usr/bin/env python3
#
# app/api/v1/auth.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Login and logout (Requirements 9.6, 24)."""

from __future__ import annotations

from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import APIRouter, Request, Response

from app.api.v1.deps import PrincipalDep, ServicesDep
from app.api.v1.me import me_response
from app.api.v1.models import LoginRequest, MeResponse
from app.auth.cookies import SESSION_COOKIE, session_cookie_options
from app.middleware.csrf import CSRF_COOKIE, csrf_token_for

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", summary="Sign in and start a session")
def login(body: LoginRequest, request: Request, response: Response, services: ServicesDep) -> MeResponse:
    """Check the credentials and set the session cookie; the answer names the signed-in account."""
    previous = request.cookies.get(SESSION_COOKIE)
    source = request.client.host if request.client else None
    result = services.auth.login(body.name, body.password, source_ip=source, previous_token=previous)
    secure = request.url.scheme == "https"
    response.set_cookie(
        value=result.token, **session_cookie_options(secure=secure, expires_at=result.expires_at, now=datetime.now(UTC))
    )
    # The page script reads this cookie and sends it back as X-CSRF-Token; it is bound to this session.
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token_for(request.app.state.session_key, result.token),
        samesite="strict",
        secure=secure,
        path="/",
    )
    return me_response(services, result.principal)


@router.post("/logout", status_code=HTTPStatus.NO_CONTENT, summary="End the session on the server")
def logout(request: Request, response: Response, services: ServicesDep, principal: PrincipalDep) -> None:
    """Invalidate the session token the request carries, whichever credential authenticated it."""
    token = request.cookies.get(SESSION_COOKIE)
    # The bearer key wins in current_principal; the cookie session would otherwise outlive this logout.
    if token:
        services.auth.logout(token, source_ip=principal.source_ip)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
