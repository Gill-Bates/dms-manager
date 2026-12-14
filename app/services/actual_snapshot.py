#!/usr/bin/env python3
#
# app/services/actual_snapshot.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The last background reading of the Actual_State, served to every request.

The listings and DKIM status of the GUI request path are read from this snapshot through
``SnapshotAdapter``; the background reading and an Apply use the real adapter. A failed reading keeps the last
good data but is reported as stale, never as a new success.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.adapters.base import (
    DETAIL_LOADING,
    Availability,
    CapabilityObservation,
    DmsAdapter,
    DmsRepr,
    OperationCall,
    OperationResult,
)
from app.adapters.contract import OperationStatus, Role, VersionResult
from app.db.sqlite.repositories import utc_now
from app.runtime.logging_throttle import EscalatingLog
from app.schemas.domain import ObservationState, SettingValue
from app.services.actual_state import ActualState

logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)

LOADING_TEXT = "Loading actual state…"
MAX_DKIM_DOMAINS = 100
# read-service-status is not held here: the snapshot ages up to a drift round, a probe result must stay current.
_LISTS = ("list-domains", "list-mailboxes", "list-aliases")
_DKIM = "read-dkim-status"
_CAPABILITIES = "detect-capabilities"
_CAPABILITIES_CALL = OperationCall(operation=_CAPABILITIES, parameters={}, role=Role.READ_ONLY)

type ResultKey = tuple[str, str]


@dataclass(frozen=True)
class ReadState:
    """The last successful reading of one result and whether the latest attempt succeeded."""

    last_success_at: datetime | None
    latest_ok: bool


@dataclass(frozen=True)
class Snapshot:
    """What one background reading observed; ``read_at`` is the time it was taken."""

    read_at: datetime
    state: ActualState
    results: Mapping[ResultKey, OperationResult]
    capabilities: tuple[CapabilityObservation, ...] | None
    reads: Mapping[ResultKey, ReadState] = field(default_factory=dict)


@dataclass
class ActualSnapshotStore:
    """Holds the newest snapshot; reading it never blocks on DMS."""

    _snapshot: Snapshot | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Refreshes run unlocked; a start ticket and a reset generation keep a slow, older one from overwriting newer data.
    _tickets: int = 0
    _published_ticket: int = 0
    _generation: int = 0

    def current(self) -> Snapshot | None:
        with self._lock:
            return self._snapshot

    def reset(self) -> None:
        """Forget the snapshot, as after a restart: lists show the loading state until the next reading."""
        with self._lock:
            self._snapshot = None
            self._generation += 1

    @property
    def ready(self) -> bool:
        return self.current() is not None

    @property
    def read_at(self) -> datetime | None:
        snapshot = self.current()
        return None if snapshot is None else snapshot.read_at

    def refresh(self, adapter: DmsAdapter, state: ActualState, clock: Callable[[], datetime] = utc_now) -> Snapshot:
        """Read the listings and capabilities from ``adapter`` and publish them together with ``state``."""
        started = time.monotonic()
        with self._lock:
            previous = self._snapshot
            self._tickets += 1
            ticket, generation = self._tickets, self._generation
        results = {} if previous is None else dict(previous.results)
        reads = {} if previous is None else dict(previous.reads)
        attempted_at = clock()
        for name in _LISTS:
            self._keep_good(results, reads, (name, ""), _call(adapter, name, {}), attempted_at)
        domains = results.get(("list-domains", ""))
        names = []
        if domains and domains.status is OperationStatus.SUCCEEDED:
            names = sorted(item.name for item in domains.data)[:MAX_DKIM_DOMAINS]
            relevant = set(names)
            for key in tuple(results):
                if key[0] == _DKIM and key[1] not in relevant:
                    results.pop(key)
                    reads.pop(key, None)
        for name in names:
            self._keep_good(results, reads, (_DKIM, name), _call(adapter, _DKIM, {"domain": name}), attempted_at)
        capabilities, capabilities_ok = _capabilities(adapter, None if previous is None else previous.capabilities)
        capability_key = (_CAPABILITIES, "")
        last_ok = reads[capability_key].last_success_at if capability_key in reads else None
        reads[capability_key] = ReadState(attempted_at if capabilities_ok else last_ok, capabilities_ok)
        snapshot = Snapshot(attempted_at, state, results, capabilities, reads)
        with self._lock:
            publish = generation == self._generation and ticket > self._published_ticket
            if publish:
                self._snapshot = snapshot
                self._published_ticket = ticket
        if not publish:
            logger.debug("snapshot refresh discarded: a newer refresh or a reset came first")
        if logger.isEnabledFor(logging.DEBUG):
            failed = sorted(
                f"{name}:{arg}" if arg else name for (name, arg), read in reads.items() if not read.latest_ok
            )
            logger.debug(
                "snapshot replaced results=%d failed_reads=%s complete=%s previous=%s duration_ms=%d",
                len(results),
                ",".join(failed) or "none",
                state.complete,
                "none" if previous is None else "kept",
                (time.monotonic() - started) * 1000,
            )
        return snapshot

    @staticmethod
    def _keep_good(
        results: dict[ResultKey, OperationResult],
        reads: dict[ResultKey, ReadState],
        key: ResultKey,
        new: OperationResult | None,
        attempted_at: datetime,
    ) -> None:
        old = results.get(key)
        succeeded = new is not None and new.status is OperationStatus.SUCCEEDED
        last_success = attempted_at if succeeded else (reads[key].last_success_at if key in reads else None)
        reads[key] = ReadState(last_success, succeeded)
        if new is None:
            return
        if succeeded or old is None or old.status is not OperationStatus.SUCCEEDED:
            results[key] = new
        else:
            logger.debug(
                "snapshot kept the previous reading operation=%s last_success_at=%s",
                key[0],
                reads[key].last_success_at,
            )


