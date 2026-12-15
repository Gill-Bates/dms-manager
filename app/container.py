#!/usr/bin/env python3
#
# app/container.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Composition root: the services of the Management_App wired on one database and one DMS_Adapter.

Without a real adapter the services run on the simulated one; the adapter and every answer derived from
it carry the simulation mark. A real adapter is built only from the environment (Requirement 47.11).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app import __version__
from app.adapters.base import DmsAdapter
from app.adapters.capability_detector import CapabilityDetector
from app.adapters.capability_matrix import CapabilityMatrix, load_matrix
from app.adapters.contract import Role as AdapterRole
from app.adapters.imap_login import HOST_ENV as DMS_HOST_ENV
from app.adapters.imap_login import ImapLoginVerifier
from app.adapters.imap_login import config_from_environment as imap_login_config
from app.adapters.imap_quota import ImapQuotaUsageReader, config_from_environment, mailbox_lister
from app.adapters.incompatible import IncompatibleDmsAdapter
from app.adapters.registry import build_real_adapter
from app.adapters.simulated import CounterQueryError, CounterSnapshot, SimulatedDmsAdapter
from app.adapters.tls_trust import optional_path
from app.adapters.v17.logcursor import SqliteCursorStore
from app.adapters.version_declaration import SHIPPED_RELEASE, declaration_from_environment
from app.apply.engine import DEFAULT_HANDLER_END_WAIT, ApplyDependencies, ApplyEngine, ApplyOptions
from app.apply.verify import LoginVerification
from app.audit.service import AuditLog, AuditService
from app.auth.bootstrap import CREDENTIAL_FILE
from app.auth.roles import Role as AuthRole
from app.auth.service import AuthOptions, AuthService
from app.config.runtime_defaults import CONFIG_DIR_ENV, MANAGED_DIR_ENV, TLS_DIR_ENV, with_internal_defaults
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import CapabilityRepository, ConfigSnapshotRepository
from app.db.sqlite.schema import initialize_schema
from app.executor_link import ExecutorLink, read_dms_state
from app.metrics.takeover import import_metric_samples
from app.metrics.tsdb import MetricStore
from app.provisioning.state import config_state
from app.runtime.startup_phase import when_setup_completes
from app.schemas.capabilities import Capability
from app.security.crypto import KeyFormatError, MissingKeyError, load_keyring
from app.security.dms_password_hash import DEFAULT_ROUNDS, Sha512CryptHasher
from app.services.actual_snapshot import ActualSnapshotStore, SnapshotAdapter
from app.services.backup import BackupConfig, BackupService
from app.services.backup_actions import BackupActions
from app.services.compatibility import CompatibilityService
from app.services.dashboard import DashboardDependencies, DashboardService
from app.services.dashboard_layout import DashboardLayoutService
from app.services.data_retention import DataRetentionService
from app.services.deployment_probe import SMTP_PORT, ProbeEndpoints, SocketDeploymentProbe
from app.services.diagnostics import DiagnosticsDependencies, DiagnosticsService
from app.services.dkim_install import DkimInstall
from app.services.dkim_reuse import DkimReuse, DkimReuseResult
from app.services.dms_connection import observe_connection
from app.services.dms_views import DmsViewService
from app.services.dns_resolver import DnspythonResolver
from app.services.drift import DriftDependencies, DriftError, DriftOptions, DriftService
from app.services.export_import import ExportImportService, TransferDependencies
from app.services.live_watch import run_live_watch
from app.services.log_tail import LOG_TAIL_SECONDS, LogTailService
from app.services.mail_objects import DomainLifecycle
from app.services.metrics_sampler import CounterSource, MetricsSampler, SamplerOptions, available_capabilities
from app.services.notifications import ChangeNotifications
from app.services.onboarding import OnboardingOptions, OnboardingService
from app.services.onboarding_activation import (
    ACTIVATION_EVENT,
    ACTIVATION_MONITOR_SECONDS,
    RETRYABLE_REFUSAL,
    ActivationOptions,
    ActivationService,
)
from app.services.onboarding_verification import CheckName
from app.services.pending_passwords import PendingPasswords
from app.services.ports import Actor, PermissionDeniedError
from app.services.quota_usage import QuotaUsageSource
from app.services.readiness import DmsConnection
from app.services.setting_status import SettingStatus, setting_statuses
from app.services.spam_rules import SpamRules
from app.services.staging import StagingDependencies, StagingOptions, StagingService
from app.services.theme_preference import ThemePreferenceService
from app.services.timeseries import TimeseriesService
from app.services.tls_probe import SocketTlsProbe
from app.services.update_check import UpdateCheckService
from app.settings.registry import default_registry
from app.startup import SECRETS_DIR_ENV, StartupError, parse_port

