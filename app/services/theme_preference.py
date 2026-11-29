#!/usr/bin/env python3
#
# app/services/theme_preference.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Per-user theme preference persistence (Requirements 31.3 and 42.12)."""

from __future__ import annotations

from enum import StrEnum

from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent, ThemePreferenceRepository
from app.services.ports import Actor, AuditSink


class ThemeChoice(StrEnum):
    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


class ThemePreferenceService:
    def __init__(self, database: Database, audit: AuditSink) -> None:
        self._db = database
        self._audit = audit
        self._preferences = ThemePreferenceRepository(database)

    def get(self, user_id: int) -> ThemeChoice:
        return ThemeChoice(self._preferences.get(user_id))

    def save(self, actor: Actor, user_id: int, theme: ThemeChoice) -> ThemeChoice:
        with self._db.transaction():
            self._preferences.save(user_id, theme.value)
            self._audit.record(
                AuditEvent(
                    actor=actor.name,
                    action="theme.preference.update",
                    result="success",
                    target=f"user:{user_id}",
                    source_ip=actor.source_ip,
                )
            )
        return theme
