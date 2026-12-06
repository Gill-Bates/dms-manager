#!/usr/bin/env python3
#
# app/api/v1/mail_server.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail server settings and the adoption of written start settings (Requirements 3.8, 4.3, 4.6).

The routes only read, except for the report of the operator, which is logged and changes no state. The
manager never recreates the mail server and never claims that it was recreated.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.deps import ActorDep, MailServerDep
from app.services.start_adoption import AdoptionSummary, MailServerSettings, ReportedRecreate

router = APIRouter(prefix="/mail-server", tags=["mail-server"])


@router.get("/settings", summary="Mail server settings by group")
def settings(mail_server: MailServerDep, actor: ActorDep) -> MailServerSettings:
    """Definitions and the separate states of every start setting; integer values are decimal strings."""
    return mail_server.settings.settings(actor)


@router.get("/adoption", summary="Adoption of the written start settings")
def adoption(mail_server: MailServerDep, actor: ActorDep) -> AdoptionSummary:
    """Recreate_Pending and Applied_Unverified per key and the operator step; no recreation is ever claimed."""
    return mail_server.adoption.summary(actor)


@router.post("/adoption/report-recreated", summary="Record that the operator recreated the mail server")
def report_recreated(mail_server: MailServerDep, actor: ActorDep) -> ReportedRecreate:
    """Logged as reported by the operator, not proven; no state changes."""
    return mail_server.adoption.report_recreated(actor)
