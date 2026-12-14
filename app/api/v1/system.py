#!/usr/bin/env python3
#
# app/api/v1/system.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""System status, DMS compatibility, diagnostics, backup and data export (Requirements 13.7, 16, 22.1, 28, 29)."""

from __future__ import annotations

import io
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.adapters.capability_detector import VERSION_UNKNOWN_TEXT, DetectionResult
from app.api.v1.deps import ActorDep, PrincipalDep, ServicesDep, SimulatedDep, mark_simulated
from app.api.v1.models import (
    BackupItem,
    BackupListResponse,
    BackupResponse,
    DnsCheckBody,
    RestoreBackupBody,
    RestoreBackupResponse,
    ServiceList,
    TlsCheckBody,
)
from app.container import APP_VERSION, Services
from app.middleware.route_limit import RATE_LIMIT_CRITICAL, RATE_LIMIT_HEAVY, rate_limit
from app.services.backup import MAX_UPLOAD_BYTES, RestoreProtocol
from app.services.compatibility import CompatibilityReport, DiagnosticEntry
from app.services.diagnostics import DnsExpectations, DnsReport, TlsEndpoint, TlsReport
from app.services.dms_backup import coverage as backup_coverage
from app.services.export_import import (
    ExportDocument,
    ImportPlan,
    ManagementData,
    ManagementImportResult,
)
from app.services.ports import Actor
from app.services.staging import PERMISSION_VIEW

router = APIRouter()
RESTORE_UPLOAD_PATH = "/api/v1/backups/restore-upload"
_SIMULATED = [Depends(mark_simulated)]
_NO_RESOURCE_CHANNEL = "Resource usage: no integration path verified"


class HealthResponse(BaseModel):
    status: str


class SystemStatus(BaseModel):
    app_version: str
    simulated: bool
    dms_version: str
    version_confirmed: bool
    compatibility: str
    writes_enabled: bool
    reason: str
    services: ServiceList
    resource_usage: str
    backup_configured: bool


class NotBackedUpKind(BaseModel):
    kind: str
    procedure: str
    tested: bool


class BackupCoverageResponse(BaseModel):
    """App and DMS coverage apart; the recovery coverage is never more than the tested procedures prove."""

    app_included: list[str]
    dms_backed_up: dict[str, str]
    dms_not_backed_up: list[NotBackedUpKind]
    recovery_coverage: str


class CompatibilityResponse(BaseModel):
    simulated: bool
    detection: DetectionResult


class DiagnosticList(BaseModel):
    items: list[DiagnosticEntry]


class ManagementImportBody(BaseModel):
    data: ManagementData
    reauth_password: str | None = Field(default=None, min_length=1, max_length=256)


class ImportBody(BaseModel):
    document: ExportDocument


def _viewer(services: Services, actor: Actor) -> None:
    services.auth.require(actor, PERMISSION_VIEW)


def _detection(services: Services, actor: Actor) -> DetectionResult:
    _viewer(services, actor)
    return services.detector.current()


@router.get("/health", tags=["system"], summary="Liveness of the Management_App")
def health() -> HealthResponse:
    """Needs no authentication and reports only that the application runs, without internal details."""
    return HealthResponse(status="ok")