logger = logging.getLogger(__name__)

STARTING_POINT_ATTEMPTS = 3
STARTING_POINT_PAUSE = 2.0
DATABASE_ENV = "DMS_MANAGER_DATABASE"
TSDB_DIRECTORY = "tsdb"
BACKUP_DIR_ENV = "DMS_MANAGER_BACKUP_DIR"
SMTP_PORT_ENV = "DMS_MANAGER_SMTP_PORT"
APP_VERSION = __version__
DEFAULT_BACKUP_DIR = "backups"


@dataclass(frozen=True)
class ServiceOptions:
    """Tunable parts of the wiring; the defaults are the production ones, tests lower the hash cost."""

    auth: AuthOptions = field(default_factory=AuthOptions)
    dms_hash_rounds: int = DEFAULT_ROUNDS
    sampler: SamplerOptions = field(default_factory=SamplerOptions)
    drift: DriftOptions = field(default_factory=DriftOptions)
    handler_end_wait: float = DEFAULT_HANDLER_END_WAIT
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
    log_tail: LogTailService
    data_retention: DataRetentionService
    bootstrap_password_file: Path | None = None
    quota_usage: QuotaUsageSource | None = None
    onboarding: OnboardingService | None = None
    activation: ActivationService | None = None
    dkim_managed_dir: Path | None = None
    dkim_config_dir: Path | None = None
    update_check: UpdateCheckService | None = None

    metric_store: MetricStore | None = None

    def reuse_dkim_key(self, actor: Actor, domain: str, selector: str) -> DkimReuseResult:
        return self._dkim_reuse().reuse(actor, domain, selector)

    def dkim_reuse_offered(self, actor: Actor, domain: str, selector: str) -> bool:
        return self._dkim_reuse().offered(actor, domain, selector)

    def install_dkim_key(self, actor: Actor, domain: str, selector: str) -> bool:
        return self._dkim_install().install(actor, domain, selector)

    def select_dkim_selector(self, actor: Actor, domain: str, selector: str) -> bool:
        return self._dkim_install().select(actor, domain, selector)

    def dkim_install_offered(self, actor: Actor, domain: str, selector: str) -> bool:
        return self._dkim_install().install_offered(actor, domain, selector)

    def dkim_selectors(self, domain: str) -> tuple[tuple[str, ...], str | None]:
        """The selectors with a key on this server and the one the selector map names."""
        install = self._dkim_install()
        return install.selectors(domain), install.selected(domain)

    def spam_rules(self) -> SpamRules:
        return SpamRules(self.views, self.audit_log)

    def _dkim_install(self) -> DkimInstall:
        return DkimInstall(self.auth, self.audit_log, self.dkim_managed_dir, self.dkim_config_dir)

    def _dkim_reuse(self) -> DkimReuse:
        return DkimReuse(self.auth, self.audit_log, self.dkim_config_dir)

    def use_metric_store(self, store: MetricStore) -> None:
        """Route samples and time-series reads to the embedded store and take over the old SQLite rows once."""
        import_metric_samples(self.database, store)
        self.metric_store = store
        self.sampler.attach_store(store)
        self.data_retention.attach_store(store)
        self.timeseries.attach_store(store)
        self.dashboard.use_metric_store(store)

    def dms_connection(self) -> DmsConnection:
        """The DMS connection signal of this request; answered from cached facts, it never asks DMS."""
        offered = None if self.onboarding is None else self.onboarding.offer().offered
        if offered and self.activation is not None and self.activation.setup_finished():
            # A finished wizard is not offered again; the notice names the connection state, not "Start setup".
            offered = False
        return observe_connection(self.adapter, self.snapshot, setup_offered=offered)

    def setting_statuses(self, actor: Actor) -> list[SettingStatus]:
        """Availability of every managed setting for the active adapter and the current detection."""
        self.auth.require(actor, "config.view")
        return setting_statuses(self.staging.registry, self.detector.current(), simulated=bool(self.adapter.simulated))

    def start(self) -> None:
        """Mark Applies a restart left running as interrupted (Requirement 43.9); detection is ``run_detection``."""
        if self.bootstrap_password_file is not None:
            self.auth.ensure_initial_administrator()
        self.engine.recover_interrupted()

    def shutdown(self, *, timeout: float = 30.0) -> bool:
        """Stop a running Apply after its current operation and close SQLite; True when nothing was still running."""
        if self.metric_store is not None:
            try:
                self.metric_store.finalize_shutdown()
            except BaseException:
                try:
                    self.engine.shutdown(timeout=timeout, close_database=True)
                except Exception:
                    logger.exception("apply engine shutdown failed while metric finalization was already failing")
                raise
        return self.engine.shutdown(timeout=timeout, close_database=True)

    def setup_complete(self) -> bool:
        """The setup gate of the background reads: no wizard, or a Desired_State_Snapshot exists."""
        return self.onboarding is None or self.drift.is_initialized()

    async def await_setup(self, stop: asyncio.Event) -> bool:
        """Wait for the setup gate; False when ``stop`` came first. Opening it restarts the start-up phase."""
        return await when_setup_completes(stop, lambda: asyncio.to_thread(self.setup_complete))

    async def run_sampler(self, stop: asyncio.Event) -> None:
        logger.debug("metrics sampler loop start")
        await self.sampler.run(stop)
        logger.debug("metrics sampler loop stop")

    async def run_detection(self) -> None:
        """The first detection of version and capabilities; writing stays locked until it has finished."""
        logger.debug("first capability detection start")
        try:
            await asyncio.to_thread(self.detector.detect)
        except Exception:
            logger.exception("the first capability detection failed")
        else:
            logger.debug("first capability detection done")

    async def run_live_watch(self, stop: asyncio.Event) -> None:
        """Observe queue and services once for all browsers and announce changes over the event stream."""
        emit = self.notifications.emit
        logger.debug("live watch loops start")
        async with asyncio.TaskGroup() as loops:
            loops.create_task(run_live_watch(self.views.observe_live, emit, stop))
            loops.create_task(run_live_watch(self.log_tail.observe, emit, stop, interval=LOG_TAIL_SECONDS))
        logger.debug("live watch loops stop")

    async def run_update_check(self, stop: asyncio.Event) -> None:
        """The background refresh of the update check; absent in tests and demos, so they never reach GitHub."""
        if self.update_check is not None:
            await self.update_check.run(stop)

    async def run_activation_monitor(self, stop: asyncio.Event) -> None:
        """Continue an authorized activation and announce each visible progress change."""
        activation = self.activation
        if activation is None:
            logger.debug("activation monitor not started: no activation service")
            return
        logger.debug("activation monitor loop start")
        while not stop.is_set():
            try:
                if await asyncio.to_thread(activation.advance):
                    logger.debug("activation progress changed")
                    self.notifications.emit(ACTIVATION_EVENT)
            except Exception:
                logger.exception("activation monitor tick failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), ACTIVATION_MONITOR_SECONDS)
        logger.debug("activation monitor loop stop")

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
    """Wire services on the current schema; the default adapter is the simulated one."""
    initialize_schema(database)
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
            connection=lambda: observe_connection(dms, snapshot),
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
            handler_end_wait=options.handler_end_wait,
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
        dashboard=DashboardService(
            DashboardDependencies(
                database, cached, loaded, views, auth, first_drift_round_pending=lambda: drift.first_round_pending
            ),
            options.sampler,
        ),
        timeseries=TimeseriesService(database, cached, auth, options.sampler, clock=options.clock),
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
        log_tail=LogTailService(dms, views, options.clock),
        data_retention=DataRetentionService(database, auth, audit_log, options.clock),
        bootstrap_password_file=bootstrap_password_file,
    )


