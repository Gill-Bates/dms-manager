#!/usr/bin/env python3
#
# tests/services/test_ip_enrichment.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

from __future__ import annotations

import threading

import pytest

from app.services.ip_enrichment import IpEnrichment


class _UpdaterStartError(RuntimeError):
    pass


class _Updater:
    def stop(self) -> None:
        pass


class _Databases:
    def __init__(self, *, start_fails: bool) -> None:
        self.start_fails = start_fails
        self.closed = False

    def start_auto_update(self, **_: object) -> object:
        if self.start_fails:
            raise _UpdaterStartError
        return _Updater()

    def lookup(self, _address: str) -> dict[str, object]:
        return {"city": None, "country": None, "asn": None, "provider": None}

    def close(self) -> None:
        self.closed = True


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
