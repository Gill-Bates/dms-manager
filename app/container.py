#!/usr/bin/env python3
#
# app/container.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Composition root: the services of the Management_App wired on one database and one DMS_Adapter.

Only the simulated adapter exists, so everything built here is a prototype against simulated data; the
adapter and every answer derived from it carry the simulation mark. No real DMS directory, socket or
command is reachable from this module (Requirement 47.11).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from app import __version__
from app.adapters.base import DmsAdapter
from app.adapters.capability_detector import CapabilityDetector
from app.adapters.capability_matrix import CapabilityMatrix, load_matrix
from app.adapters.contract import Role as AdapterRole
from app.adapters.imap_login import ImapLoginVerifier
from app.adapters.imap_login import config_from_environment as imap_login_config
from app.adapters.imap_quota import ImapQuotaUsageReader, config_from_environment, mailbox_lister
from app.adapters.registry import build_real_adapter
from app.adapters.simulated import CounterQueryError, CounterSnapshot, SimulatedDmsAdapter
from app.adapters.v17.logcursor import SqliteCursorStore
from app.apply.engine import ApplyDependencies, ApplyEngine, ApplyOptions
from app.apply.verify import LoginVerification
from app.audit.service import AuditLog, AuditService
from app.auth.bootstrap import CREDENTIAL_FILE
from app.auth.roles import Role as AuthRole
from app.auth.service import AuthOptions, AuthService
from app.db.sqlite.connection import Database
from app.db.sqlite.migrations import migrate
from app.db.sqlite.repositories import CapabilityRepository, ConfigSnapshotRepository
from app.metrics.takeover import import_metric_samples
from app.metrics.tsdb import MetricStore
from app.schemas.capabilities import Capability
from app.security.crypto import KeyFormatError, MissingKeyError, load_keyring
from app.security.dms_password_hash import DEFAULT_ROUNDS, Sha512CryptHasher
from app.services.actual_snapshot import ActualSnapshotStore, SnapshotAdapter
from app.services.backup import BackupConfig, BackupService
from app.services.backup_actions import BackupActions
from app.services.compatibility import CompatibilityService
from app.services.dashboard import DashboardDependencies, DashboardService
from app.services.dashboard_layout import DashboardLayoutService
from app.services.diagnostics import DiagnosticsDependencies, DiagnosticsService
from app.services.dms_views import DmsViewService
from app.services.dns_resolver import DnspythonResolver
from app.services.drift import DriftDependencies, DriftOptions, DriftService
from app.services.export_import import ExportImportService, TransferDependencies
from app.services.mail_objects import DomainLifecycle
from app.services.metrics_sampler import CounterSource, MetricsSampler, SamplerOptions, available_capabilities
from app.services.notifications import ChangeNotifications
from app.services.pending_passwords import PendingPasswords
from app.services.ports import Actor
from app.services.quota_usage import QuotaUsageSource
from app.services.staging import StagingDependencies, StagingOptions, StagingService
from app.services.theme_preference import ThemePreferenceService
from app.services.timeseries import TimeseriesService
from app.services.tls_probe import SocketTlsProbe
from app.settings.registry import default_registry
from app.startup import StartupError

logger = logging.getLogger(__name__)
DATABASE_ENV = "DMS_MANAGER_DATABASE"
TSDB_DIRECTORY = "tsdb"
BACKUP_DIR_ENV = "DMS_MANAGER_BACKUP_DIR"
APP_VERSION = __version__
DEFAULT_BACKUP_DIR = "backups"


@dataclass(frozen=True)
class ServiceOptions:
    """Tunable parts of the wiring; the defaults are the production ones, tests lower the hash cost."""

    auth: AuthOptions = field(default_factory=AuthOptions)
    dms_hash_rounds: int = DEFAULT_ROUNDS
    sampler: SamplerOptions = field(default_factory=SamplerOptions)
    drift: DriftOptions = field(default_factory=DriftOptions)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)