def build_in_memory_services(parts: ServiceParts | None = None, options: ServiceOptions | None = None) -> Services:
    """A current-schema in-memory database and the simulated adapter: tests, the OpenAPI export and demos."""
    database = Database(":memory:")
    return build_services(database, parts, options)


def build_services_from_environment(environ: Mapping[str, str]) -> Services:
    """The services on the database file named by ``DMS_MANAGER_DATABASE``; refuses to start without a backup key.

    The migration needs an encrypted backup first (Requirement 41.3), so a missing or malformed key stops the start.
    """
    environ = with_internal_defaults(environ)
    check_database_setting(environ)
    config_dir = environ.get(CONFIG_DIR_ENV, "").strip()
    managed_dir = environ.get(MANAGED_DIR_ENV, "").strip()
    if config_dir and not managed_dir:
        message = f"{CONFIG_DIR_ENV} is set but {MANAGED_DIR_ENV} is missing"
        raise StartupError(message)
    path = environ[DATABASE_ENV]
    try:
        keyring = load_keyring(environ)
    except (MissingKeyError, KeyFormatError) as error:
        raise StartupError(str(error)) from error
    database = Database(path)
    initialize_schema(database)
    backup = BackupService(
        database,
        BackupConfig(Path(environ.get(BACKUP_DIR_ENV, DEFAULT_BACKUP_DIR)), keyring, APP_VERSION),
    )
    real_adapter = build_real_adapter(environ, ConfigSnapshotRepository(database), keyring)
    productive = real_adapter is not None and not isinstance(real_adapter, IncompatibleDmsAdapter)
    login_config = imap_login_config(environ) if productive else None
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
    if productive:
        metric_store = MetricStore(Path(path).parent / TSDB_DIRECTORY)
        services.use_metric_store(metric_store)
        backup.attach_metrics(metric_store)
    services.update_check = UpdateCheckService(lambda: APP_VERSION, lambda: SHIPPED_RELEASE.version)
    services.dkim_managed_dir = _optional_path(environ, MANAGED_DIR_ENV)
    services.dkim_config_dir = _optional_path(environ, CONFIG_DIR_ENV)
    if config_dir:
        # Without a readable config root the wizard is not offered (fail closed).
        services.onboarding = OnboardingService(
            database, services.auth, services.audit_log, lambda: config_state(Path(config_dir))
        ).with_options(
            OnboardingOptions(
                key_ring=lambda: keyring,
            )
        )
        declared = declaration_from_environment(environ)
        services.activation = ActivationService(
            database,
            services.auth,
            services.audit_log,
            services.onboarding,
            ActivationOptions(
                artifact_dir=Path(managed_dir),
                staging=services.staging,
                deployment_probe=_deployment_probe(environ),
                dms_state=_dms_state_reader(),
                not_measured=_NOT_MEASURED,
                endpoint=environ.get(DMS_HOST_ENV, "").strip() or "the mail server",
                declared_version=declared.version,
                declared_digest=declared.image_digest,
                tls_dir=_optional_path(environ, TLS_DIR_ENV),
                manager_secrets_dir=_optional_path(environ, SECRETS_DIR_ENV),
                config_dir=Path(config_dir),
                on_verified=lambda actor, address, recorder: create_starting_point(
                    services.drift,
                    actor,
                    address,
                    recorder,
                    refresh_version=getattr(real_adapter, "refresh_version", None),
                ),
            ),
        )
    quota_config = config_from_environment(environ)
    if productive and quota_config is not None:
        services.quota_usage = ImapQuotaUsageReader(
            quota_config,
            mailbox_lister(real_adapter),
            background=True,
            changed=lambda: services.notifications.emit("dashboard.changed"),
        )
        services.dashboard.use_quota_usage(services.quota_usage)
    return services


