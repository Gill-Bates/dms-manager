#!/usr/bin/env python3
#
# tests/apply/support.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Builders shared by the Apply_Engine and drift tests.

A "world" is a migrated in-memory database, a simulated adapter, the staging service, the Apply_Engine and
the drift service wired together on the real Auth_Module and the real Audit_Log (`RealSecurity`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from app.adapters.base import OperationCall, OperationResult
from app.adapters.capability_detector import CapabilityDetector
from app.adapters.capability_matrix import load_matrix
from app.adapters.contract import OperationStatus, VersionResult
from app.adapters.simulated import SimulatedDmsAdapter, SimulatedState
from app.apply.engine import ApplyDependencies, ApplyEngine, ApplyOptions
from app.apply.model import ApplyConfirmation, ApplyOutcome, ReviewPackage
from app.audit.service import AuditLog
from app.auth.roles import Role
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent, CapabilityRepository
from app.services.drift import DriftDependencies, DriftOptions, DriftService
from app.services.ports import Actor, AuditSink, AuditWriteError, PermissionChecker
from app.services.staging import StagingService
from app.settings.registry import default_registry
from tests.services.doubles import (
    ADMIN,
    RealSecurity,
    build_staging,
    fresh_database,
    seed_mailboxes,
)

PHRASE = "Correct horse battery staple 1"
START = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
DEFAULT_MAILBOXES = ("anna@example.org", "bob@example.org")


class FlakyAudit:
    """An audit sink that fails for the events a predicate selects; the others are written."""

    def __init__(self, database: Database, fails: Callable[[AuditEvent], bool]) -> None:
        self._inner = AuditLog(database)
        self._fails = fails
        self.failures = 0

    def record(self, event: AuditEvent) -> None:
        if self._fails(event):
            self.failures += 1
            message = "audit unavailable"
            raise AuditWriteError(message)
        self._inner.record(event)


class FakeClock:
    """A clock the tests move by hand."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def confirmation_of(package: ReviewPackage, *, risk: bool = False) -> ApplyConfirmation:
    """Confirm exactly what the review package showed."""
    assert package.plan is not None, package.preflight
    return ApplyConfirmation(
        content_digest=package.change_set.content_digest,
        base_revision=package.change_set.base_revision,
        plan_id=package.plan.plan_id,
        risk_acknowledged=risk,
    )


@dataclass
class World:
    database: Database
    adapter: SimulatedDmsAdapter | FaultyAdapter
    staging: StagingService
    engine: ApplyEngine
    drift: DriftService
    detector: CapabilityDetector
    clock: FakeClock
    dependencies: ApplyDependencies
    options: ApplyOptions

    def new_engine(self) -> ApplyEngine:
        """A second engine on the same database: what a restart of the Management_App starts with."""
        return ApplyEngine(self.dependencies, self.options)

    def initialize(self, actor: Actor = ADMIN) -> int:
        """The confirmed initial takeover of the Actual_State; returns the revision."""
        preview = self.drift.preview_baseline(actor)
        return self.drift.confirm_initialization(actor, preview.digest).revision

    def stage(self, changes: dict[str, Any], passwords: dict[str, str] | None = None, actor: Actor = ADMIN) -> int:
        change_set = self.staging.create_change_set(actor)
        for key, value in changes.items():
            self.staging.stage_change(actor, change_set.id, key, value)
        for address, password in (passwords or {}).items():
            self.staging.stage_password(actor, change_set.id, address, password)
        return change_set.id

    def review(
        self, change_set_id: int, actor: Actor = ADMIN, *, risk: bool = False
    ) -> tuple[ReviewPackage, ApplyConfirmation]:
        package = self.engine.prepare(actor, change_set_id)
        return package, confirmation_of(package, risk=risk)

    def apply(
        self,
        changes: dict[str, Any],
        passwords: dict[str, str] | None = None,
        *,
        actor: Actor = ADMIN,
        risk: bool = False,
    ) -> ApplyOutcome:
        change_set_id = self.stage(changes, passwords, actor)
        _, confirmation = self.review(change_set_id, actor, risk=risk)
        return self.engine.apply(actor, change_set_id, confirmation)

    def snapshots(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.database.query_all("SELECT * FROM desired_state_snapshots ORDER BY revision")]

    def journal(self, change_set_id: int) -> list[dict[str, Any]]:
        rows = self.database.query_all(
            "SELECT * FROM execution_journals WHERE change_set_id = ? ORDER BY id", (change_set_id,)
        )
        return [dict(row) for row in rows]

    def status(self, change_set_id: int) -> str:
        row = self.database.query_one("SELECT status FROM change_sets WHERE id = ?", (change_set_id,))
        assert row is not None
        return str(row["status"])


@dataclass(frozen=True)
class WorldOptions:
    mailboxes: Iterable[str] = DEFAULT_MAILBOXES
    database: Database | None = None
    permissions: PermissionChecker | None = None
    wrap_permissions: Callable[[PermissionChecker], PermissionChecker] | None = None
    users: Mapping[str, Role] = field(default_factory=dict)
    engine_audit: AuditSink | None = None
    management_backup: Callable[[], Any] | None = None
    complete_environment: bool = True


def build_world(
    adapter: SimulatedDmsAdapter | FaultyAdapter | None = None, options: WorldOptions | None = None
) -> World:
    options = options or WorldOptions()
    simulated = adapter or SimulatedDmsAdapter()
    seed_mailboxes(simulated, options.mailboxes)
    if options.complete_environment:
        for env in (simulated.state.env, simulated.state.running_env):
            env.setdefault("ENABLE_IMAP", "1")
            env.setdefault("ENABLE_FAIL2BAN", "0")
    db = options.database or fresh_database()
    security = RealSecurity(db, options.users)
    grants = options.permissions or security.permissions
    if options.wrap_permissions is not None:
        grants = options.wrap_permissions(grants)
    sink = security.audit
    moving = FakeClock()
    staging = build_staging(db, simulated, permissions=grants, audit=sink)
    detector = CapabilityDetector(simulated, load_matrix(), CapabilityRepository(db))
    drift = DriftService(
        DriftDependencies(db, default_registry(), simulated, staging, grants, sink), DriftOptions(clock=moving)
    )
    dependencies = ApplyDependencies(
        db, default_registry(), simulated, detector, staging, grants, options.engine_audit or sink
    )
    apply_options = ApplyOptions(
        clock=moving,
        management_backup=options.management_backup,
        credential_check=simulated.credential_matches,
        drift_hook=drift.run_trigger,
    )
    engine = ApplyEngine(dependencies, apply_options)
    return World(db, simulated, staging, engine, drift, detector, moving, dependencies, apply_options)


class SimulatedCrashError(BaseException):
    """The process dies between a side effect and its result."""


class FaultyAdapter:
    """Delegates to a simulated adapter and injects faults into configuration operations.

    ``fail`` makes a named operation fail without reaching the adapter, ``crash_after`` raises after the
    adapter executed it, ``gate`` blocks a named operation until released, ``simulated`` can be switched
    off to look like a real adapter to the Apply_Engine.
    """

    def __init__(self, inner: SimulatedDmsAdapter, *, simulated: bool = True) -> None:
        self.inner = inner
        self.simulated = simulated
        self.fail: set[str] = set()
        self.unsupported: set[str] = set()
        self.crash_after: set[str] = set()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.gate: str | None = None
        self.on_run: Callable[[str], None] | None = None
        self.after_run: Callable[[str], None] | None = None
        self.version: VersionResult | None = None

    @property
    def state(self) -> SimulatedState:
        return self.inner.state

    @property
    def executed(self) -> list[str]:
        return self.inner.executed

    def credential_matches(self, address: str, target_hash: str) -> bool | None:
        return self.inner.credential_matches(address, target_hash)

    def detect_version(self) -> Any:
        return self.version or self.inner.detect_version()

    def detect_capabilities(self) -> Any:
        return self.inner.detect_capabilities()

    def read_state(self, keys: list[str]) -> Any:
        return self.inner.read_state(keys)

    def wait_for_writers(self, timeout: float) -> bool:
        return self.inner.wait_for_writers(timeout)

    def to_dms(self, key: str, value: object) -> Any:
        return self.inner.to_dms(key, value)

    def prepare_start_write(self, target: Any) -> Any:
        return self.inner.prepare_start_write(target)

    def from_dms(self, key: str, representation: Any) -> Any:
        return self.inner.from_dms(key, representation)

    def run_operation(self, call: OperationCall) -> OperationResult:
        if self.on_run is not None:
            self.on_run(call.operation)
        if call.operation == self.gate:
            self.entered.set()
            assert self.release.wait(timeout=10)
        if call.operation in self.unsupported:
            return OperationResult(
                operation=call.operation,
                status=OperationStatus.UNSUPPORTED,
                duration_ms=0,
                message="no proven path",
                simulated=True,
            )
        if call.operation in self.fail:
            return OperationResult(
                operation=call.operation,
                status=OperationStatus.FAILED,
                duration_ms=0,
                message="interface down",
                technical_error="interface_unreachable",
                simulated=True,
            )
        result = self.inner.run_operation(call)
        if self.after_run is not None:
            self.after_run(call.operation)
        if call.operation in self.crash_after:
            raise SimulatedCrashError
        return result
