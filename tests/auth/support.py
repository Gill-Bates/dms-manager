#!/usr/bin/env python3
#
# tests/auth/support.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Builders for the Auth_Module and Audit_Log tests: a controllable clock and a ready world."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.audit.service import AuditLog
from app.auth.roles import Role
from app.auth.service import AuthOptions, AuthService, Principal
from app.db.sqlite.connection import Database
from app.services.ports import AuditSink
from tests.services.doubles import FastPasswordParameters, fresh_database

FAST_ITERATIONS = 1000
GOOD_LOGIN = "Correct horse battery 1"
OTHER_LOGIN = "Another long passphrase 2"
START = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
IP = "10.0.0.7"


class FakeClock:
    def __init__(self, start: datetime = START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@dataclass
class World:
    database: Database
    clock: FakeClock
    audit: AuditLog
    auth: AuthService
    admin: Principal
    users: dict[str, int] = field(default_factory=dict)
    keys: dict[str, int] = field(default_factory=dict)

    def login(self, name: str, password: str = GOOD_LOGIN, ip: str = IP) -> Principal:
        return self.auth.login(name, password, source_ip=ip).principal

    def add_user(self, name: str, role: str, password: str = GOOD_LOGIN) -> int:
        return self.auth.create_user(self.admin, name, password, Role(role), reauth_password=GOOD_LOGIN)

    def audit_rows(self, action: str | None = None) -> list[dict]:
        rows = [dict(row) for row in self.database.query_all("SELECT * FROM audit_log ORDER BY id")]
        return [row for row in rows if action is None or row["action"] == action]


def build_world(audit: AuditSink | None = None, clock: FakeClock | None = None) -> World:
    database = fresh_database()
    the_clock = clock or FakeClock()
    log = AuditLog(database, the_clock)
    auth = AuthService(
        database,
        audit or log,
        AuthOptions(passwords=FastPasswordParameters(FAST_ITERATIONS)),
        the_clock,
    )
    auth.create_initial_administrator("root", GOOD_LOGIN, source_ip=IP)
    admin = auth.login("root", GOOD_LOGIN, source_ip=IP).principal
    return World(database, the_clock, log, auth, admin)
