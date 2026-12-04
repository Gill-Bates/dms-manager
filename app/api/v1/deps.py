#!/usr/bin/env python3
#
# app/api/v1/deps.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Request dependencies: the services, authentication by session or API key and the simulation mark.

Authentication here only identifies the caller; every service call checks the permission itself, so a
route can never skip it (Requirement 8.2, 23.5).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Request, Response
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer

from app.api.v1.errors import SIMULATED_HEADER, ApiError
from app.auth.cookies import SESSION_COOKIE
from app.auth.service import Principal
from app.container import Services
from app.services.ports import Actor
from app.services.service_profile import ServiceProfileDependencies, ServiceProfileService
from app.services.start_adoption import (
    AdoptionDependencies,
    MailServerDependencies,
    MailServerSettingsService,
    StartAdoptionService,
)

_session_scheme = APIKeyCookie(name=SESSION_COOKIE, auto_error=False, scheme_name="session")
_key_scheme = HTTPBearer(auto_error=False, scheme_name="api_key", description="API key, sent as a bearer token")
NOT_AUTHENTICATED = "Authentication required."


@dataclass(frozen=True)
class MailServer:
    adoption: StartAdoptionService
    settings: MailServerSettingsService
    service_profile: ServiceProfileService


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]

_mail_server_lock = threading.Lock()


def get_mail_server(request: Request, services: ServicesDep) -> MailServer:
    """The adoption service and the shared read case of the mail server settings, built once per application."""
    with _mail_server_lock:
        existing: MailServer | None = getattr(request.app.state, "mail_server", None)
        if existing is None:
            registry = services.staging.registry
            adoption = StartAdoptionService(
                AdoptionDependencies(
                    database=services.database,
                    registry=registry,
                    adapter=services.adapter,
                    permissions=services.auth,
                    audit=services.audit_log,
                    writing=services.engine.start_write_running,
                )
            )
            settings = MailServerSettingsService(
                MailServerDependencies(registry, services.staging, adoption, services.auth)
            )
            profile = ServiceProfileService(
                ServiceProfileDependencies(registry, services.staging, adoption, services.auth)
            )
            existing = request.app.state.mail_server = MailServer(adoption, settings, profile)
        return existing


MailServerDep = Annotated[MailServer, Depends(get_mail_server)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def current_principal(
    request: Request,
    services: ServicesDep,
    session: Annotated[str | None, Depends(_session_scheme)] = None,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_key_scheme)] = None,
) -> Principal:
    """The authenticated caller; an API key in the header wins over a session cookie."""
    source = client_ip(request)
    principal = None
    if bearer is not None:
        principal = services.auth.authenticate_api_key(bearer.credentials, source_ip=source)
    elif session is not None:
        principal = services.auth.authenticate_session(session, source_ip=source)
    if principal is None:
        raise ApiError(HTTPStatus.UNAUTHORIZED, "unauthenticated", NOT_AUTHENTICATED)
    if principal.must_change_password and not _password_change_path_allowed(request):
        raise ApiError(
            HTTPStatus.PRECONDITION_REQUIRED,
            "password_change_required",
            "Change the initial password before using the application.",
        )
    request.state.principal = principal
    return principal


def _password_change_path_allowed(request: Request) -> bool:
    if request.method == "GET" and request.url.path == "/api/v1/me":
        return True
    return request.method == "POST" and request.url.path in {
        "/api/v1/auth/logout",
        "/api/v1/me/complete-required-change",
    }


PrincipalDep = Annotated[Principal, Depends(current_principal)]


def current_actor(principal: PrincipalDep) -> Actor:
    return principal.actor


ActorDep = Annotated[Actor, Depends(current_actor)]


def mark_simulated(request: Request, response: Response, services: ServicesDep) -> bool:
    """Label the answer as simulated while the adapter is a simulation (Requirement 33.5, 47.8)."""
    simulated = bool(services.adapter.simulated)
    request.state.dms_simulated = simulated
    if simulated:
        response.headers[SIMULATED_HEADER] = "true"
    return simulated


SimulatedDep = Annotated[bool, Depends(mark_simulated)]
