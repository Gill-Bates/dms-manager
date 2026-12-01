#!/usr/bin/env python3
#
# app/audit/service.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Audit_Log service: append-only entries, filtered queries, known secret patterns masked (Requirements 26.1 to 26.6).

`AuditLog` binds the `AuditSink` protocol of the services. It writes through the same `Database`
connection as the action, so inside an open transaction the audit row is part of it and a failing audit
write aborts the action (26.6). UTC time comes from the repository clock. The log offers no update or
delete; the table additionally rejects both with triggers (26.5). The apply confirmer is the actor of
the `apply.*` entries and the creator of the Change_Set is named in the target (26.2); that split is
made by the Apply_Engine, the log stores what it is given.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent, AuditLogRepository, Clock, Record, utc_now
from app.services.ports import Actor, AuditWriteError, PermissionChecker

PERMISSION_AUDIT_VIEW = "audit.view"

_LOG = logging.getLogger(__name__)
MAX_FIELD_LENGTH = 512
REDACTED = "[removed]"

# Second line behind the services (26.3): masks password hashes, API keys, private keys and key-value pairs,
# also quoted or JSON-like. Only known patterns are caught, so producers must still keep secrets out.
_SECRET_PATTERNS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.DOTALL), REDACTED),
    (re.compile(r"\$(?:1|5|6|2[aby]?|argon2\w*|pbkdf2[\w-]*)\$[^\s\"',;]+"), REDACTED),
    (re.compile(r"pbkdf2_sha256\$[^\s\"',;]+"), REDACTED),
    (re.compile(r"\bdmsk_[A-Za-z0-9_-]{16,}"), REDACTED),
    (
        re.compile(
            r"(?i)(([\"']?)\b(?:pass(?:word|wd)?|pwd|secret|token|api[_-]?key)\b\2\s*[=:]\s*)"
            r"(?:\"(?:[^\"\\]|\\.)*(?:\"|$)|'(?:[^'\\]|\\.)*(?:'|$)|[^\s\"',;]+)"
        ),
        rf"\1{REDACTED}",
    ),
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class AuditQueryError(ValueError):
    """A query filter is not valid."""


def sanitize(text: str | None) -> str | None:
    """Remove secret patterns and control characters and bound the length."""
    if text is None:
        return None
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = _CONTROL.sub(" ", cleaned)
    if len(cleaned) > MAX_FIELD_LENGTH:
        cleaned = cleaned[: MAX_FIELD_LENGTH - 1] + "…"
    return cleaned


class AuditLog:
    """Append-only audit trail over the Management_Application_State."""

    def __init__(self, database: Database, clock: Clock = utc_now) -> None:
        self._repository = AuditLogRepository(database, clock)

    def record(self, event: AuditEvent) -> None:
        """Append one entry and log it at INFO; raise AuditWriteError when it cannot be written."""
        try:
            cleaned = _clean(event)
            self._repository.append(cleaned)
        except (sqlite3.Error, ValueError) as exc:
            message = "the audit entry could not be written"
            raise AuditWriteError(message) from exc
        _LOG.info(
            "audit actor=%s action=%s result=%s target=%s ip=%s",
            cleaned.actor,
            cleaned.action,
            cleaned.result,
            cleaned.target or "-",
            cleaned.source_ip or "-",
        )


@dataclass(frozen=True)
class AuditFilter:
    """Filter of a query: period, acting user or key, action and Change_Set (26.4)."""

    since: datetime | None = None
    until: datetime | None = None
    acting: str | None = None
    action: str | None = None
    change_set_id: int | None = None
    after_id: int | None = None
    limit: int | None = None
    newest_first: bool = False


MAX_AUDIT_PAGE = 1000


class AuditService:
    """Filtered reading for authorized App_Benutzer; there is no way to change or delete an entry."""

    def __init__(self, database: Database, permissions: PermissionChecker, clock: Clock = utc_now) -> None:
        self._repository = AuditLogRepository(database, clock)
        self._permissions = permissions

    def query(self, actor: Actor, selection: AuditFilter | None = None) -> list[Record]:
        """Entries matching the filter, oldest first; a page holds `limit` entries after the id `after_id`.

        Without `limit` every match is returned, which internal callers such as exports rely on.
        """
        self._permissions.require(actor, PERMISSION_AUDIT_VIEW)
        chosen = selection or AuditFilter()
        for name, moment in (("since", chosen.since), ("until", chosen.until)):
            if moment is not None and moment.tzinfo is None:
                message = f"{name} needs a time zone"
                raise AuditQueryError(message)
        if chosen.since is not None and chosen.until is not None and chosen.since > chosen.until:
            message = "since lies after until"
            raise AuditQueryError(message)
        if chosen.limit is not None and not 1 <= chosen.limit <= MAX_AUDIT_PAGE:
            message = f"limit must lie between 1 and {MAX_AUDIT_PAGE}"
            raise AuditQueryError(message)
        if chosen.after_id is not None and chosen.after_id < 0:
            message = "after_id must not be negative"
            raise AuditQueryError(message)
        if chosen.newest_first and chosen.after_id is not None:
            message = "after_id pages forward and cannot be combined with newest_first"
            raise AuditQueryError(message)
        return self._repository.query(
            since=chosen.since,
            until=chosen.until,
            actor=chosen.acting,
            action=chosen.action,
            change_set_id=chosen.change_set_id,
            after_id=chosen.after_id,
            limit=chosen.limit,
            newest_first=chosen.newest_first,
        )


def _clean(event: AuditEvent) -> AuditEvent:
    actor = sanitize(event.actor)
    action = sanitize(event.action)
    result = sanitize(event.result)
    if not actor or not action or not result:
        message = "an audit entry needs actor, action and result"
        raise ValueError(message)
    return AuditEvent(
        actor=actor,
        action=action,
        result=result,
        target=sanitize(event.target),
        source_ip=sanitize(event.source_ip),
        change_set_id=event.change_set_id,
    )


__all__ = ["PERMISSION_AUDIT_VIEW", "AuditFilter", "AuditLog", "AuditQueryError", "AuditService", "sanitize"]