@router.get("/system/status", tags=["system"], dependencies=_SIMULATED, summary="State of the Management_App and DMS")
def system_status(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> SystemStatus:
    """Version, compatibility, service states and what could not be observed; no value is invented."""
    detection = _detection(services, actor)
    view = services.views.service_status(actor)
    return SystemStatus(
        app_version=APP_VERSION,
        simulated=simulated,
        dms_version=detection.version or VERSION_UNKNOWN_TEXT,
        version_confirmed=detection.version_confirmed,
        compatibility=detection.status.value,
        writes_enabled=detection.writes_enabled,
        reason=detection.reason,
        services=ServiceList(simulated=simulated, capability=view.status, items=list(view.data)),
        resource_usage=_NO_RESOURCE_CHANNEL,
        backup_configured=services.backup.configured,
    )


@router.get("/compatibility", tags=["compatibility"], dependencies=_SIMULATED, summary="DMS version and capabilities")
def compatibility(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> CompatibilityResponse:
    """The detected DMS version (unknown stays unknown), the compatibility status and the capability list."""
    return CompatibilityResponse(simulated=simulated, detection=_detection(services, actor))


@router.post(
    "/compatibility/detect",
    tags=["compatibility"],
    dependencies=[*_SIMULATED, Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Detect again",
)
def detect(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> CompatibilityResponse:
    """Determine version and capabilities now."""
    _viewer(services, actor)
    return CompatibilityResponse(simulated=simulated, detection=services.detector.detect())


@router.get("/compatibility/check", tags=["compatibility"], summary="Check a target DMS version")
def check_version(
    services: ServicesDep, actor: ActorDep, target_version: Annotated[str, Query(min_length=1, max_length=40)]
) -> CompatibilityReport:
    """Compares the target version with the Capability_Matrix; a version that is not listed is not supported."""
    _viewer(services, actor)
    last = services.detector.last
    return services.compatibility.check(target_version, None if last is None else last.version)


@router.get("/compatibility/diagnostics", tags=["compatibility"], summary="Diagnostic data of failed operations")
def diagnostics(services: ServicesDep, actor: ActorDep) -> DiagnosticList:
    _viewer(services, actor)
    return DiagnosticList(items=services.compatibility.diagnostics())


@router.post(
    "/diagnostics/dns",
    tags=["dns-diagnostics"],
    dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Check the DNS records of a domain",
)
def dns_check(body: DnsCheckBody, services: ServicesDep, actor: ActorDep) -> DnsReport:
    """MX, SPF, DKIM and DMARC as an Operational_Action: confirmation and permission are required."""
    expectations = DnsExpectations(
        mx_hosts=tuple(body.mx_hosts),
        spf=body.spf,
        dkim_selector=body.dkim_selector,
        dkim_record=body.dkim_record,
        dmarc=body.dmarc,
    )
    return services.diagnostics.check_dns(actor, body.domain, expectations)


@router.post(
    "/diagnostics/tls",
    tags=["dns-diagnostics"],
    dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Check the TLS certificates of a domain",
)
def tls_check(body: TlsCheckBody, services: ServicesDep, actor: ActorDep) -> TlsReport:
    """Validity, expiry and host name match of the certificates at the named endpoints."""
    endpoints = [TlsEndpoint(item.service, item.host, item.port, item.mode) for item in body.endpoints]
    return services.diagnostics.check_tls(actor, body.domain, endpoints)


@router.get("/backups/coverage", tags=["backup"], summary="What the backups contain and what stays with the operator")
def backup_scope(services: ServicesDep, actor: ActorDep) -> BackupCoverageResponse:
    """Management_Backup scope, DMS_Backup scope and the data kinds left to an operator procedure."""
    _viewer(services, actor)
    scopes = backup_coverage()
    return BackupCoverageResponse(
        app_included=list(scopes.app_included),
        dms_backed_up=scopes.dms_backed_up,
        dms_not_backed_up=[
            NotBackedUpKind(kind=i.kind, procedure=i.procedure, tested=i.tested) for i in scopes.dms_not_backed_up
        ],
        recovery_coverage=scopes.recovery_coverage,
    )


@router.post(
    "/backups",
    tags=["backup"],
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Create a Management_Backup",
)
def create_backup(services: ServicesDep, actor: ActorDep) -> BackupResponse:
    """The encrypted, verified "management data backup"; it holds no DMS data."""
    result = services.backup.create(actor)
    return BackupResponse(
        label=result.label,
        file=result.path.name,
        sha256=result.sha256,
        size=result.size,
        created_at=result.created_at,
        schema_version=result.schema_version,
        verified=result.verified,
    )


@router.get("/backups", tags=["backup"], summary="List the Management_Backups of the backup directory")
def list_backups(services: ServicesDep, actor: ActorDep) -> BackupListResponse:
    """Name, creation time and size of each backup, newest first; the upload ceiling is part of the answer."""
    entries = services.backup.list_backups(actor)
    return BackupListResponse(
        items=[BackupItem(file=item.name, created_at=item.created_at, size=item.size) for item in entries],
        max_upload_bytes=MAX_UPLOAD_BYTES,
    )


@router.get(
    "/backups/{file}/download",
    tags=["backup"],
    dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Download a Management_Backup",
    response_class=FileResponse,
)
def download_backup(file: str, services: ServicesDep, actor: ActorDep) -> FileResponse:
    """The encrypted backup file as it is stored; the download is audited with the file name only."""
    download = services.backup.download(actor, file)
    return FileResponse(download.path, media_type="application/octet-stream", filename=download.name)


@router.post(
    "/backups/restore-upload",
    tags=["backup"],
    dependencies=[Depends(rate_limit(RATE_LIMIT_CRITICAL))],
    summary="Restore an uploaded Management_Backup",
)
async def restore_uploaded_backup(
    request: Request,
    services: ServicesDep,
    principal: PrincipalDep,
    confirmed: Annotated[bool, Header(alias="X-Restore-Confirmed")] = False,
    reauth_password: Annotated[str | None, Header(alias="X-Reauth-Password", max_length=256)] = None,
) -> RestoreBackupResponse:
    """The body is the backup file (`application/octet-stream`), at most the ceiling of `GET /backups`.

    It takes the confirmation and the re-authentication like the restore of a listed backup, and the
    same integrity, foreign-key and schema checks and safety backup; the upload itself is not kept.
    """
    declared = request.headers.get("content-length")
    size = int(declared) if declared is not None and declared.isdecimal() else None
    body = io.BytesIO(await request.body())
    protocol = await run_in_threadpool(
        lambda: services.backup.restore_upload(
            principal, body, declared_size=size, confirmed=confirmed, reauth_password=reauth_password
        )
    )
    return _restore_response(protocol)


@router.post(
    "/backups/restore",
    tags=["backup"],
    dependencies=[Depends(rate_limit(RATE_LIMIT_CRITICAL))],
    summary="Restore a Management_Backup",
)
def restore_backup(body: RestoreBackupBody, services: ServicesDep, principal: PrincipalDep) -> RestoreBackupResponse:
    """Needs the confirmation and a session re-authentication; a safety backup is taken first and sessions end."""
    protocol = services.backup.restore(
        principal, body.file, confirmed=body.confirmed, reauth_password=body.reauth_password
    )
    return _restore_response(protocol)


def _restore_response(protocol: RestoreProtocol) -> RestoreBackupResponse:
    return RestoreBackupResponse(
        result=protocol.result,
        backup=protocol.backup,
        safety_backup=protocol.safety_backup,
        restored=protocol.restored,
        checks=protocol.checks,
        notes=protocol.notes,
        protocol_persisted=protocol.protocol_persisted,
    )


@router.get(
    "/export",
    tags=["export-import"],
    dependencies=[*_SIMULATED, Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Export the management data",
)
def export_document(services: ServicesDep, actor: ActorDep, include_management: bool = False) -> ExportDocument:
    """DMS objects without passwords, kept apart from roles and settings (which need their own permission)."""
    return services.transfer.export_document(actor, include_management=include_management)


@router.post(
    "/import/dms-objects",
    tags=["export-import"],
    dependencies=[*_SIMULATED, Depends(rate_limit(RATE_LIMIT_CRITICAL))],
    summary="Preview an import",
)
def import_dms_objects(body: ImportBody, services: ServicesDep, actor: ActorDep) -> ImportPlan:
    """Creates a Change_Set with a preview. DMS stays unchanged; a new mailbox stays blocked until it has a password."""
    return services.transfer.import_dms_objects(actor, body.document)


@router.post(
    "/import/management-data",
    tags=["export-import"],
    dependencies=[Depends(rate_limit(RATE_LIMIT_CRITICAL))],
    summary="Import roles and settings",
)
def import_management_data(
    body: ManagementImportBody, services: ServicesDep, principal: PrincipalDep
) -> ManagementImportResult:
    """Takes the regular permission and re-authentication path; there is no Change_Set for it."""
    return services.transfer.import_management_data(principal, body.data, reauth_password=body.reauth_password)