# Image version, digest and an approved target are not observable without the Docker socket.
_NOT_MEASURED = frozenset({CheckName.VERSION, CheckName.IMAGE_DIGEST, CheckName.TARGET_STATE})


def _dms_state_reader() -> Callable[[], dict[str, Any] | None] | None:
    return read_dms_state if ExecutorLink.from_environment().available else None


def _deployment_probe(environ: Mapping[str, str]) -> SocketDeploymentProbe | None:
    login = imap_login_config(environ)
    if login is None:
        return None
    return SocketDeploymentProbe(
        ProbeEndpoints(
            login.host,
            _smtp_port(environ),
            login.port,
            tls_dir=_optional_path(environ, TLS_DIR_ENV),
        )
    )


def _smtp_port(environ: Mapping[str, str]) -> int:
    text = environ.get(SMTP_PORT_ENV, "").strip()
    if not text:
        return SMTP_PORT
    return parse_port(SMTP_PORT_ENV, text)


def check_database_setting(environ: Mapping[str, str]) -> None:
    """Refuse a database setting that is present but blank instead of starting without the Management_API."""
    if DATABASE_ENV in environ and not environ[DATABASE_ENV].strip():
        message = f"{DATABASE_ENV} is set but empty: name the database file or remove the variable"
        raise StartupError(message)
    if environ.get(DATABASE_ENV, "").strip() == ":memory:":
        message = f"{DATABASE_ENV} must name a persistent database file, not ':memory:'"
        raise StartupError(message)


def create_starting_point(
    drift: DriftService,
    actor: Actor,
    address: str,
    recorder: str | None = None,
    *,
    refresh_version: Callable[[], None] | None = None,
) -> str | None:
    """The refusal code of the starting point after a verified setup, None when it exists."""
    # The version lock is a cached background result; while it says "unreachable" every inventory read is refused
    # (actual_incomplete). Refresh it before each try and retry that one code a bounded number of times.
    refused: str | None = None
    for attempt in range(STARTING_POINT_ATTEMPTS):
        if attempt:
            time.sleep(STARTING_POINT_PAUSE * attempt)
        if refresh_version is not None:
            try:
                refresh_version()
            except Exception:
                logger.warning("refreshing the DMS version before the starting point failed", exc_info=True)
        try:
            drift.initialize_after_onboarding(actor, {address}, recorder=recorder)
        except DriftError as error:
            refused = error.code
            if refused != RETRYABLE_REFUSAL:
                return refused
        except PermissionDeniedError:
            return "permission_denied"
        else:
            return None
    return refused


def _optional_path(environ: Mapping[str, str], name: str) -> Path | None:
    return optional_path(environ.get(name, ""))