@dataclass
class Services:
    """Everything the API layer calls; the routes use nothing else (Requirement 8.2)."""

    database: Database
    adapter: DmsAdapter
    matrix: CapabilityMatrix
    audit_log: AuditLog
    audit: AuditService
    auth: AuthService
    staging: StagingService
    engine: ApplyEngine
    drift: DriftService
    detector: CapabilityDetector
    layouts: DashboardLayoutService
    theme_preferences: ThemePreferenceService
    views: DmsViewService
    dashboard: DashboardService
    timeseries: TimeseriesService
    sampler: MetricsSampler
    compatibility: CompatibilityService
    diagnostics: DiagnosticsService
    transfer: ExportImportService
    backup: BackupActions
    notifications: ChangeNotifications
    snapshot: ActualSnapshotStore
    bootstrap_password_file: Path | None = None
    quota_usage: QuotaUsageSource | None = None

    metric_store: MetricStore | None = None

    def use_metric_store(self, store: MetricStore) -> None:
        """Route samples and time-series reads to the embedded store and take over the old SQLite rows once."""
        import_metric_samples(self.database, store)
        self.metric_store = store
        self.sampler.attach_store(store)
        self.timeseries.attach_store(store)
        self.dashboard.use_metric_store(store)

    def start(self) -> None:
        """Mark Applies a restart left running as interrupted (Requirement 43.9); detection is ``run_detection``."""
        if self.bootstrap_password_file is not None:
            self.auth.ensure_initial_administrator()
        self.engine.recover_interrupted()

    def shutdown(self, *, timeout: float = 30.0) -> bool:
        """Stop a running Apply after its current operation and close SQLite; True when nothing was still running."""
        if self.metric_store is not None:
            self.metric_store.finalize_shutdown()
        return self.engine.shutdown(timeout=timeout, close_database=True)

    async def run_sampler(self, stop: asyncio.Event) -> None:
        await self.sampler.run(stop)

    async def run_detection(self) -> None:
        """The first detection of version and capabilities; writing stays locked until it has finished."""
        try:
            await asyncio.to_thread(self.detector.detect)
        except Exception:
            logger.exception("the first capability detection failed")

    async def run_drift(self, stop: asyncio.Event) -> None:
        """The drift check at start, on its interval and after a detected restart or version change."""
        await self.drift.run(stop, lambda: self.detector.poll() is not None)


_ADAPTER_ROLES = {
    AuthRole.ADMINISTRATOR: AdapterRole.ADMINISTRATOR,
    AuthRole.OPERATOR: AdapterRole.OPERATOR,
    AuthRole.READ_ONLY: AdapterRole.READ_ONLY,
}


def _adapter_role(auth: AuthService, actor: Actor) -> AdapterRole:
    """The role a call carries to the adapter: the actor's own, so the contract's role requirements hold."""
    held = auth.role_of_actor(actor.name)
    return AdapterRole.READ_ONLY if held is None else _ADAPTER_ROLES[held]


class _NoCounters:
    """The counter source of an adapter that has none: every query fails, and nothing is proven anyway."""

    def read_counters(self) -> CounterSnapshot:
        message = "this adapter offers no counters"
        raise CounterQueryError(message)


def _counter_source(adapter: DmsAdapter) -> CounterSource | _NoCounters:
    return adapter if hasattr(adapter, "read_counters") else _NoCounters()


def _proven_capabilities(adapter: DmsAdapter) -> frozenset[Capability]:
    """The simulated adapter and a real one with live counters; any other real adapter proves nothing here."""
    if adapter.simulated or hasattr(adapter, "read_live_counters"):
        return available_capabilities(adapter.detect_capabilities())
    return frozenset()


class _NoBackupNeeded:
    """A database that is created now has nothing to back up before its first migration."""

    def check_ready(self) -> None:
        return None

    def create_pre_migration_backup(self, database: Database, *, schema_version: int) -> Path:
        raise NotImplementedError


@dataclass(frozen=True)
class ServiceParts:
    """Parts a caller may replace; everything left out takes the default (simulated adapter, shipped matrix)."""

    adapter: DmsAdapter | None = None
    matrix: CapabilityMatrix | None = None
    backup: BackupService | None = None
    diagnostics: DiagnosticsService | None = None
    login: Callable[[str, str], bool | None] | None = None


