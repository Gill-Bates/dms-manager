#!/usr/bin/env python3
#
# tests/services/doubles.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Test doubles for the Auth_Module and Audit_Log interfaces and builders for the staging service.

The real Auth_Module and Audit_Log (Task 10) bind the same protocols; the doubles keep the services
testable until then.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from app.adapters.contract import VersionResult
from app.adapters.simulated import SimulatedDmsAdapter
from app.audit.service import AuditLog
from app.auth.passwords import MIN_ITERATIONS, PasswordParameters, hash_password
from app.auth.roles import Role
from app.auth.service import AuthOptions, AuthService
from app.db.sqlite.connection import Database
from app.db.sqlite.migrations import migrate
from app.db.sqlite.repositories import AuditEvent, AuditLogRepository, UserRepository
from app.schemas.domain import AliasKind
from app.security.dms_password_hash import Sha512CryptHasher
from app.services.drift import PERMISSION_DECIDE
from app.services.ports import Actor, AuditSink, AuditWriteError, PermissionChecker, PermissionDeniedError
from app.services.staging import (
    PERMISSION_APPLY,
    PERMISSION_STAGE,
    PERMISSION_VIEW,
    StagingDependencies,
    StagingOptions,
    StagingService,
)
from app.settings.registry import default_registry

ADMIN = Actor("admin", "10.0.0.1")
ALL_PERMISSIONS = frozenset({PERMISSION_STAGE, PERMISSION_VIEW, PERMISSION_APPLY, PERMISSION_DECIDE})
FAST_ROUNDS = 1000


class FastPasswordParameters(PasswordParameters):
    """Test-only parameters below the production floor for new hashes."""

    minimum = MIN_ITERATIONS


SEED_LOGIN = "Seed login of the test accounts 1"


class RealSecurity:
    """The real Auth_Module as permission checker and the real Audit_Log on one database.

    The account `admin` is an Administrator; `users` adds accounts with a role. The accounts are written
    through the repository, so seeding leaves no audit rows behind. Calling it twice on one database is safe.
    """

    def __init__(self, database: Database, users: Mapping[str, Role] | None = None) -> None:
        self.audit = AuditLog(database)
        self.auth = AuthService(database, self.audit, AuthOptions(passwords=FastPasswordParameters(FAST_ROUNDS)))
        repository = UserRepository(database)
        seed_hash = hash_password(SEED_LOGIN, FastPasswordParameters(FAST_ROUNDS))
        for name, role in {ADMIN.name: Role.ADMINISTRATOR, **(users or {})}.items():
            if repository.get_by_name(name) is None:
                repository.create(name, seed_hash, role.value)

    @property
    def permissions(self) -> PermissionChecker:
        return self.auth


class NoBackup:
    """A fresh database needs no backup before its first migration."""

    def check_ready(self) -> None:
        return None

    def create_pre_migration_backup(self, database: Database, *, schema_version: int) -> Path:
        raise NotImplementedError


class ScriptedPermissions:
    """Grants permissions per actor name; only `admin` holds all of them by default, unknown actors none."""

    def __init__(self, grants: dict[str, frozenset[str]] | None = None) -> None:
        self._grants = {ADMIN.name: ALL_PERMISSIONS, **(grants or {})}

    def require(self, actor: Actor, permission: str) -> None:
        held = self._grants.get(actor.name, frozenset())
        if permission not in held:
            raise PermissionDeniedError(actor.name, permission)


class DatabaseAudit:
    """Writes into the audit table through the same connection, so it joins the action's transaction."""

    def __init__(self, database: Database) -> None:
        self._log = AuditLogRepository(database)

    def record(self, event: AuditEvent) -> None:
        self._log.append(event)


class FailingAudit:
    def record(self, _event: AuditEvent) -> None:
        message = "audit unavailable"
        raise AuditWriteError(message)


class AuditThenFail:
    """Writes the audit row inside the action's transaction and fails afterwards."""

    def __init__(self, database: Database) -> None:
        self._log = AuditLogRepository(database)

    def record(self, event: AuditEvent) -> None:
        self._log.append(event)
        message = "failure after the audit entry"
        raise AuditWriteError(message)


def fresh_database() -> Database:
    database = Database(":memory:")
    migrate(database, NoBackup())
    return database


def build_staging(
    database: Database,
    adapter: SimulatedDmsAdapter | None = None,
    *,
    permissions: PermissionChecker | None = None,
    audit: AuditSink | None = None,
    options: StagingOptions | None = None,
) -> StagingService:
    security = RealSecurity(database)
    return StagingService(
        StagingDependencies(
            database=database,
            registry=default_registry(),
            adapter=adapter or SimulatedDmsAdapter(),
            permissions=permissions or security.permissions,
            audit=audit or security.audit,
            hasher=Sha512CryptHasher(rounds=FAST_ROUNDS),
        ),
        options,
    )


def seed_mailboxes(adapter: SimulatedDmsAdapter, addresses: Iterable[str]) -> None:
    for address in addresses:
        adapter.state.mailboxes[address] = {"password_hash": "$6$seed$hash", "quota_bytes": None}


def seed_alias(
    adapter: SimulatedDmsAdapter, source: str, targets: list[str], kind: AliasKind = AliasKind.ADDRESS
) -> None:
    adapter.state.aliases[(kind.value, source)] = list(targets)


class NoOperationAdapter:
    """The DmsAdapter members a structural fake does not serve: no state, no operations, no writers."""

    simulated = False

    def detect_version(self) -> VersionResult:
        return VersionResult(version=None, confirmed=False)

    def detect_capabilities(self) -> list[Any]:
        return []

    def read_state(self, keys: list[str]) -> dict[str, Any]:
        raise NotImplementedError("this fake serves no operations")

    def to_dms(self, key: str, value: object) -> Any:
        raise NotImplementedError("this fake serves no operations")

    def from_dms(self, key: str, representation: Any) -> Any:
        raise NotImplementedError("this fake serves no operations")

    def run_operation(self, call: Any) -> Any:
        raise NotImplementedError("this fake serves no operations")

    def wait_for_writers(self, timeout: float) -> bool:
        return timeout >= 0
