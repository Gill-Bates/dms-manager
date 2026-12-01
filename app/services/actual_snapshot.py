#!/usr/bin/env python3
#
# app/services/actual_snapshot.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The last background reading of the Actual_State, served to every request.

The GUI request path (staging, lists, review, tiles, status) never asks DMS: it reads this snapshot through
``SnapshotAdapter``. Only the background drift reading and an Apply (preflight, plan, apply, verify) use
the real adapter. A reading that fails keeps the last good answer of that operation.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.adapters.base import (
    CapabilityObservation,
    DmsAdapter,
    DmsRepr,
    OperationCall,
    OperationResult,
)
from app.adapters.contract import OperationStatus, Role, VersionResult
from app.db.sqlite.repositories import utc_now
from app.schemas.domain import ObservationState, SettingValue
from app.services.actual_state import ActualState

logger = logging.getLogger(__name__)

LOADING_TEXT = "Loading actual state…"
MAX_DKIM_DOMAINS = 100
_LISTS = ("list-domains", "list-mailboxes", "list-aliases", "read-service-status")
_DKIM = "read-dkim-status"

type ResultKey = tuple[str, str]


@dataclass(frozen=True)
class Snapshot:
    """What one background reading observed; ``read_at`` is the time it was taken."""

    read_at: datetime
    state: ActualState
    results: Mapping[ResultKey, OperationResult]
    capabilities: tuple[CapabilityObservation, ...] | None


@dataclass
class ActualSnapshotStore:
    """Holds the newest snapshot; reading it never blocks on DMS."""

    _snapshot: Snapshot | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def current(self) -> Snapshot | None:
        with self._lock:
            return self._snapshot

    def reset(self) -> None:
        """Forget the snapshot, as after a restart: lists show the loading state until the next reading."""
        with self._lock:
            self._snapshot = None

    @property
    def ready(self) -> bool:
        return self.current() is not None

    @property
    def read_at(self) -> datetime | None:
        snapshot = self.current()
        return None if snapshot is None else snapshot.read_at

    def refresh(self, adapter: DmsAdapter, state: ActualState, clock: Callable[[], datetime] = utc_now) -> Snapshot:
        """Read the listings and capabilities from ``adapter`` and publish them together with ``state``."""
        previous = self.current()
        results = {} if previous is None else dict(previous.results)
        for name in _LISTS:
            self._keep_good(results, (name, ""), _call(adapter, name, {}))
        domains = results.get(("list-domains", ""))
        names = (
            sorted(item.name for item in domains.data)
            if domains and domains.status is OperationStatus.SUCCEEDED
            else []
        )
        for name in names[:MAX_DKIM_DOMAINS]:
            self._keep_good(results, (_DKIM, name), _call(adapter, _DKIM, {"domain": name}))
        capabilities = _capabilities(adapter, None if previous is None else previous.capabilities)
        snapshot = Snapshot(clock(), state, results, capabilities)
        with self._lock:
            self._snapshot = snapshot
        return snapshot

    @staticmethod
    def _keep_good(results: dict[ResultKey, OperationResult], key: ResultKey, new: OperationResult | None) -> None:
        if new is None:
            return
        old = results.get(key)
        if new.status is OperationStatus.SUCCEEDED or old is None or old.status is not OperationStatus.SUCCEEDED:
            results[key] = new


def _call(adapter: DmsAdapter, name: str, parameters: dict[str, Any]) -> OperationResult | None:
    try:
        return adapter.run_operation(OperationCall(operation=name, parameters=parameters, role=Role.READ_ONLY))
    except Exception:
        logger.warning("background reading of %s failed", name, exc_info=True)
        return None


def _capabilities(
    adapter: DmsAdapter, previous: tuple[CapabilityObservation, ...] | None
) -> tuple[CapabilityObservation, ...] | None:
    try:
        return tuple(adapter.detect_capabilities())
    except Exception:
        logger.warning("background reading of the capabilities failed", exc_info=True)
        return previous


class SnapshotAdapter:
    """The adapter of the request path: answers reads from the snapshot, never from DMS.

    Operations the snapshot does not hold (queue, logs, spam statistics, operational actions) go to the real
    adapter, so only the pages that show them still depend on DMS.
    """

    def __init__(self, real: DmsAdapter, store: ActualSnapshotStore) -> None:
        self._real = real
        self._store = store
        self.simulated = bool(real.simulated)
        if hasattr(real, "read_live_counters"):
            self.read_live_counters = real.read_live_counters

    def detect_version(self) -> VersionResult:
        return self._real.detect_version()

    def detect_capabilities(self) -> list[CapabilityObservation]:
        snapshot = self._store.current()
        return [] if snapshot is None or snapshot.capabilities is None else list(snapshot.capabilities)

    def read_state(self, keys: list[str]) -> dict[str, SettingValue]:
        snapshot = self._store.current()
        answers: dict[str, SettingValue] = {}
        for key in keys:
            observed = None if snapshot is None else snapshot.state.values.get(key)
            if observed is not None and observed.known:
                answers[key] = SettingValue(key=key, value=observed.value)
            else:
                answers[key] = SettingValue(key=key, state=ObservationState.UNKNOWN)
        return answers

    def to_dms(self, key: str, value: object) -> DmsRepr:
        return self._real.to_dms(key, value)

    def wait_for_writers(self, timeout: float) -> bool:
        return self._real.wait_for_writers(timeout)

    def from_dms(self, key: str, representation: DmsRepr) -> SettingValue:
        return self._real.from_dms(key, representation)

    def run_operation(self, call: OperationCall) -> OperationResult:
        key = self._key(call)
        if key is None:
            return self._real.run_operation(call)
        snapshot = self._store.current()
        found = None if snapshot is None else snapshot.results.get(key)
        if found is not None:
            return found
        return OperationResult(
            operation=call.operation,
            status=OperationStatus.FAILED,
            duration_ms=0,
            message=LOADING_TEXT,
            technical_error="interface_unreachable",
            simulated=self.simulated,
        )

    @staticmethod
    def _key(call: OperationCall) -> ResultKey | None:
        if call.operation in _LISTS:
            return (call.operation, "")
        if call.operation == _DKIM:
            return (_DKIM, str(call.parameters.get("domain", "")))
        return None