def build_services(
    database: Database,
    parts: ServiceParts | None = None,
    options: ServiceOptions | None = None,
    *,
    bootstrap_password_file: Path | None = None,
) -> Services:
    """Wire the services on a migrated database; the default adapter is the simulated one."""
    parts = parts or ServiceParts()
    options = options or ServiceOptions()
    backup = parts.backup
    dms: DmsAdapter = parts.adapter or SimulatedDmsAdapter()
    loaded = parts.matrix or load_matrix()
    registry = default_registry()
    notifications = ChangeNotifications()
    pending = PendingPasswords() if parts.login is not None else None
    audit_log = AuditLog(database)
    auth = AuthService(database, audit_log, options.auth, bootstrap_password_file=bootstrap_password_file)
    detector = CapabilityDetector(dms, loaded, CapabilityRepository(database))
    snapshot = ActualSnapshotStore()
    # The request path reads DMS only through the background snapshot; Apply and drift use ``dms``.
    cached: DmsAdapter = SnapshotAdapter(dms, snapshot)
    staging = StagingService(
        StagingDependencies(
            database=database,
            registry=registry,
            adapter=cached,
            permissions=auth,
            audit=audit_log,
            hasher=Sha512CryptHasher(rounds=options.dms_hash_rounds),
        ),
        StagingOptions(
            lifecycle=DomainLifecycle(first_object_in_change_set=bool(dms.simulated)),
            clock=options.clock,
            changed=lambda: notifications.emit("changes.pending", "dashboard.changed"),
            remember_password=None if pending is None else pending.remember,
        ),
    )
    drift = DriftService(
        DriftDependencies(database, registry, dms, staging, auth, audit_log),
        replace(
            options.drift,
            clock=options.clock,
            changed=lambda: notifications.emit("drift.changed", "dashboard.changed"),
            snapshot=snapshot,
        ),
    )
    credential_check = getattr(dms, "credential_matches", None)
    engine = ApplyEngine(
        ApplyDependencies(database, registry, dms, detector, staging, auth, audit_log),
        ApplyOptions(
            clock=options.clock,
            management_backup=None if backup is None else backup.create_management_backup,
            credential_check=credential_check,
            login_verification=None
            if pending is None or parts.login is None
            else LoginVerification(pending.password_for, parts.login, pending.forget),
            drift_hook=drift.run_trigger,
            progress=lambda: notifications.emit("apply.progress", "changes.pending", "dashboard.changed"),
        ),
    )
    views = DmsViewService(cached, loaded, auth, lambda actor: _adapter_role(auth, actor))
    # An export is an explicit action and reads DMS itself.
    fresh_views = DmsViewService(dms, loaded, auth, lambda actor: _adapter_role(auth, actor))
    if hasattr(dms, "use_cursor_store"):
        dms.use_cursor_store(SqliteCursorStore(database, options.clock))
    sampler = MetricsSampler(
        database,
        _counter_source(dms),
        lambda: _proven_capabilities(dms),
        replace(
            options.sampler,
            changed=lambda: notifications.emit("dashboard.changed"),
            live=getattr(dms, "read_live_counters", None),
        ),
        options.clock,
    )
    return Services(
        database=database,
        adapter=dms,
        matrix=loaded,
        audit_log=audit_log,
        audit=AuditService(database, auth),
        auth=auth,
        staging=staging,
        engine=engine,
        drift=drift,
        detector=detector,
        layouts=DashboardLayoutService(database, audit_log),
        theme_preferences=ThemePreferenceService(database, audit_log),
        views=views,
        dashboard=DashboardService(DashboardDependencies(database, cached, loaded, views, auth), options.sampler),
        timeseries=TimeseriesService(database, cached, auth, options.sampler),
        sampler=sampler,
        compatibility=CompatibilityService(loaded),
        diagnostics=parts.diagnostics
        or DiagnosticsService(
            DiagnosticsDependencies(DnspythonResolver(), SocketTlsProbe(public_only=True), auth, audit_log)
        ),
        transfer=ExportImportService(TransferDependencies(database, fresh_views, staging, auth, audit_log)),
        backup=BackupActions(backup, auth, audit_log),
        notifications=notifications,
        snapshot=snapshot,
        bootstrap_password_file=bootstrap_password_file,
    )


def build_in_memory_services(parts: ServiceParts | None = None, options: ServiceOptions | None = None) -> Services:
    """A migrated in-memory database and the simulated adapter: tests, the OpenAPI export and demos."""
    database = Database(":memory:")
    migrate(database, _NoBackupNeeded())
    return build_services(database, parts, options)


def build_services_from_environment(environ: Mapping[str, str]) -> Services:
    """The services on the database file named by ``DMS_MANAGER_DATABASE``; refuses to start without a backup key.

    The migration needs an encrypted backup first (Requirement 41.3), so a missing or malformed key stops the start.
    """
    path = environ[DATABASE_ENV]
    try:
        keyring = load_keyring(environ)
    except (MissingKeyError, KeyFormatError) as error:
        raise StartupError(str(error)) from error
    database = Database(path)
    backup = BackupService(
        database,
        BackupConfig(Path(environ.get(BACKUP_DIR_ENV, DEFAULT_BACKUP_DIR)), keyring, APP_VERSION),
    )
    migrate(database, backup)
    real_adapter = build_real_adapter(environ, ConfigSnapshotRepository(database), keyring)
    login_config = imap_login_config(environ) if real_adapter is not None else None
    services = build_services(
        database,
        ServiceParts(
            adapter=real_adapter,
            backup=backup,
            matrix=load_matrix(environ=environ),
            login=None if login_config is None else ImapLoginVerifier(login_config).login,
        ),
        bootstrap_password_file=Path(path).parent / CREDENTIAL_FILE,
    )
    if real_adapter is not None:
        metric_store = MetricStore(Path(path).parent / TSDB_DIRECTORY)
        services.use_metric_store(metric_store)
        backup.attach_metrics(metric_store)
    quota_config = config_from_environment(environ)
    if real_adapter is not None and quota_config is not None:
        services.quota_usage = ImapQuotaUsageReader(quota_config, mailbox_lister(real_adapter), background=True)
        services.dashboard.use_quota_usage(services.quota_usage)
    return services