def _call(adapter: DmsAdapter, name: str, parameters: dict[str, Any]) -> OperationResult | None:
    try:
        result = adapter.run_operation(OperationCall(operation=name, parameters=parameters, role=Role.READ_ONLY))
    except Exception:
        verdict = flaky_log.verdict(f"snapshot-read:{name}")
        logger.log(verdict.level, "background reading of %s failed%s", name, verdict.suffix, exc_info=True)
        return None
    flaky_log.success(f"snapshot-read:{name}", "background reading of %s", name)
    return result


def _capabilities(
    adapter: DmsAdapter, previous: tuple[CapabilityObservation, ...] | None
) -> tuple[tuple[CapabilityObservation, ...] | None, bool]:
    """The observations and whether this reading succeeded; after a failure the previous ones are returned."""
    try:
        observed = tuple(adapter.detect_capabilities())
    except Exception:
        verdict = flaky_log.verdict("snapshot-read:capabilities")
        logger.log(verdict.level, "background reading of the capabilities failed%s", verdict.suffix, exc_info=True)
        return previous, False
    flaky_log.success("snapshot-read:capabilities", "background reading of the capabilities")
    return observed, True


class SnapshotAdapter:
    """The adapter of the request path: serves selected read operations from the background snapshot.

    Other operations (queue, logs, spam statistics, operational actions) and version detection are delegated to
    the real adapter. After a failed reading the capabilities are the last good ones; ``stale_since`` of the
    ``detect-capabilities`` operation tells when they were last read.
    """

    def __init__(self, real: DmsAdapter, store: ActualSnapshotStore) -> None:
        self._real = real
        self._store = store
        self._served_read_at: datetime | None = None
        self.simulated = bool(real.simulated)
        if hasattr(real, "read_live_counters"):
            self.read_live_counters = real.read_live_counters
        if hasattr(real, "unsupported_capabilities"):
            self.unsupported_capabilities = real.unsupported_capabilities
        if hasattr(real, "unsupported_reasons"):
            self.unsupported_reasons = real.unsupported_reasons
        if hasattr(real, "unreadable_reasons"):
            self.unreadable_reasons = real.unreadable_reasons
        if hasattr(real, "service_status_pending"):
            self.service_status_pending = real.service_status_pending

    def detect_version(self) -> VersionResult:
        return self._real.detect_version()

    def detect_capabilities(self) -> list[CapabilityObservation]:
        snapshot = self._store.current()
        if snapshot is None or snapshot.capabilities is None:
            return []
        if self.stale_since(_CAPABILITIES_CALL) is not None:
            # Old capability data is no evidence: every consumer sees the capabilities as unknown.
            return [item.model_copy(update={"state": Availability.UNKNOWN}) for item in snapshot.capabilities]
        return list(snapshot.capabilities)

    def read_state(self, keys: list[str]) -> dict[str, SettingValue]:
        snapshot = self._store.current()
        answers: dict[str, SettingValue] = {}
        for key in keys:
            observed = None if snapshot is None else snapshot.state.values.get(key)
            if observed is not None and observed.known and observed.present:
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

    def stale_since(self, call: OperationCall) -> datetime | None:
        """Time of the last good reading when the latest attempt failed and old data is served; else None."""
        key = (_CAPABILITIES, "") if call.operation == _CAPABILITIES else self._key(call)
        snapshot = self._store.current()
        state = None if key is None or snapshot is None else snapshot.reads.get(key)
        if state is None or state.latest_ok or state.last_success_at is None:
            return None
        return state.last_success_at

    def run_operation(self, call: OperationCall) -> OperationResult:
        key = self._key(call)
        if key is None:
            return self._real.run_operation(call)
        snapshot = self._store.current()
        found = None if snapshot is None else snapshot.results.get(key)
        if found is not None:
            # Once per snapshot: every page render would otherwise repeat the line.
            if snapshot.read_at != self._served_read_at and logger.isEnabledFor(logging.DEBUG):
                self._served_read_at = snapshot.read_at
                logger.debug(
                    "snapshot served operation=%s status=%s age_s=%.1f",
                    call.operation,
                    found.status.value,
                    (utc_now() - snapshot.read_at).total_seconds(),
                )
            return found
        return OperationResult(
            operation=call.operation,
            status=OperationStatus.FAILED,
            duration_ms=0,
            message=LOADING_TEXT,
            technical_error="interface_unreachable",
            technical_detail=DETAIL_LOADING,
            simulated=self.simulated,
        )

    @staticmethod
    def _key(call: OperationCall) -> ResultKey | None:
        if call.operation in _LISTS:
            return (call.operation, "")
        if call.operation == _DKIM:
            return (_DKIM, str(call.parameters.get("domain", "")))
        return None
