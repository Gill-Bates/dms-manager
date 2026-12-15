#!/usr/bin/env python3
#
# app/api/v1/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Management_API under `/api/v1` (Requirements 9.1, 15.4).

The routes call only the Service_Layer. Every error uses the unified format of `errors.py`.
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI

from app.api.v1 import auth, changes, dashboard, dms, docs, drift, errors, mail, mail_server, me, metrics, system, users
from app.api.v1.errors import ErrorBody

PREFIX = "/api/v1"

# One tag per API area of Requirement 15.1; the order is the order of the generated document.
TAGS: list[dict[str, str]] = [
    {"name": "auth", "description": "Sign in and out; a session for the Web_GUI, an API key for automation."},
    {"name": "me", "description": "The signed-in account and its Dashboard_Layout."},
    {"name": "domains", "description": "Domains, derived from mailboxes and aliases."},
    {"name": "mailboxes", "description": "Mailboxes; changes are staged as Change_Sets."},
    {"name": "aliases", "description": "Aliases, catch-all and regular-expression forwardings."},
    {"name": "quotas", "description": "Target quotas; the used quota is not supported."},
    {"name": "dkim", "description": "DKIM state of a domain."},
    {"name": "dns-diagnostics", "description": "DNS and TLS checks as Operational_Actions."},
    {"name": "rspamd", "description": "Spam filter statistics."},
    {
        "name": "spam-learning",
        "description": "Manual spam and ham training of one message; not supported until its capability is verified.",
    },
    {
        "name": "filter-rules",
        "description": "Allow and block lists with scores and the active filter entries; not supported until verified.",
    },
    {"name": "mail-queue", "description": "Mail queue counts, read-only; the queue cannot be changed."},
    {"name": "logs", "description": "Log lines per category."},
    {"name": "monitoring", "description": "Dashboard tiles and time series."},
    {"name": "services", "description": "Service states, function profile and capability status."},
    {"name": "change-sets", "description": "Staging, review and apply of configuration changes."},
    {"name": "mail-server", "description": "Mail server settings, their states and the adoption of written values."},
    {"name": "drift", "description": "Drift detection and manual reconciliation."},
    {"name": "users", "description": "App_Benutzer, roles and API keys."},
    {"name": "audit", "description": "The append-only Audit_Log."},
    {"name": "backup", "description": "Management_Backup (encrypted backup of the management data)."},
    {"name": "export-import", "description": "Export of the management data and import as a Change_Set."},
    {"name": "system", "description": "State of the Management_App and DMS."},
    {"name": "compatibility", "description": "DMS version, compatibility status and capabilities."},
]
_ERRORS = {
    401: {"model": ErrorBody, "description": "Not authenticated"},
    403: {"model": ErrorBody, "description": "Permission, CSRF token or re-authentication missing"},
    409: {"model": ErrorBody, "description": "Conflict: duplicate address, stale base revision, busy"},
    422: {"model": ErrorBody, "description": "The request violates the schema or a validation rule"},
    428: {"model": ErrorBody, "description": "A required initial password change is pending"},
}


def build_router() -> APIRouter:
    router = APIRouter(prefix=PREFIX, responses=_ERRORS)
    for module in (auth, me, mail, dms, dashboard, metrics, changes, mail_server, drift, users, system, docs):
        router.include_router(module.router)
    return router


def install(app: FastAPI) -> None:
    """Mount the API and the error handlers on the application."""
    errors.install(app)
    app.include_router(build_router())
