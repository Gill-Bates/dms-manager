#!/usr/bin/env python3
#
# tests/services/test_data_retention.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Retention steps and resets of the manager's own data: permission, audit, scope and untouched state."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.audit.service import AuditLog
from app.auth.roles import Role
from app.auth.service import SETTING_LOGIN_ATTEMPT_DAYS, AuthError, AuthErrorCode, Principal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    AuditEvent,
    LoginAttemptRepository,
    MetricSample,
    MetricSampleRepository,
    SettingsRepository,
)
from app.metrics.tsdb import IMPORTED_MARKER, TIER_RAW, MetricStore, Point
from app.services.data_retention import (
    ACTION_RESET,
    ACTION_RETENTION,
    TARGET_GEOIP,
    TARGET_LOGIN_ATTEMPTS,
    TARGET_METRICS,
    DataRetentionError,
    DataRetentionService,
)
from app.services.ports import Actor, PermissionDeniedError
from app.settings.registry import KEY_METRICS_AGGREGATE_DAYS, KEY_METRICS_RAW_DAYS
from tests.services.doubles import fresh_database

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
LOGIN = "right"
WRONG_LOGIN = "wrong"
STEP_DAYS = 30
DEFAULT_DAYS = 7
TWO = 2
ADMIN = Principal("session", "root", Role.ADMINISTRATOR, "10.0.0.5", user_id=1)


class _Guard:
    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed

    def require(self, actor: Actor, permission: str) -> None:
        if not self.allowed:
            raise PermissionDeniedError(actor.name, permission)

    def reauthenticate(self, principal: Principal, password: str | None, *, action: str, target: str | None) -> str:
        del principal, action, target
        if password != LOGIN:
            raise AuthError(AuthErrorCode.REAUTH_FAILED, "wrong password")
        return "proof"


class _Geo:
    def __init__(self) -> None:
        self.resets = 0

    def status(self) -> dict[str, dict[str, int] | None]:
        return {"city": {"modified": 1, "bytes": 2048}, "asn": None}

    def reset(self) -> int:
        self.resets += 1
        return 2


def _build(tmp_path: Path, *, allowed: bool = True) -> tuple[DataRetentionService, Database, MetricStore, _Geo]:
    database = fresh_database()
    store = MetricStore(tmp_path / "tsdb")
    geo = _Geo()
    service = DataRetentionService(database, _Guard(allowed=allowed), AuditLog(database), lambda: NOW)
    service.attach_store(store)
    service.attach_geoip(geo)
    return service, database, store, geo


def _audit(database: Database) -> list[tuple[str, str, str | None]]:
    rows = database.query_all("SELECT action, result, target FROM audit_log ORDER BY id")
    return [(row["action"], row["result"], row["target"]) for row in rows]


def _raise_os_error(*_args: object) -> int:
    raise OSError


def _attempts(database: Database, ages_days: tuple[int, ...]) -> None:
    for age in ages_days:
        repository = LoginAttemptRepository(database, lambda age=age: NOW - timedelta(days=age))
        repository.record("ip:1.2.3.4", success=False)


def test_a_metrics_step_is_applied_directly_audited_and_keeps_the_aggregates_longer(tmp_path: Path) -> None:
    service, database, store, _ = _build(tmp_path)
    service.set_retention(ADMIN.actor, TARGET_METRICS, 90)
    settings = SettingsRepository(database)
    assert (settings.get(KEY_METRICS_RAW_DAYS), settings.get(KEY_METRICS_AGGREGATE_DAYS)) == (90, 366)
    assert store.retention_days == (90, 366)
    assert _audit(database) == [(ACTION_RETENTION, "success", "dashboard_metrics:90")]
    assert database.query_all("SELECT 1 FROM change_sets") == []


@pytest.mark.parametrize(("target", "days"), [(TARGET_METRICS, 7), (TARGET_METRICS, 45), (TARGET_GEOIP, 30), ("x", 30)])
def test_a_step_outside_the_allowed_set_is_refused_and_audited(tmp_path: Path, target: str, days: int) -> None:
    service, database, store, _ = _build(tmp_path)
    with pytest.raises(DataRetentionError):
        service.set_retention(ADMIN.actor, target, days)
    assert store.retention_days == (30, 366)
    assert SettingsRepository(database).get(KEY_METRICS_RAW_DAYS) is None
    assert [result for _, result, _ in _audit(database)] == ["failed"]


def test_a_login_attempt_step_purges_older_attempts_and_the_login_keeps_the_longer_horizon(tmp_path: Path) -> None:
    service, database, _, _ = _build(tmp_path)
    _attempts(database, (2, 20, 100))
    service.set_retention(ADMIN.actor, TARGET_LOGIN_ATTEMPTS, STEP_DAYS)
    assert SettingsRepository(database).get(SETTING_LOGIN_ATTEMPT_DAYS) == STEP_DAYS
    assert LoginAttemptRepository(database).count() == TWO


def test_without_the_settings_permission_nothing_changes(tmp_path: Path) -> None:
    service, database, _, geo = _build(tmp_path, allowed=False)
    with pytest.raises(PermissionDeniedError):
        service.set_retention(ADMIN.actor, TARGET_LOGIN_ATTEMPTS, STEP_DAYS)
    with pytest.raises(PermissionDeniedError):
        service.reset(ADMIN, TARGET_GEOIP, confirmed=True, reauth_password=LOGIN)
    with pytest.raises(PermissionDeniedError):
        service.overview(ADMIN.actor)
    assert geo.resets == 0
    assert _audit(database) == []


