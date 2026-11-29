#!/usr/bin/env python3
#
# app/api/v1/models.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Request and response models of the Management_API; they use Canonical_Domain_Model keys only (Requirement 39.3)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints

from app.adapters.contract import ServiceState
from app.schemas.domain import Address, Alias, DkimStatus, Domain, DomainName, Mailbox
from app.services.dms_views import CapabilityStatus
from app.services.theme_preference import ThemeChoice

Name = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Secret = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class Body(BaseModel):
    """Request bodies reject unknown fields."""

    model_config = ConfigDict(extra="forbid")


class DmsResponse(BaseModel):
    """Base of every answer that comes from or acts on DMS: the simulation mark and the capability status."""

    simulated: bool = Field(description="True while the answer comes from the simulated adapter")
    capability: CapabilityStatus | None = None


class DomainList(DmsResponse):
    items: list[Domain]
    total: int


class MailboxList(DmsResponse):
    items: list[Mailbox]
    total: int


class AliasList(DmsResponse):
    items: list[Alias]
    total: int


class QuotaTarget(BaseModel):
    address: Address
    limit_bytes: int | None = Field(description="Target limit; null means no limit")


class QuotaList(DmsResponse):
    items: list[QuotaTarget]
    total: int


class QuotaUsageResponse(DmsResponse):
    address: Address
    used_bytes: int | None


class DkimResponse(DmsResponse):
    dkim: DkimStatus


class ServiceList(DmsResponse):
    items: list[ServiceState]


class SpamStatisticsResponse(DmsResponse):
    scanned: int | None
    actions: dict[str, int]


class LogResponse(DmsResponse):
    category: str
    page: int
    page_size: int
    total: int
    lines: list[str]
    truncated: bool = Field(description="The adapter returned its line limit; older lines are not included")


class CapabilityList(DmsResponse):
    items: list[CapabilityStatus]


class LoginRequest(Body):
    name: Name
    password: Secret


class MeResponse(BaseModel):
    name: str
    role: str
    kind: str
    permissions: list[str]
    must_change_password: bool = False


class RequiredPasswordChange(Body):
    new_password: Secret


class LayoutPlacement(Body):
    id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    x: StrictInt
    y: StrictInt
    w: StrictInt
    h: StrictInt
    hidden: StrictBool = False


class LayoutBody(Body):
    version: StrictInt
    layout: list[LayoutPlacement] = Field(max_length=64)


class LayoutResponse(BaseModel):
    version: int
    layout: list[LayoutPlacement]
    is_default: bool


class ThemePreferenceBody(Body):
    theme: ThemeChoice


class ThemePreferenceResponse(BaseModel):
    theme: ThemeChoice


class TileResponse(BaseModel):
    id: str
    title: str
    kind: str
    source: str
    state: str
    reason: str
    simulated: bool
    value: dict[str, Any] | None = Field(description="Present only when the state is verfügbar or simuliert")


class TileList(BaseModel):
    items: list[TileResponse]


class UserCreate(Body):
    name: Name
    password: Secret
    role: str
    reauth_password: Secret | None = None


class UserRoleChange(Body):
    role: str
    reauth_password: Secret | None = None


class UserActive(Body):
    active: StrictBool


class PasswordChange(Body):
    new_password: Secret
    reauth_password: Secret | None = None


class UserView(BaseModel):
    id: int
    name: str
    role: str
    active: bool


class UserList(BaseModel):
    items: list[UserView]


class ApiKeyCreate(Body):
    role: str
    label: Annotated[str, StringConstraints(max_length=100)] = ""
    expires_at: str | None = None
    reauth_password: Secret | None = None


class ApiKeyUpdate(Body):
    role: str | None = None
    label: Annotated[str, StringConstraints(max_length=100)] | None = None
    active: StrictBool | None = None
    reauth_password: Secret | None = None


class ApiKeyCreated(BaseModel):
    key_id: int
    key: str = Field(description="The key in plaintext; shown exactly once")
    role: str
    expires_at: str | None


class ApiKeyView(BaseModel):
    id: int
    role: str
    label: str | None = None
    active: bool
    expires_at: str | None = None
    last_used_at: str | None = None


class ApiKeyList(BaseModel):
    items: list[ApiKeyView]


class RolePermissions(Body):
    permissions: list[str]
    reauth_password: Secret | None = None


class RoleView(BaseModel):
    role: str
    permissions: list[str]


class RoleList(BaseModel):
    items: list[RoleView]


class AuditEntry(BaseModel):
    id: int
    ts_utc: str
    actor: str
    source_ip: str | None
    action: str
    target: str | None
    change_set_id: int | None
    result: str


class AuditList(BaseModel):
    items: list[AuditEntry]
    next_after_id: int | None = None


class StageChange(Body):
    key: Annotated[str, StringConstraints(min_length=1, max_length=600)]
    value: Any


class StagePassword(Body):
    address: Address
    password: Secret


class EditChange(Body):
    value: Any


class ConfirmationBody(Body):
    content_digest: str
    base_revision: int | None
    plan_id: str
    risk_acknowledged: StrictBool = False


class ExternalApplyBody(Body):
    reported_applied: StrictBool = False


class KeepDriftBody(Body):
    key: str
    reason: str


class DigestBody(Body):
    digest: str


class RestoreBody(Body):
    keys: list[str] | None = None


class DnsCheckBody(Body):
    domain: DomainName
    mx_hosts: list[str] = Field(default_factory=list, max_length=10)
    spf: str | None = None
    dkim_selector: str | None = None
    dkim_record: str | None = None
    dmarc: str | None = None
    confirmed: StrictBool = False


class TlsEndpointBody(Body):
    service: str
    host: str
    port: Annotated[int, Field(ge=1, le=65535)]
    mode: str


class TlsCheckBody(Body):
    domain: DomainName
    endpoints: list[TlsEndpointBody] = Field(default_factory=list, max_length=10)
    confirmed: StrictBool = False


class BackupResponse(BaseModel):
    label: str
    file: str
    sha256: str
    size: int
    created_at: str
    schema_version: int
    verified: bool


class RestoreBackupBody(Body):
    file: Annotated[str, Field(min_length=1, max_length=200)]
    confirmed: StrictBool = False
    reauth_password: Annotated[str, Field(min_length=1, max_length=256)] | None = None


class RestoreBackupResponse(BaseModel):
    result: str
    backup: str
    safety_backup: str | None
    restored: list[str]
    checks: list[dict[str, Any]]
    notes: list[str]
    protocol_persisted: bool


class TrainBody(Body):
    address: Address
    verdict: Literal["spam", "ham"]
