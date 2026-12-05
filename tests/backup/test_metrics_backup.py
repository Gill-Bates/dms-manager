#!/usr/bin/env python3
#
# tests/backup/test_metrics_backup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The metric store as the optional, encrypted part of the Management_Backup (Task 26.6, ADR-003)."""

from __future__ import annotations

import stat
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import SettingsRepository
from app.metrics import tsdb_backup
from app.metrics.tsdb import TIER_RAW, MetricStore, Point
from app.security.crypto import KeyRing
from app.services.backup import BackupConfig, BackupService, read_header

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
STEP = timedelta(minutes=5)
PRIVATE_MODE = 0o600
MIN_SERIES_BYTES = 1_500_000
FAIL_ON_CALL = 2  # one series file: move to prev is call 1, move of the staged file is call 2


def _fill(store: MetricStore, count: int, value: int) -> None:
    for index in range(count):
        store.append_point("mail.inbound", TIER_RAW, Point(T0 + index * STEP, value, "log"))


def _values(store: MetricStore) -> list[int | None]:
    return [p.value for p in store.query("mail.inbound", TIER_RAW, T0, T0 + timedelta(days=1))]


@pytest.fixture
def store(tmp_path: Path) -> MetricStore:
    return MetricStore(tmp_path / "tsdb")


@pytest.fixture
def service(database: Database, backup_dir: Path, keyring: KeyRing, store: MetricStore) -> BackupService:
    result = BackupService(database, BackupConfig(backup_dir, keyring, app_version="0.1.0"))
    result.attach_metrics(store)
    return result


def test_a_backup_carries_the_metrics_encrypted_and_restores_them(service: BackupService, store: MetricStore) -> None:
    _fill(store, 6, value=7)
    result = service.create_management_backup()
    sidecar = result.path.with_name(result.path.name + ".tsdb")
    assert read_header(result.path)["metrics"]["files"] >= 1
    assert stat.S_IMODE(sidecar.stat().st_mode) == PRIVATE_MODE
    assert b"mail-inbound" not in sidecar.read_bytes()
    assert b"mail.inbound" not in sidecar.read_bytes()
    _fill(store, 12, value=99)
    protocol = service.restore_management_backup(result.path)
    assert "metrics" in protocol.restored
    assert _values(store) == [7] * 6


def test_a_backup_without_a_metric_store_is_valid_and_restores_the_configuration(
    database: Database, backup_dir: Path, keyring: KeyRing
) -> None:
    SettingsRepository(database).set("marker", "kept")
    plain = BackupService(database, BackupConfig(backup_dir, keyring, app_version="0.1.0"))
    result = plain.create_management_backup()
    assert "metrics" not in read_header(result.path)
    SettingsRepository(database).set("marker", "changed")
    protocol = plain.restore_management_backup(result.path)
    assert protocol.result == "restored"
    assert SettingsRepository(database).all()["marker"] == "kept"


def test_a_missing_or_damaged_metric_part_never_blocks_the_configuration_restore(
    service: BackupService, store: MetricStore, database: Database
) -> None:
    SettingsRepository(database).set("marker", "kept")
    _fill(store, 3, value=5)
    result = service.create_management_backup()
    sidecar = result.path.with_name(result.path.name + ".tsdb")
    SettingsRepository(database).set("marker", "changed")
    for damage in (lambda: sidecar.write_bytes(b"x" * 64), sidecar.unlink):
        damage()
        _fill(store, 2, value=1)
        before = _values(store)
        protocol = service.restore_management_backup(result.path)
        assert protocol.result == "partial"
        assert protocol.reason.startswith("metrics:")
        assert SettingsRepository(database).all()["marker"] == "kept"
        assert "metrics" not in protocol.restored
        assert any(note.startswith("metrics:") for note in protocol.notes)
        assert _values(store) == before


def test_an_interrupted_replacement_leaves_the_previous_store_intact(tmp_path: Path, store: MetricStore) -> None:
    _fill(store, 4, value=3)
    donor = MetricStore(tmp_path / "donor")
    _fill(donor, 9, value=8)
    staged = tmp_path / "staged"
    donor.snapshot_to(staged)
    real_replace = Path.replace
    calls = {"count": 0}

    def flaky(self: Path, target: Path) -> Path:
        calls["count"] += 1
        if calls["count"] == FAIL_ON_CALL:
            message = "simulated crash"
            raise OSError(message)
        return real_replace(self, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "replace", flaky)
        with pytest.raises(OSError, match="simulated crash"):
            store.replace_from(staged)
    assert _values(store) == [3] * 4
    assert _values(MetricStore(store.directory)) == [3] * 4


