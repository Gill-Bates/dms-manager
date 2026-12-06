#!/usr/bin/env python3
#
# app/services/data_retention.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Data retention and reset of the manager's own observation data (Requirement 53).

Covers the dashboard metrics, the IP geolocation databases and the login attempts. A retention step is applied
directly and audited, without a change set. A reset needs the confirmation and the password of the acting user and
leaves the audit log and every other state untouched. Nothing here writes to DMS.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from app.auth.roles import PERMISSION_SETTINGS
from app.auth.service import SETTING_LOGIN_ATTEMPT_DAYS
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent, LoginAttemptRepository, MetricSampleRepository, SettingsRepository
from app.metrics.retention import MIN_AGGREGATE_DAYS, MIN_RAW_DAYS
from app.metrics.tsdb import MetricStore
from app.services.ports import Actor, AuditSink, PermissionChecker
from app.settings.registry import KEY_METRICS_AGGREGATE_DAYS, KEY_METRICS_RAW_DAYS

if TYPE_CHECKING:
    from app.auth.service import Principal

RETENTION_STEPS = (7, 30, 90, 180, 365)
TARGET_METRICS = "dashboard_metrics"
TARGET_GEOIP = "ip_geolocation"
TARGET_LOGIN_ATTEMPTS = "login_attempts"
TARGETS = (TARGET_METRICS, TARGET_GEOIP, TARGET_LOGIN_ATTEMPTS)
RETENTION_TARGETS = (TARGET_METRICS, TARGET_LOGIN_ATTEMPTS)
ACTION_RETENTION = "data.retention.set"
ACTION_RESET = "data.reset"
RESULT_SUCCESS = "success"
RESULT_FAILED = "failed"
DEFAULT_LOGIN_ATTEMPT_DAYS = 7
MESSAGE_METRICS_MINIMUM = f"The dashboard needs at least {MIN_RAW_DAYS} days of metrics."
MESSAGE_NO_RETENTION = "This data has no retention setting."
MESSAGE_STEPS = "Choose one of 7, 30, 90, 180 or 365 days."
MESSAGE_TARGET = "Unknown data target."
MESSAGE_CONFIRM = "The reset must be confirmed."
MESSAGE_GEOIP = "The IP geolocation databases are not available."


class DataRetentionError(ValueError):
    """The request was refused before anything changed."""


class GeoIpData(Protocol):
    def status(self) -> dict[str, dict[str, int] | None]: ...

    def reset(self) -> int: ...


class ReauthGuard(PermissionChecker, Protocol):
    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> str: ...


@dataclass(frozen=True)
class DataOverview:
    """What is stored per target; None marks a figure that could not be read."""

    metrics_bytes: int | None
    metrics_files: int | None
    metrics_raw_days: int
    geoip: dict[str, dict[str, int] | None] | None
    login_attempts: int | None
    login_attempt_days: int
    minimum_days: dict[str, int]


class DataRetentionService:
    def __init__(
        self,
        database: Database,
        permissions: ReauthGuard,
        audit: AuditSink,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = database
        self._permissions = permissions
        self._audit = audit
        self._clock = clock
        self._settings = SettingsRepository(database, clock)
        self._attempts = LoginAttemptRepository(database, clock)
        self._samples = MetricSampleRepository(database, clock)
        self._store: MetricStore | None = None
        self._geoip: GeoIpData | None = None
        self._busy = threading.Lock()

    def attach_store(self, store: MetricStore) -> None:
        self._store = store

    def attach_geoip(self, geoip: GeoIpData) -> None:
        self._geoip = geoip

    def overview(self, actor: Actor) -> DataOverview:
        self._permissions.require(actor, PERMISSION_SETTINGS)
        stats = None if self._store is None else self._store.stats()
        raw = self._settings.get(KEY_METRICS_RAW_DAYS)
        attempts = self._settings.get(SETTING_LOGIN_ATTEMPT_DAYS)
        return DataOverview(
            metrics_bytes=None if stats is None else stats["bytes"],
            metrics_files=None if stats is None else stats["files"],
            metrics_raw_days=raw if isinstance(raw, int) else MIN_RAW_DAYS,
            geoip=None if self._geoip is None else self._geoip.status(),
            login_attempts=self._attempts.count(),
            login_attempt_days=attempts if isinstance(attempts, int) else DEFAULT_LOGIN_ATTEMPT_DAYS,
            minimum_days={TARGET_METRICS: MIN_RAW_DAYS, TARGET_LOGIN_ATTEMPTS: RETENTION_STEPS[0]},
        )

    def set_retention(self, actor: Actor, target: str, days: int) -> None:
        """Apply a retention step now and audit it; the step applies at the next purge and, for logins, immediately."""
        self._permissions.require(actor, PERMISSION_SETTINGS)
        try:
            self._validate_retention(target, days)
        except DataRetentionError:
            self._record(actor, ACTION_RETENTION, f"{target}:{days}", RESULT_FAILED)
            raise
        with self._busy, self._db.transaction():
            if target == TARGET_METRICS:
                aggregate = max(MIN_AGGREGATE_DAYS, days)
                self._settings.set(KEY_METRICS_RAW_DAYS, days)
                self._settings.set(KEY_METRICS_AGGREGATE_DAYS, aggregate)
            else:
                self._settings.set(SETTING_LOGIN_ATTEMPT_DAYS, days)
                self._attempts.purge_before(self._clock() - timedelta(days=days))
            self._record(actor, ACTION_RETENTION, f"{target}:{days}", RESULT_SUCCESS)
            # The store follows the committed settings (the sampler re-reads them at each maintenance).
        if target == TARGET_METRICS and self._store is not None:
            self._store.set_retention(days, max(MIN_AGGREGATE_DAYS, days))

    def reset(self, principal: Principal, target: str, *, confirmed: bool, reauth_password: str | None) -> int:
        """Delete all stored data of one target after the confirmation and the user's password; audited."""
        actor = principal.actor
        self._permissions.require(actor, PERMISSION_SETTINGS)
        if target not in TARGETS:
            raise DataRetentionError(MESSAGE_TARGET)
        if not confirmed:
            raise DataRetentionError(MESSAGE_CONFIRM)
        self._permissions.reauthenticate(principal, reauth_password, action=ACTION_RESET, target=target)
        with self._busy:
            try:
                removed = self._delete(target)
            except Exception:
                self._record(actor, ACTION_RESET, target, RESULT_FAILED)
                raise
            self._record(actor, ACTION_RESET, target, RESULT_SUCCESS)
        return removed

    def _validate_retention(self, target: str, days: int) -> None:
        if target not in RETENTION_TARGETS:
            raise DataRetentionError(MESSAGE_NO_RETENTION)
        if days not in RETENTION_STEPS:
            raise DataRetentionError(MESSAGE_STEPS)
        if target == TARGET_METRICS and days < MIN_RAW_DAYS:
            raise DataRetentionError(MESSAGE_METRICS_MINIMUM)

    def _delete(self, target: str) -> int:
        if target == TARGET_LOGIN_ATTEMPTS:
            with self._db.transaction():
                return self._attempts.clear()
        if target == TARGET_METRICS:
            removed = 0 if self._store is None else self._store.clear()
            with self._db.transaction():
                return removed + self._samples.clear()
        if self._geoip is None:
            raise DataRetentionError(MESSAGE_GEOIP)
        return self._geoip.reset()

    def _record(self, actor: Actor, action: str, target: str, result: str) -> None:
        self._audit.record(
            AuditEvent(actor=actor.name, action=action, result=result, target=target, source_ip=actor.source_ip)
        )
