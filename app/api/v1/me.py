#!/usr/bin/env python3
#
# app/api/v1/me.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The signed-in account and its Dashboard_Layout (Requirements 50.7 to 50.9, 42.12, 26.1).

Saving and resetting the layout are direct SQLite transactions without a Change_Set, audited, without
re-authentication (the layout is a Web_GUI preference, not a security setting).
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter, Response

from app.api.v1.deps import ActorDep, PrincipalDep, ServicesDep
from app.api.v1.errors import ApiError
from app.api.v1.models import (
    LayoutBody,
    LayoutPlacement,
    LayoutResponse,
    MeResponse,
    RequiredPasswordChange,
    ThemePreferenceBody,
    ThemePreferenceResponse,
)
from app.auth.cookies import SESSION_COOKIE
from app.auth.service import Principal
from app.container import Services
from app.middleware.csrf import CSRF_COOKIE
from app.services.tiles import LAYOUT_VERSION, Placement

router = APIRouter(prefix="/me", tags=["me"])


def me_response(services: Services, principal: Principal) -> MeResponse:
    return MeResponse(
        name=principal.name,
        role=principal.role.value,
        kind=principal.kind,
        permissions=sorted(services.auth.permissions_of(principal.role)),
        must_change_password=principal.must_change_password,
    )


def _user_id(principal: Principal) -> int:
    if principal.user_id is None:
        message = "This preference belongs to a signed-in user; API keys do not have one."
        raise ApiError(HTTPStatus.FORBIDDEN, "no_user", message)
    return principal.user_id


def _placements(placements: tuple[Placement, ...]) -> list[LayoutPlacement]:
    return [
        LayoutPlacement(id=item.id, x=item.x, y=item.y, w=item.w, h=item.h, hidden=item.hidden) for item in placements
    ]


@router.get("", summary="The signed-in account")
def whoami(services: ServicesDep, principal: PrincipalDep) -> MeResponse:
    """Name, role and permissions of the caller."""
    return me_response(services, principal)


@router.post(
    "/complete-required-change", status_code=HTTPStatus.NO_CONTENT, summary="Complete the initial password change"
)
def complete_required_password_change(
    body: RequiredPasswordChange, services: ServicesDep, principal: PrincipalDep, response: Response
) -> None:
    services.auth.complete_required_password_change(principal, body.new_password)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


@router.get("/dashboard-layout", summary="Read the Dashboard_Layout")
def read_layout(services: ServicesDep, principal: PrincipalDep) -> LayoutResponse:
    """The stored layout; the Standard_Layout when none is stored or the stored one is invalid."""
    resolved = services.layouts.load(_user_id(principal))
    return LayoutResponse(
        version=LAYOUT_VERSION, layout=_placements(resolved.placements), is_default=resolved.is_default
    )


@router.put("/dashboard-layout", summary="Save the Dashboard_Layout")
def save_layout(body: LayoutBody, services: ServicesDep, principal: PrincipalDep, actor: ActorDep) -> LayoutResponse:
    """Validate and store the layout; an invalid layout is answered with 422 and nothing is stored."""
    placements = services.layouts.save(
        actor, _user_id(principal), body.version, [item.model_dump() for item in body.layout]
    )
    return LayoutResponse(version=LAYOUT_VERSION, layout=_placements(placements), is_default=False)


@router.delete("/dashboard-layout", status_code=HTTPStatus.NO_CONTENT, summary="Reset to the Standard_Layout")
def reset_layout(services: ServicesDep, principal: PrincipalDep, actor: ActorDep) -> None:
    """Remove the stored layout; the Standard_Layout applies afterwards."""
    services.layouts.reset(actor, _user_id(principal))


@router.get("/theme", summary="Read the signed-in user's theme preference")
def read_theme(services: ServicesDep, principal: PrincipalDep) -> ThemePreferenceResponse:
    return ThemePreferenceResponse(theme=services.theme_preferences.get(_user_id(principal)))


@router.put("/theme", summary="Save the signed-in user's theme preference")
def save_theme(
    body: ThemePreferenceBody, services: ServicesDep, principal: PrincipalDep, actor: ActorDep
) -> ThemePreferenceResponse:
    theme = services.theme_preferences.save(actor, _user_id(principal), body.theme)
    return ThemePreferenceResponse(theme=theme)
