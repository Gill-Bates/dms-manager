#!/usr/bin/env python3
#
# tests/services/test_ip_enrichment.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

from __future__ import annotations

import logging
import threading

import pytest

from app.services.ip_enrichment import IpEnrichment, _log_debug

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


def test_a_checked_database_file_is_info_and_other_library_debug_stays_debug(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="app.services.ip_enrichment"):
        _log_debug("GeoLite2-City.mmdb OK (type=GeoLite2-City, build=2026-12-04)")
        _log_debug("GeoLite2-ASN.mmdb OK (type=GeoLite2-ASN, build=2026-12-07)")
        _log_debug("checking for a newer database")
    levels = [(record.levelno, record.getMessage()) for record in caplog.records]
    assert levels == [
        (logging.INFO, "GeoLite2-City.mmdb OK (type=GeoLite2-City, build=2026-12-04)"),
        (logging.INFO, "GeoLite2-ASN.mmdb OK (type=GeoLite2-ASN, build=2026-12-07)"),
        (logging.DEBUG, "checking for a newer database"),
    ]
