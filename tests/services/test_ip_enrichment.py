#!/usr/bin/env python3
#
# tests/services/test_ip_enrichment.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.ip_enrichment import DATABASE_FILES, IpEnrichment

TWO_STARTS = 2


class _UpdaterStartError(RuntimeError):
    pass


class _Updater:
    def stop(self) -> None:
        pass


class _Databases:
    def __init__(self, *, start_fails: bool) -> None:
        self.start_fails = start_fails
        self.closed = False
        self.files: set[str] = set()
        self.updaters_started = 0

    def signature(self, kind: str) -> object | None:
        return (1, 1, 1) if kind in self.files else None

    def start_auto_update(self, **_: object) -> object:
        if self.start_fails:
            raise _UpdaterStartError
        self.updaters_started += 1
        return _Updater()

    def lookup(self, _address: str) -> dict[str, object]:
        return {"city": None, "country": None, "asn": None, "provider": None}

    def close(self) -> None:
        self.closed = True

    def clear_caches(self) -> None:
        self.cleared = True


def _service(databases: _Databases) -> IpEnrichment:
    service = object.__new__(IpEnrichment)
    service._databases = databases
    service._lock = threading.Lock()
    service._idle = threading.Condition(service._lock)
    service._in_flight = 0
    service._updater = None
    service._closed = False
    service._resetting = False
    return service


def test_failing_updater_start_does_not_block_close() -> None:
    databases = _Databases(start_fails=True)
    service = _service(databases)
    with pytest.raises(_UpdaterStartError):
        service.lookup_many(["8.8.8.8"])
    closer = threading.Thread(target=service.close, daemon=True)
    closer.start()
    closer.join(timeout=5)
    assert not closer.is_alive()
    assert databases.closed


def test_public_lookup_is_pending_until_both_databases_exist() -> None:
    databases = _Databases(start_fails=False)
    service = _service(databases)
    cold = service.lookup_many(["2a02:c207:3018:6304:d0c0::200", "10.0.0.1"])
    assert cold["2a02:c207:3018:6304:d0c0::200"]["pending"] is True
    assert cold["10.0.0.1"]["global"] is False
    assert "pending" not in cold["10.0.0.1"]
    databases.files = {"city"}
    assert service.lookup_many(["8.8.8.8"])["8.8.8.8"]["pending"] is True
    databases.files = {"city", "asn"}
    assert service.lookup_many(["8.8.8.8"])["8.8.8.8"]["pending"] is False


def test_reset_deletes_both_files_and_downloads_them_again(tmp_path: Path) -> None:
    databases = _Databases(start_fails=False)
    databases.config = SimpleNamespace(resolved_directory=lambda: tmp_path)
    for name in DATABASE_FILES:
        (tmp_path / name).write_bytes(b"x")
    service = _service(databases)
    service.start()
    assert service.reset() == len(DATABASE_FILES)
    assert not any((tmp_path / name).exists() for name in DATABASE_FILES)
    assert databases.closed
    assert databases.cleared
    assert databases.updaters_started == TWO_STARTS
    assert service.reset() == 0


def test_reset_waits_for_a_running_lookup_and_lookups_during_it_get_no_data(tmp_path: Path) -> None:
    databases = _Databases(start_fails=False)
    databases.config = SimpleNamespace(resolved_directory=lambda: tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = databases.lookup

    def slow_lookup(address: str) -> dict[str, object]:
        entered.set()
        release.wait(timeout=5)
        return original(address)

    databases.lookup = slow_lookup
    service = _service(databases)
    lookup = threading.Thread(target=service.lookup_many, args=(["8.8.8.8"],))
    lookup.start()
    assert entered.wait(timeout=5)
    reset = threading.Thread(target=service.reset)
    reset.start()
    reset.join(timeout=0.3)
    assert reset.is_alive()
    assert not databases.closed
    assert service.lookup_many(["8.8.4.4"])["8.8.4.4"]["country"] is None
    release.set()
    lookup.join(timeout=5)
    reset.join(timeout=5)
    assert not reset.is_alive()
    assert databases.closed


class _BlockingUpdater:
    def __init__(self) -> None:
        self.stopping, self.release = threading.Event(), threading.Event()

    def stop(self) -> None:
        self.stopping.set()
        self.release.wait(timeout=5)


def _reset_blocked_in_updater_stop(
    tmp_path: Path,
) -> tuple[IpEnrichment, _Databases, _BlockingUpdater, threading.Thread]:
    databases = _Databases(start_fails=False)
    databases.config = SimpleNamespace(resolved_directory=lambda: tmp_path)
    updater = _BlockingUpdater()

    def start_auto_update(**_: object) -> _BlockingUpdater:
        databases.updaters_started += 1
        return updater

    databases.start_auto_update = start_auto_update
    service = _service(databases)
    service.start()
    reset = threading.Thread(target=service.reset)
    reset.start()
    assert updater.stopping.wait(timeout=5)
    return service, databases, updater, reset


def test_start_during_reset_starts_no_second_updater(tmp_path: Path) -> None:
    service, databases, updater, reset = _reset_blocked_in_updater_stop(tmp_path)
    service.start()
    assert databases.updaters_started == 1
    updater.release.set()
    reset.join(timeout=5)
    assert not reset.is_alive()
    assert databases.updaters_started == TWO_STARTS


def test_close_waits_for_a_running_reset_and_nothing_restarts_afterwards(tmp_path: Path) -> None:
    service, databases, updater, reset = _reset_blocked_in_updater_stop(tmp_path)
    closer = threading.Thread(target=service.close)
    closer.start()
    closer.join(timeout=0.3)
    assert closer.is_alive()
    assert not databases.closed
    updater.release.set()
    reset.join(timeout=5)
    closer.join(timeout=5)
    assert not reset.is_alive()
    assert not closer.is_alive()
    assert databases.closed
    assert databases.updaters_started == 1
    service.start()
    assert databases.updaters_started == 1
