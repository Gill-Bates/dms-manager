#!/usr/bin/env python3
#
# app/web/views/__init__.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The administration views of the Web_GUI (Requirement 32.2 to 32.9)."""

from __future__ import annotations

from fastapi import APIRouter

from app.web.views import (
    about,
    administration,
    aliases,
    antispam,
    changes,
    dashboard,
    domains,
    ip_enrichment,
    logs,
    mail_server,
    mailboxes,
    onboarding,
    queue,
    session,
    system,
)


def build_router() -> APIRouter:
    router = APIRouter(prefix="/ui", include_in_schema=False)
    for module in (
        session,
        ip_enrichment,
        dashboard,
        domains,
        mailboxes,
        aliases,
        antispam,
        queue,
        logs,
        system,
        mail_server,
        administration,
        about,
        changes,
        onboarding,
    ):
        router.include_router(module.router)
    return router