def test_a_process_killed_midway_is_recovered_to_the_previous_store(tmp_path: Path, store: MetricStore) -> None:
    _fill(store, 4, value=3)
    donor = MetricStore(tmp_path / "donor")
    _fill(donor, 9, value=8)
    staged = tmp_path / "staged"
    donor.snapshot_to(staged)
    real_replace = Path.replace
    calls = {"count": 0}

    def killed(self: Path, target: Path) -> Path:
        calls["count"] += 1
        if calls["count"] >= FAIL_ON_CALL:
            raise KeyboardInterrupt
        return real_replace(self, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "replace", killed)
        patch.setattr(MetricStore, "_settle_replace", lambda _self: None)
        with pytest.raises(KeyboardInterrupt):
            store.replace_from(staged)
    assert _values(MetricStore(store.directory)) == [3] * 4


def test_a_completed_replacement_is_atomic_and_repeatable(tmp_path: Path, store: MetricStore) -> None:
    _fill(store, 4, value=3)
    donor = MetricStore(tmp_path / "donor")
    _fill(donor, 9, value=8)
    staged = tmp_path / "staged"
    donor.snapshot_to(staged)
    for _ in range(2):
        assert store.replace_from(staged) >= 1
        assert _values(store) == [8] * 9
    assert not [p for p in store.directory.iterdir() if p.name.startswith((".replace", ".prev"))]


def test_a_tampered_metric_part_makes_the_restore_partial_and_keeps_the_previous_store(
    service: BackupService, store: MetricStore
) -> None:
    _fill(store, 3, value=5)
    result = service.create_management_backup()
    sidecar = result.path.with_name(result.path.name + ".tsdb")
    data = bytearray(sidecar.read_bytes())
    data[-5] ^= 0xFF
    sidecar.write_bytes(bytes(data))
    _fill(store, 2, value=1)
    before = _values(store)
    protocol = service.restore_management_backup(result.path)
    assert protocol.result == "partial"
    assert _values(store) == before
    assert not [p for p in store.directory.iterdir() if p.name.startswith((".replace", ".prev"))]


def test_the_pre_restore_safety_backup_carries_the_metric_store_and_can_bring_it_back(
    service: BackupService, store: MetricStore, backup_dir: Path
) -> None:
    _fill(store, 3, value=5)
    first = service.create_management_backup()
    _fill(store, 4, value=9)
    protocol = service.restore_management_backup(first.path)
    assert protocol.result == "restored"
    assert _values(store) == [5] * 3
    safety = backup_dir / protocol.safety_backup
    assert "metrics" in read_header(safety)
    service.restore_management_backup(safety)
    assert _values(store)[:4] == [9] * 4


def test_the_metric_part_is_sealed_in_blocks_so_memory_stays_bounded(
    service: BackupService, store: MetricStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tsdb_backup, "CHUNK_BYTES", 64 * 1024)
    for index in range(40000):  # about 1.9 MiB of series data
        store.append_point("mail.inbound", TIER_RAW, Point(T0 + index * STEP, 7, "log"))
    size = sum(p.stat().st_size for p in store.directory.iterdir() if p.is_file())
    assert size > MIN_SERIES_BYTES
    tracemalloc.start()
    result = service.create_management_backup()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < size * 0.7 + 400_000  # the series are never held whole: block, copy buffers and the database copy
    assert service.restore_management_backup(result.path).result == "restored"


def test_a_metric_archive_beyond_the_size_cap_is_refused_with_a_clear_error(
    tmp_path: Path, store: MetricStore, keyring: KeyRing, monkeypatch: pytest.MonkeyPatch
) -> None:

    _fill(store, 2000, value=3)
    target = tmp_path / "part.tsdb"
    key = keyring.active
    tsdb_backup.pack_sealed(store, target, lambda block, aad: block + aad)
    monkeypatch.setattr(tsdb_backup, "MAX_UNPACKED_BYTES", 1024)
    with pytest.raises(tsdb_backup.MetricsArchiveError, match="too large"):
        tsdb_backup.unpack_sealed(target, tmp_path, lambda sealed, aad: sealed[: -len(aad)])
    assert key is not None


def test_a_failed_seal_leaves_no_half_written_part_and_never_removes_a_foreign_file(
    tmp_path: Path, store: MetricStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill(store, 50, value=3)
    monkeypatch.setattr(tsdb_backup, "CHUNK_BYTES", 256)
    target = tmp_path / "part.tsdb"

    def fail_after_first_frame(block: bytes, aad: bytes) -> bytes:
        if aad[:8] != bytes(8):
            message = "seal failed"
            raise OSError(message)
        return block

    with pytest.raises(OSError, match="seal failed"):
        tsdb_backup.pack_sealed(store, target, fail_after_first_frame)
    assert not target.exists()
    tsdb_backup.pack_sealed(store, target, lambda block, _aad: block)
    foreign = target.read_bytes()
    with pytest.raises(FileExistsError):
        tsdb_backup.pack_sealed(store, target, lambda block, _aad: block)
    assert target.read_bytes() == foreign
