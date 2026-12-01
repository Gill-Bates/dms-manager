#!/usr/bin/env python3
#
# app/api/v1/users.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""App_Benutzer, roles, API keys and the Audit_Log (Requirements 23, 26.4, 42.12).

These are changes of the Management_Application_State: direct SQLite transactions without a Change_Set,
audited, with re-authentication for the security-critical ones.
"""

from __future__ import annotations

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.v1.deps import ActorDep, PrincipalDep, ServicesDep
from app.api.v1.errors import ApiError
from app.api.v1.models import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyList,
    ApiKeyUpdate,
    ApiKeyView,
    AuditEntry,
    AuditList,
    PasswordChange,
    RoleList,
    RolePermissions,
    RoleView,
    UserActive,
    UserCreate,
    UserList,
    UserRoleChange,
    UserView,
)
from app.audit.service import MAX_AUDIT_PAGE, AuditFilter
from app.auth.roles import CONFIGURABLE_ROLES, PERMISSION_USERS, Role
from app.auth.service import ApiKeyChange

router = APIRouter()


def _role(name: str) -> Role:
    try:
        return Role(name)
    except ValueError:
        message = f"Unknown role: {name}"
        raise ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, "unknown_role", message) from None


def _moment(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        message = "The timestamp is not an ISO 8601 date with a time zone."
        raise ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_time", message) from None


def _zoned_moment(text: str | None) -> datetime | None:
    moment = _moment(text)
    if moment is None:
        return None
    if moment.tzinfo is None:
        message = "The timestamp is not an ISO 8601 date with a time zone."
        raise ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_time", message)
    return moment.astimezone(UTC)


@router.get("/users", tags=["users"], summary="List the App_Benutzer")
def list_users(services: ServicesDep, principal: PrincipalDep) -> UserList:
    return UserList(items=[UserView.model_validate(user) for user in services.auth.list_users(principal)])


@router.post("/users", tags=["users"], status_code=HTTPStatus.CREATED, summary="Create an App_Benutzer")
def create_user(body: UserCreate, services: ServicesDep, principal: PrincipalDep) -> dict[str, int]:
    """Assigns a role, so it needs re-authentication of the acting user."""
    user_id = services.auth.create_user(
        principal, body.name, body.password, _role(body.role), reauth_password=body.reauth_password
    )
    return {"id": user_id}


@router.put("/users/{user_id}/role", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="Change a role")
def set_role(user_id: int, body: UserRoleChange, services: ServicesDep, principal: PrincipalDep) -> None:
    services.auth.set_user_role(principal, user_id, _role(body.role), reauth_password=body.reauth_password)


@router.put("/users/{user_id}/active", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="(De)activate")
def set_active(user_id: int, body: UserActive, services: ServicesDep, principal: PrincipalDep) -> None:
    """The last active Administrator cannot be deactivated; reactivation needs re-authentication."""
    services.auth.set_user_active(principal, user_id, active=body.active, reauth_password=body.reauth_password)


@router.put("/users/{user_id}/password", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="Change a password")
def change_password(user_id: int, body: PasswordChange, services: ServicesDep, principal: PrincipalDep) -> None:
    services.auth.change_password(principal, user_id, body.new_password, reauth_password=body.reauth_password)


@router.delete("/users/{user_id}", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="Remove an App_Benutzer")
def delete_user(user_id: int, services: ServicesDep, principal: PrincipalDep) -> None:
    """The last active Administrator cannot be removed."""
    services.auth.delete_user(principal, user_id)


@router.get("/roles", tags=["users"], summary="Permissions per role")
def list_roles(services: ServicesDep, actor: ActorDep) -> RoleList:
    services.auth.require(actor, PERMISSION_USERS)
    return RoleList(
        items=[RoleView(role=role.value, permissions=sorted(services.auth.permissions_of(role))) for role in Role]
    )


@router.put("/roles/{role}/permissions", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="Set permissions")
def set_permissions(role: str, body: RolePermissions, services: ServicesDep, principal: PrincipalDep) -> None:
    """Only Operator and Read_Only are configurable; the Administrator always holds every permission."""
    chosen = _role(role)
    if chosen not in CONFIGURABLE_ROLES:
        message = "Only Operator and Read_Only are configurable."
        raise ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, "role_not_configurable", message)
    services.auth.set_role_permissions(
        principal, chosen, frozenset(body.permissions), reauth_password=body.reauth_password
    )


@router.get("/api-keys", tags=["users"], summary="List the API keys")
def list_keys(services: ServicesDep, principal: PrincipalDep) -> ApiKeyList:
    """Role, expiry, last use and state; the key itself is never shown again."""
    return ApiKeyList(items=[ApiKeyView.model_validate(key) for key in services.auth.list_api_keys(principal)])


@router.post("/api-keys", tags=["users"], status_code=HTTPStatus.CREATED, summary="Create an API key")
def create_key(body: ApiKeyCreate, services: ServicesDep, principal: PrincipalDep) -> ApiKeyCreated:
    """The key is part of this answer once; only a digest is stored. Needs re-authentication by a session."""
    created = services.auth.create_api_key(
        principal,
        _role(body.role),
        label=body.label,
        expires_at=_moment(body.expires_at),
        reauth_password=body.reauth_password,
    )
    return ApiKeyCreated(
        key_id=created.key_id,
        key=created.plaintext,
        role=created.role.value,
        expires_at=None if created.expires_at is None else created.expires_at.isoformat(),
    )


@router.patch("/api-keys/{key_id}", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="Change an API key")
def update_key(key_id: int, body: ApiKeyUpdate, services: ServicesDep, principal: PrincipalDep) -> None:
    change = ApiKeyChange(role=None if body.role is None else _role(body.role), label=body.label, active=body.active)
    services.auth.update_api_key(principal, key_id, change, reauth_password=body.reauth_password)


@router.delete("/api-keys/{key_id}", tags=["users"], status_code=HTTPStatus.NO_CONTENT, summary="Remove an API key")
def delete_key(key_id: int, services: ServicesDep, principal: PrincipalDep) -> None:
    services.auth.delete_api_key(principal, key_id)


class AuditQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since: str | None = Field(default=None, max_length=40, description="ISO 8601 with time zone")
    until: str | None = Field(default=None, max_length=40, description="ISO 8601 with time zone")
    acting: str | None = Field(default=None, max_length=100)
    action: str | None = Field(default=None, max_length=100)
    change_set_id: int | None = None
    after_id: int | None = Field(default=None, ge=0, description="Return entries after this id (keyset paging)")
    limit: int = Field(default=MAX_AUDIT_PAGE, ge=1, le=MAX_AUDIT_PAGE)


@router.get("/audit", tags=["audit"], summary="Read the Audit_Log")
def audit(services: ServicesDep, actor: ActorDep, query: Annotated[AuditQuery, Query()]) -> AuditList:
    """Filtered by period, actor, action and Change_Set. No endpoint changes or deletes an entry."""
    selection = AuditFilter(
        _zoned_moment(query.since),
        _zoned_moment(query.until),
        query.acting,
        query.action,
        query.change_set_id,
        after_id=query.after_id,
        limit=query.limit,
    )
    entries = services.audit.query(actor, selection)
    # A full page may have a successor; the client follows next_after_id until it is null.
    next_after_id = entries[-1]["id"] if len(entries) == query.limit else None
    return AuditList(items=[AuditEntry.model_validate(entry) for entry in entries], next_after_id=next_after_id)