def test_a_reset_needs_the_confirmation_and_the_password(tmp_path: Path) -> None:
    service, database, _, geo = _build(tmp_path)
    _attempts(database, (1,))
    with pytest.raises(DataRetentionError):
        service.reset(ADMIN, TARGET_LOGIN_ATTEMPTS, confirmed=False, reauth_password=LOGIN)
    with pytest.raises(AuthError):
        service.reset(ADMIN, TARGET_LOGIN_ATTEMPTS, confirmed=True, reauth_password=WRONG_LOGIN)
    with pytest.raises(DataRetentionError):
        service.reset(ADMIN, "audit_log", confirmed=True, reauth_password=LOGIN)
    assert LoginAttemptRepository(database).count() == 1
    assert geo.resets == 0
    assert _audit(database) == []


def test_resetting_the_metrics_clears_series_and_samples_but_keeps_marker_audit_and_attempts(tmp_path: Path) -> None:
    service, database, store, _ = _build(tmp_path)
    store.append_points("mail.inbound", TIER_RAW, [Point(NOW, 3, "real", None, 3)])
    (store.directory / IMPORTED_MARKER).write_text("{}", encoding="utf-8")
    MetricSampleRepository(database).upsert(MetricSample("mail.inbound", NOW, 3, 3))
    _attempts(database, (1,))
    database_audit = AuditLog(database)
    database_audit.record(AuditEvent(actor="earlier", action="x", result="success"))
    service.reset(ADMIN, TARGET_METRICS, confirmed=True, reauth_password=LOGIN)
    assert store.query("mail.inbound", TIER_RAW, NOW - timedelta(days=1), NOW + timedelta(days=1)) == []
    assert (store.directory / IMPORTED_MARKER).exists()
    assert database.query_all("SELECT 1 FROM metric_samples") == []
    assert LoginAttemptRepository(database).count() == 1
    assert _audit(database) == [("x", "success", None), (ACTION_RESET, "success", "dashboard_metrics")]


def test_resetting_login_attempts_and_geolocation_touches_only_their_own_data(tmp_path: Path) -> None:
    service, database, store, geo = _build(tmp_path)
    store.append_points("mail.inbound", TIER_RAW, [Point(NOW, 3, "real", None, 3)])
    _attempts(database, (1, 2))
    assert service.reset(ADMIN, TARGET_LOGIN_ATTEMPTS, confirmed=True, reauth_password=LOGIN) == TWO
    assert service.reset(ADMIN, TARGET_GEOIP, confirmed=True, reauth_password=LOGIN) == TWO
    assert geo.resets == 1
    assert LoginAttemptRepository(database).count() == 0
    assert store.stats()["files"] == 1
    assert [action for action, _, _ in _audit(database)] == [ACTION_RESET, ACTION_RESET]


def test_a_failed_audit_rolls_the_retention_back_and_leaves_the_metric_store_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database, store, _ = _build(tmp_path)

    def fail(self: AuditLog, event: AuditEvent) -> None:
        del self, event
        raise OSError

    monkeypatch.setattr(AuditLog, "record", fail)
    with pytest.raises(OSError):
        service.set_retention(ADMIN.actor, TARGET_METRICS, 90)
    assert SettingsRepository(database).get(KEY_METRICS_RAW_DAYS) is None
    assert store.retention_days == (30, 366)
    assert _audit(database) == []


def test_a_failed_metrics_reset_is_audited_as_failed_and_can_be_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database, store, _ = _build(tmp_path)
    store.append_points("mail.inbound", TIER_RAW, [Point(NOW, 3, "real", None, 3)])
    MetricSampleRepository(database).upsert(MetricSample("mail.inbound", NOW, 3, 3))
    with monkeypatch.context() as patch:
        patch.setattr(MetricSampleRepository, "clear", _raise_os_error)
        with pytest.raises(OSError):
            service.reset(ADMIN, TARGET_METRICS, confirmed=True, reauth_password=LOGIN)
    assert _audit(database) == [(ACTION_RESET, "failed", "dashboard_metrics")]
    assert service.reset(ADMIN, TARGET_METRICS, confirmed=True, reauth_password=LOGIN) == 1
    assert database.query_all("SELECT 1 FROM metric_samples") == []
    assert [result for _, result, _ in _audit(database)] == ["failed", "success"]


def test_a_failing_store_clear_leaves_the_samples_and_audits_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, database, store, _ = _build(tmp_path)
    MetricSampleRepository(database).upsert(MetricSample("mail.inbound", NOW, 3, 3))
    monkeypatch.setattr(MetricStore, "clear", _raise_os_error)
    with pytest.raises(OSError):
        service.reset(ADMIN, TARGET_METRICS, confirmed=True, reauth_password=LOGIN)
    assert len(database.query_all("SELECT 1 FROM metric_samples")) == 1
    assert store.retention_days == (30, 366)
    assert _audit(database) == [(ACTION_RESET, "failed", "dashboard_metrics")]


def test_the_overview_reports_what_is_stored(tmp_path: Path) -> None:
    service, database, _, _ = _build(tmp_path)
    _attempts(database, (1,))
    overview = service.overview(ADMIN.actor)
    assert overview.login_attempts == 1
    assert overview.login_attempt_days == DEFAULT_DAYS
    assert overview.geoip is not None
    assert overview.minimum_days[TARGET_METRICS] == STEP_DAYS
