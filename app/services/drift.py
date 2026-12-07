#!/usr/bin/env python3
#
# app/services/drift.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Drift detection and manual reconciliation (Requirement 44, 41.6 to 41.14).

Configuration_Drift compares the latest Desired_State_Snapshot with the Actual_State; Operational_Drift
compares what the profile wants running with the observed service state. Detection only reports: nothing
in this module writes to DMS. Restore_Desired_State stages a Change_Set that the regular Apply executes,
Adopt_Actual_State and the initial takeover write a new snapshot after an explicit confirmation of the
state that was shown, and Keep_Drift records a reason and the actor. A value that cannot be observed
stays Unknown; no default is assumed (44.12).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import OperationStatus, Role
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    ApplyRunRepository,
    AuditEvent,
    ChangeSetRepository,
    DesiredStateRepository,
    DriftRepository,
    Record,
    utc_now,
)
from app.runtime.logging_throttle import EscalatingLog
from app.runtime.startup_phase import STARTUP
from app.services.actual_snapshot import ActualSnapshotStore
from app.services.actual_state import (
    SOURCE_INVENTORY,
    ActualState,
    ActualStateReader,
    payload_from_actual,
    snapshot_unknown,
    snapshot_values,
)
from app.services.ports import Actor, AuditSink, PermissionChecker, PermissionDeniedError
from app.services.staging import (
    EDITABLE_STATUSES,
    OPEN_STATUSES,
    PERMISSION_VIEW,
    STATUS_AWAITING_EXTERNAL,
    StagingError,
    StagingService,
)
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    MANAGER_INTERNAL_KEYS,
    SettingsRegistry,
    service_key,
    service_name,
)

logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)

PERMISSION_DECIDE = "reconciliation.decide"
TRIGGER_START = "start"
TRIGGER_INTERVAL = "interval"
TRIGGER_VIEW = "view"
TRIGGER_BEFORE_APPLY = "before_apply"
TRIGGER_AFTER_APPLY = "after_apply"
TRIGGER_RESTART = "restart_or_version_change"
TRIGGER_RECONCILIATION = "reconciliation"
TRIGGER_EXTERNAL = "external_change"
TRIGGERS = (
    TRIGGER_START,
    TRIGGER_INTERVAL,
    TRIGGER_VIEW,
    TRIGGER_BEFORE_APPLY,
    TRIGGER_AFTER_APPLY,
    TRIGGER_RESTART,
    TRIGGER_RECONCILIATION,
    TRIGGER_EXTERNAL,
)
ORIGIN_BOOTSTRAP = "bootstrap"
ORIGIN_ADOPT = "adopt"
KIND_CONFIGURATION = "configuration"
KIND_OPERATIONAL = "operational"
CAUSE_AWAITING_EXPORT = "Deployment export awaits external apply"
CAUSE_UNMANAGED = "Present in DMS but absent from desired state"
CAUSE_EXTERNAL_FILE = "File in the managed volume was changed outside the manager write path"
VOLUME_KEY_PREFIX = "managed-volume:"
# The gate found no signal that tells a recreated DMS container from a restarted one.
UNOBSERVABLE_RECREATION = "dms-container.recreation"
DEFAULT_INTERVAL = timedelta(minutes=15)
DEFAULT_MIN_VIEW_AGE = timedelta(minutes=1)
DEFAULT_POLL_EVERY = timedelta(minutes=1)
# Pause before the next attempt after an incomplete reading, in seconds; the last step repeats.
RETRY_DELAYS = (3.0, 5.0, 10.0, 30.0)
# Attempts while the version lock is clear; a locked mail server is retried until the lock clears.
MAX_UNLOCKED_RETRIES = 6


@runtime_checkable
class ExternalChangeSource(Protocol):
    """What an adapter on a managed volume offers: files changed outside the manager and their adoption."""

    def external_changes(self) -> list[Any]: ...

    def accept_external_changes(self, names: list[str]) -> list[str]: ...


@dataclass(frozen=True)
class _Observation:
    """A DMS reading taken before the write transaction, bound to the desired revision it was read for."""

    revision: int | None
    actual: ActualState
    applies: tuple[int, tuple[int, ...]]


class DriftError(Exception):
    """A reconciliation request is refused; ``code`` is stable."""

    audited = True

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ModelBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Deviation(ModelBase):
    """A Keep_Drift decision: the deviation stays visible with reason and actor (Requirement 44.9)."""

    reason: str
    actor: str
    decided_at: str


class DriftItem(ModelBase):
    key: str
    kind: str
    desired: Any = None
    actual: Any = None
    last_successful_check: str | None = None
    cause: str | None = None
    known_deviation: Deviation | None = None


class DriftReport(ModelBase):
    """The result of one check; configuration and operational drift stay apart (Requirement 44.1)."""

    checked_at: str
    trigger: str
    initialized: bool
    revision: int | None
    configuration_drift: list[DriftItem] = Field(default_factory=list)
    operational_drift: list[DriftItem] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)
    complete: bool = True
    simulated: bool = False

    @property
    def has_drift(self) -> bool:
        return bool(self.configuration_drift or self.operational_drift)


class DesiredView(ModelBase):
    revision: int | None
    origin: str | None
    values: dict[str, Any]
    unknown: list[str]


class ActualView(ModelBase):
    read_at: str
    values: dict[str, Any]
    unknown: list[str]
    complete: bool
    simulated: bool


class CandidateView(ModelBase):
    change_set_id: int
    status: str
    base_revision: int | None
    changes: dict[str, Any]


class StateView(ModelBase):
    """Desired_State, Actual_State and Candidate_State, output separately (Requirement 41.7)."""

    initialized: bool
    desired: DesiredView
    actual: ActualView
    candidates: list[CandidateView]


class BaselinePreview(ModelBase):
    """The validated Actual_State shown before a takeover; the digest binds the confirmation to it."""

    origin: str
    digest: str
    read_at: str
    values: dict[str, Any]
    unknown: list[str]
    complete: bool


class TakeoverResult(ModelBase):
    origin: str
    revision: int
    unknown: list[str]


class RestoreResult(ModelBase):
    change_set_id: int
    staged: list[str]
    skipped: dict[str, str]


@dataclass(frozen=True)
class DriftDependencies:
    database: Database
    registry: SettingsRegistry
    adapter: DmsAdapter
    staging: StagingService
    permissions: PermissionChecker
    audit: AuditSink


@dataclass(frozen=True)
class DriftOptions:
    clock: Callable[[], datetime] = utc_now
    interval: timedelta = DEFAULT_INTERVAL
    min_view_age: timedelta = DEFAULT_MIN_VIEW_AGE
    poll_every: timedelta = DEFAULT_POLL_EVERY
    changed: Callable[[], None] = lambda: None
    snapshot: ActualSnapshotStore | None = None


@dataclass(frozen=True)
class _ActContext:
    target: str | None = None
    after_commit: Callable[[], None] | None = None
    recorder: str | None = None


class DriftService:
    """Detects drift and carries out the three reconciliation decisions."""

    def __init__(self, dependencies: DriftDependencies, options: DriftOptions | None = None) -> None:
        self._options = options or DriftOptions()
        self._db = dependencies.database
        self._registry = dependencies.registry
        self._adapter = dependencies.adapter
        self._staging = dependencies.staging
        self._permissions = dependencies.permissions
        self._audit = dependencies.audit
        clock = self._options.clock
        self._clock = clock
        self._reader = ActualStateReader(dependencies.adapter, dependencies.registry, clock)
        self._desired = DesiredStateRepository(dependencies.database, clock)
        self._change_sets = ChangeSetRepository(dependencies.database, clock)
        self._drift = DriftRepository(dependencies.database, clock)
        self._runs = ApplyRunRepository(dependencies.database, clock)
        self._busy = threading.Lock()
        self._latest_report: DriftReport | None = None
        self._snapshot = self._options.snapshot
        self._seen_external: frozenset[str] | None = None
        self._incomplete_reads = 0
        self._first_round_done = False

    @property
    def first_round_pending(self) -> bool:
        """No background round has finished since the start, successful or not."""
        return not self._first_round_done

    def is_initialized(self) -> bool:
        """Without a Desired_State_Snapshot the state is "not initialized" and DMS writes stay locked (41.14)."""
        return self._desired.latest() is not None

    def check(self, trigger: str) -> DriftReport | None:
        """Compare Desired_State and Actual_State; None while a check already runs for this instance (44.11)."""
        if trigger not in TRIGGERS:
            message = f"unknown trigger {trigger}"
            raise DriftError("unknown_trigger", message)
        if not self._busy.acquire(blocking=False):
            return None
        try:
            report = self._check(trigger)
        finally:
            self._busy.release()
        self._options.changed()
        return report

    def run_trigger(self, trigger: str) -> None:
        """For hooks that need no result, for example the Apply_Engine (Requirement 44.10)."""
        self.check(trigger)

    def background_tick(self) -> DriftReport | None:
        """The periodic check: detects and reports only, never changes DMS (Requirement 44.4)."""
        if self._recent(self._drift.latest_check(), self._options.interval):
            return None
        return self.check(TRIGGER_INTERVAL)

    async def run(self, stop: asyncio.Event, restart_detected: Callable[[], bool]) -> None:
        """Check at start, then every ``poll_every`` until ``stop``: after a detected restart, else on the interval.

        ``restart_detected`` reports a restart or version change of the DMS_Container (Requirement 44.10).
        """
        trigger: str | None = TRIGGER_START
        while True:
            await asyncio.to_thread(self._round, trigger, restart_detected)
            wait = self.next_wait()
            logger.debug(
                "drift next round in_s=%.0f incomplete_reads=%d backoff=%s",
                wait,
                self._incomplete_reads,
                "yes" if self._incomplete_reads else "no",
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=wait)
            if stop.is_set():
                return
            trigger = None

    def _round(self, trigger: str | None, restart_detected: Callable[[], bool]) -> None:
        logger.debug("drift round start trigger=%s incomplete_reads=%d", trigger or "poll", self._incomplete_reads)
        try:
            if trigger is not None:
                self.run_trigger(trigger)
            elif self._retry_delay() is not None or restart_detected():
                self.run_trigger(TRIGGER_RESTART)
            elif self._external_changed():
                self.run_trigger(TRIGGER_EXTERNAL)
            else:
                self.background_tick()
        except Exception:
            logger.exception("drift check round failed")
        finally:
            self._first_round_done = True

    def next_wait(self) -> float:
        """Seconds until the next round: a short backoff while the last reading was incomplete, else ``poll_every``."""
        poll = self._options.poll_every.total_seconds()
        delay = self._retry_delay()
        return poll if delay is None else min(poll, delay)

    def _retry_delay(self) -> float | None:
        """The backoff step after an incomplete reading; None once it is complete or retrying would be futile.

        A reading made while the version lock is set fails at once and is retried until the lock clears, so
        recovery never waits for the 15 minute interval; with a clear lock the attempts are bounded.
        """
        attempts = self._incomplete_reads
        if attempts == 0:
            return None
        if attempts > MAX_UNLOCKED_RETRIES and not self._version_locked():
            return None
        return RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]

    def _version_locked(self) -> bool:
        try:
            return not self._adapter.detect_version().confirmed
        except Exception:
            logger.warning("reading the version lock failed", exc_info=True)
            return True

    def _external_changed(self) -> bool:
        """True when the managed files that differ from the last manager write changed since the last check."""
        source = self._volume_source()
        if source is None:
            return False
        try:
            found = frozenset(change.name for change in source.external_changes())
        except OSError:
            logger.warning("reading the managed volume failed", exc_info=True)
            return False
        return found != (self._seen_external or frozenset())

    def refresh_snapshot(self) -> None:
        """Read the Actual_State from DMS now and publish it to the request path (background or explicit use)."""
        self._remember(self._read(self._desired.latest()))

    def _recent(self, last: Record | None, age: timedelta) -> bool:
        return last is not None and self._clock() - datetime.fromisoformat(last["checked_at"]) < age

    def _read(self, latest: Record | None) -> ActualState:
        return self._reader.read_all(self._tracked(latest))

    def _remember(self, actual: ActualState) -> None:
        if self._snapshot is None:
            return
        self._snapshot.refresh(self._adapter, actual, self._clock)

    def check_for_view(self) -> DriftReport | None:
        """A view of an affected page triggers a check once the last result is older than the minimum age."""
        if self._recent(self._drift.latest_check(complete_only=True), self._options.min_view_age):
            return None
        return self.check(TRIGGER_VIEW)

    def latest_report(self, actor: Actor) -> DriftReport | None:
        """The result of the last check of this process; the stored check rows keep counts only."""
        self._permissions.require(actor, PERMISSION_VIEW)
        return self._latest_report

    def state_view(self, actor: Actor, *, cached: bool = False) -> StateView:
        """Desired_State, Actual_State (with the time it was read) and Candidate_States, kept apart.

        ``cached`` answers from the background snapshot and never asks DMS (the GUI request path).
        """
        self._permissions.require(actor, PERMISSION_VIEW)
        latest = self._desired.latest()
        actual = self._cached_actual() if cached else self._read(latest)
        candidates = [
            CandidateView(
                change_set_id=int(record["id"]),
                status=record["status"],
                base_revision=record["base_revision"],
                changes=self._candidate_changes(int(record["id"])),
            )
            for record in self._change_sets.list_all()
            if record["status"] in OPEN_STATUSES
        ]
        return StateView(
            initialized=latest is not None,
            desired=DesiredView(
                revision=_revision(latest),
                origin=None if latest is None else latest["origin"],
                values=snapshot_values(latest),
                unknown=sorted(snapshot_unknown(latest)),
            ),
            actual=ActualView(
                read_at=actual.read_at.isoformat(),
                values=actual.known(),
                unknown=actual.unknown_keys(),
                complete=actual.complete,
                simulated=actual.simulated,
            ),
            candidates=candidates,
        )

    def _cached_actual(self) -> ActualState:
        snapshot = None if self._snapshot is None else self._snapshot.current()
        if snapshot is not None:
            return snapshot.state
        return ActualState(self._clock(), {}, bool(self._adapter.simulated), complete=False)

    def preview_baseline(self, actor: Actor, *, cached: bool = False) -> BaselinePreview:
        """The validated Actual_State a takeover would adopt (Requirement 41.14, 44.8); ``cached`` never asks DMS."""
        self._permissions.require(actor, PERMISSION_DECIDE)
        latest = self._desired.latest()
        actual = self._cached_actual() if cached else self._read(latest)
        origin = ORIGIN_BOOTSTRAP if latest is None else ORIGIN_ADOPT
        return BaselinePreview(
            origin=origin,
            digest=self._confirmation_digest(actual, self._external_changes()),
            read_at=actual.read_at.isoformat(),
            values=actual.known(),
            unknown=actual.unknown_keys(),
            complete=actual.complete,
        )

    def confirm_initialization(self, actor: Actor, digest: str) -> TakeoverResult:
        """The initial takeover: a `bootstrap` snapshot without any DMS change (Requirement 41.14)."""
        return self._take_over(actor, ORIGIN_BOOTSTRAP, digest)

    def adopt_actual_state(self, actor: Actor, digest: str) -> TakeoverResult:
        """Adopt_Actual_State: an `adopt` snapshot after the confirmation of the shown state (Requirement 44.8)."""
        return self._take_over(actor, ORIGIN_ADOPT, digest)

    def keep_drift(self, actor: Actor, key: str, reason: str) -> Deviation:
        """Keep_Drift: the deviation stays visible as a known one with reason and actor (Requirement 44.9)."""
        text = reason.strip()
        accepted: list[str] = []

        def observe() -> _Observation:
            if not text:
                raise DriftError("reason_required", "Keep_Drift requires a reason")
            self._refuse_while_applying()
            return self._observe()

        def work(observed: _Observation) -> Deviation:
            self._refuse_while_applying()
            report = self._check(TRIGGER_RECONCILIATION, observed)
            item = next((i for i in report.configuration_drift + report.operational_drift if i.key == key), None)
            if item is None:
                raise DriftError("no_drift", f"there is no drift for {key}")
            self._drift.add_decision(key, item.desired, item.actual, text, actor.name)
            if key.startswith(VOLUME_KEY_PREFIX):
                accepted.extend(self._volume_change_names([key]))
            return Deviation(reason=text, actor=actor.name, decided_at=self._clock().isoformat())

        # The lock order is _busy, then the database lock, as in check(); the reverse deadlocks against a running check.
        with self._busy:
            return self._act(
                actor,
                "drift.keep",
                work,
                observe=observe,
                context=_ActContext(target=key, after_commit=lambda: self._accept_volume_changes(accepted)),
            )

    def restore_desired_state(
        self, actor: Actor, keys: list[str] | None = None, change_set_id: int | None = None
    ) -> RestoreResult:
        """Restore_Desired_State: stage a Change_Set that the regular Apply executes (Requirement 44.7).

        With ``change_set_id`` the values go into that editable change set of ``actor``; else a new one is opened.
        """

        def observe() -> _Observation:
            if not self.is_initialized():
                raise DriftError("not_initialized", "without a Desired_State_Snapshot there is nothing to restore")
            return self._observe()

        def work(observed: _Observation) -> RestoreResult:
            report = self._check(TRIGGER_RECONCILIATION, observed)
            wanted = None if keys is None else set(keys)
            candidates, skipped = self._restore_candidates(report, wanted)
            if not candidates:
                raise DriftError("nothing_to_restore", "no restorable drift")
            target = self._restore_target(actor, change_set_id)
            staged: list[str] = []
            for key, value in candidates:
                try:
                    self._staging.stage_change(actor, target, key, value)
                except StagingError as error:
                    skipped[key] = error.code
                else:
                    staged.append(key)
            if not staged:
                raise DriftError("nothing_staged", "no drift could be taken over into a change set")
            return RestoreResult(change_set_id=target, staged=staged, skipped=skipped)

        # Match check's lock order; the outer transaction makes staging and its audit atomic.
        with self._busy:
            return self._act(actor, "drift.restore", work, observe=observe)

    def _observe(self) -> _Observation:
        """Read DMS and refresh the snapshot; runs outside every write transaction."""
        latest = self._desired.latest()
        applies = self._apply_marker()
        actual = self._read(latest)
        self._remember(actual)
        return _Observation(_revision(latest), actual, applies)

    def _apply_marker(self) -> tuple[int, tuple[int, ...]]:
        """Newest apply run id and the running ones: a failed apply changes DMS without a new revision."""
        row = self._db.query_one("SELECT COALESCE(MAX(id), 0) AS newest FROM apply_runs")
        return int(row["newest"]) if row else 0, tuple(int(run["id"]) for run in self._runs.running())

    def _require_current(self, observed: _Observation, latest: Record | None) -> None:
        if observed.revision != _revision(latest) or observed.applies != self._apply_marker():
            raise DriftError("state_changed", "the desired state changed while DMS was read; check again")

    def _check(self, trigger: str, observed: _Observation | None = None) -> DriftReport:
        latest = self._desired.latest()
        previous = self._drift.latest_check(complete_only=True)
        logger.debug("drift check start trigger=%s initialized=%s", trigger, latest is not None)
        if observed is None:
            observed = self._observe()
        else:
            self._require_current(observed, latest)
        actual = observed.actual
        self._incomplete_reads = 0 if actual.complete else self._incomplete_reads + 1
        self._log_read(trigger, actual)
        checked_at = actual.read_at.isoformat()
        report = DriftReport(
            checked_at=checked_at,
            trigger=trigger,
            initialized=latest is not None,
            revision=_revision(latest),
            simulated=actual.simulated,
            complete=actual.complete,
        )
        if latest is None:
            self._publish(report, 0)
            return report
        last_ok = checked_at if actual.complete else (None if previous is None else previous["checked_at"])
        check = _Check(self._drift.latest_decisions(), self._awaiting_keys(), last_ok)
        desired = snapshot_values(latest)
        configuration = self._configuration_drift(desired, actual, check)
        operational = self._operational_drift(desired, check)
        configuration = [*configuration, *self._volume_drift(check)]
        if not self._adapter.simulated:
            check.unknown.append(UNOBSERVABLE_RECREATION)
        report = report.model_copy(
            update={
                "configuration_drift": configuration,
                "operational_drift": operational,
                "unknown": sorted(set(check.unknown)),
            }
        )
        self._publish(report, len(configuration) + len(operational))
        return report

    def _log_read(self, trigger: str, actual: ActualState) -> None:
        """Log what one reading found; an incomplete reading is flaky and escalates only on repetition."""
        if actual.complete:
            logger.debug("drift read complete trigger=%s values=%d", trigger, len(actual.values))
            flaky_log.success("drift-read", "drift read trigger=%s", trigger)
            return
        verdict = flaky_log.verdict("drift-read")
        if not logger.isEnabledFor(verdict.level):
            return
        unknown = actual.unknown_keys()
        logger.log(
            verdict.level,
            "drift read incomplete trigger=%s unknown=%d keys=%s attempt=%d%s",
            trigger,
            len(unknown),
            ",".join(sorted({key.split("[", 1)[0] for key in unknown})[:5]),
            self._incomplete_reads,
            verdict.suffix,
        )

    def _publish(self, report: DriftReport, count: int) -> None:
        self._drift.record_check(report.trigger, report.revision, complete=report.complete, drift_count=count)
        self._latest_report = report

    def _configuration_drift(self, desired: dict[str, Any], actual: ActualState, check: _Check) -> list[DriftItem]:
        items = []
        for key in sorted((set(desired) | set(actual.values)) - MANAGER_INTERNAL_KEYS):
            observed = actual.values.get(key)
            if observed is None or not observed.known:
                check.unknown.append(key)
                continue
            if key in desired and _same(desired[key], observed.value):
                continue
            if key not in desired and not self._is_addition(key, observed.source):
                continue
            cause = None if key in desired else CAUSE_UNMANAGED
            if key in check.awaiting:
                cause = CAUSE_AWAITING_EXPORT
            items.append(check.item(key, KIND_CONFIGURATION, desired.get(key), observed.value, cause))
        return items

    def _volume_source(self) -> ExternalChangeSource | None:
        return self._adapter if isinstance(self._adapter, ExternalChangeSource) else None

    def _volume_drift(self, check: _Check) -> list[DriftItem]:
        """Managed files that differ from the last manager write, found by the volume fingerprint (Requirement 44.2)."""
        source = self._volume_source()
        if source is None:
            return []
        try:
            changes = source.external_changes()
        except OSError:
            logger.warning("reading the managed volume failed", exc_info=True)
            check.unknown.append(VOLUME_KEY_PREFIX + "*")
            return []
        self._seen_external = frozenset(change.name for change in changes)
        return [
            check.item(
                VOLUME_KEY_PREFIX + change.name, KIND_CONFIGURATION, change.recorded, change.found, CAUSE_EXTERNAL_FILE
            )
            for change in changes
        ]

    def _external_changes(self) -> list[Any]:
        source = self._volume_source()
        if source is None:
            return []
        try:
            return source.external_changes()
        except OSError as error:
            logger.warning("reading the managed volume failed", exc_info=True)
            raise DriftError("volume_unreadable", "the managed volume cannot be read; nothing is taken over") from error

    @staticmethod
    def _confirmation_digest(actual: ActualState, changes: list[Any]) -> str:
        """Binds a takeover confirmation to the shown Actual_State and the volume files it would adopt."""
        files = sorted([change.name, change.recorded, change.found] for change in changes)
        material = json.dumps({"actual": actual.digest(), "files": files}, separators=(",", ":"))
        return hashlib.sha256(material.encode()).hexdigest()

    def _volume_change_names(self, keys: Collection[str]) -> list[str]:
        """The externally changed volume files of exactly ``keys``."""
        wanted = set(keys)
        return [change.name for change in self._external_changes() if VOLUME_KEY_PREFIX + change.name in wanted]

    def _accept_volume_changes(self, names: list[str]) -> None:
        """Make the content found the baseline of the volume once the decision is committed; Apply then writes again."""
        source = self._volume_source()
        if source is not None and names:
            source.accept_external_changes(names)

    def _is_addition(self, key: str, source: str) -> bool:
        """A mailbox or alias found in DMS that the Desired_State does not carry (Requirement 44.5)."""
        if source != SOURCE_INVENTORY:
            return False
        definition, _ = self._registry.lookup(key)
        return definition.key in {KEY_MAILBOX_EXISTS, KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}

    def _operational_drift(self, desired: dict[str, Any], check: _Check) -> list[DriftItem]:
        """A service wanted active but reported not operational, whatever its variable says (Requirement 44.2)."""
        wanted = {name for key, value in desired.items() if (name := service_name(key)) and value is True}
        if not wanted:
            return []
        result = self._adapter.run_operation(OperationCall(operation="read-service-status", role=Role.READ_ONLY))
        if result.status is not OperationStatus.SUCCEEDED:
            check.unknown.extend(service_key(name) for name in sorted(wanted))
            return []
        states = {entry.service: entry.state for entry in result.data}
        items = []
        for name in sorted(wanted):
            key = service_key(name)
            state = states.get(name, "unknown")
            if state == "unknown":
                check.unknown.append(key)
            elif state == "inactive" and STARTUP.active():
                # A service still coming up right after the DMS start is not yet a finding (Requirement 56.14).
                check.unknown.append(key)
            elif state == "inactive":
                items.append(check.item(key, KIND_OPERATIONAL, "active", state, None))
        return items

    def _awaiting_keys(self) -> set[str]:
        keys: set[str] = set()
        for record in self._change_sets.list_all(STATUS_AWAITING_EXTERNAL):
            keys.update(item["logical_key"] for item in self._change_sets.items(int(record["id"])))
        return keys

    def _tracked(self, latest: Record | None) -> list[str]:
        """The keys the Actual_State is read for: the approved ones, plus the service profile for a baseline."""
        keys = set(snapshot_values(latest))
        keys |= {
            definition.key
            for definition in self._registry.definitions
            if "<" not in definition.key and not definition.sensitive
        }
        return sorted(keys - MANAGER_INTERNAL_KEYS)

    def _candidate_changes(self, change_set_id: int) -> dict[str, Any]:
        changes = {}
        for item in self._change_sets.items(change_set_id):
            definition, _ = self._registry.lookup(item["logical_key"])
            changes[item["logical_key"]] = None if definition.sensitive else item["new_value"]
        return changes

    def _restore_candidates(
        self, report: DriftReport, wanted: set[str] | None
    ) -> tuple[list[tuple[str, Any]], dict[str, str]]:
        candidates: list[tuple[str, Any]] = []
        skipped: dict[str, str] = {}
        for item in report.configuration_drift:
            if wanted is not None and item.key not in wanted:
                continue
            if item.key.startswith(VOLUME_KEY_PREFIX):
                skipped[item.key] = (
                    "externally changed file; restore does not recreate it, only Adopt or Keep_Drift decides it"
                )
                continue
            definition, _ = self._registry.lookup(item.key)
            if item.desired is not None:
                candidates.append((item.key, item.desired))
            elif definition.key == KEY_MAILBOX_EXISTS:
                candidates.append((item.key, False))
            elif definition.key in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
                candidates.append((item.key, []))
            else:
                skipped[item.key] = "no target value that could be restored"
        for item in report.operational_drift:
            if wanted is None or item.key in wanted:
                skipped[item.key] = "Operational_Drift is not configuration; the service needs to be checked"
        return candidates, skipped

    def _restore_target(self, actor: Actor, change_set_id: int | None) -> int:
        """The change set a restore stages into: the given editable one of ``actor``, else a new one."""
        if change_set_id is None:
            return self._staging.create_change_set(actor).id
        record = self._change_sets.get(change_set_id)
        if record is None:
            raise StagingError("change_set_not_found", f"change set {change_set_id} does not exist")
        if record["creator"] != actor.name:
            raise StagingError("not_owner", "the restore stages only into a change set of the same administrator")
        if record["status"] not in EDITABLE_STATUSES:
            raise StagingError("status_conflict", "a change set in this status cannot be edited")
        return change_set_id

    def _take_over(self, actor: Actor, origin: str, digest: str) -> TakeoverResult:
        accepted: list[str] = []

        def confirmed(actual: ActualState, changes: list[Any]) -> None:
            if self._confirmation_digest(actual, changes) != digest:
                raise DriftError("state_changed", "the actual state has changed since it was displayed; check again")

        def work(observed: _Observation) -> TakeoverResult:
            return self._write_snapshot(actor, origin, accepted, confirmed, observed)

        return self._act(
            actor,
            f"drift.{origin}",
            work,
            observe=lambda: self._observe_takeover(origin),
            context=_ActContext(after_commit=lambda: self._accept_volume_changes(accepted)),
        )

    def initialize_after_onboarding(
        self, actor: Actor, mailboxes: Collection[str], *, recorder: str | None = None
    ) -> TakeoverResult | None:
        """The starting point of a verified onboarding: a `bootstrap` snapshot of what the setup itself created.

        None without any read when a snapshot exists. Nothing is adopted unless a fresh, complete reading
        holds no mailbox or alias beyond ``mailboxes`` and no externally changed managed file; a refusal
        writes nothing and leaves no audit entry. Unobservable values stay Unknown in the snapshot.
        """
        if self.is_initialized():
            return None
        accepted: list[str] = []
        allowed = frozenset(mailboxes)

        def eligible(actual: ActualState, changes: list[Any]) -> None:
            if changes:
                raise DriftError("volume_changed", "a managed file was changed outside the manager write path")
            if any(not self._created_by_setup(key, allowed) for key in _inventory_keys(actual)):
                raise DriftError("foreign_configuration", "the mail server holds objects the setup did not create")

        def observe() -> _Observation:
            try:
                return self._observe_takeover(ORIGIN_BOOTSTRAP)
            except DriftError as error:
                error.audited = False  # a refusal that adopted nothing leaves no audit entry
                raise

        def work(observed: _Observation) -> TakeoverResult:
            try:
                return self._write_snapshot(actor, ORIGIN_BOOTSTRAP, accepted, eligible, observed)
            except DriftError as error:
                error.audited = False  # a refusal that adopted nothing leaves no audit entry
                raise

        try:
            return self._act(
                actor,
                f"drift.{ORIGIN_BOOTSTRAP}",
                work,
                observe=observe,
                context=_ActContext(
                    target="onboarding",
                    after_commit=lambda: self._accept_volume_changes(accepted),
                    recorder=recorder,
                ),
            )
        except DriftError as error:
            logger.info("no starting point was created after the onboarding: %s", error.code)
            raise

    def _created_by_setup(self, key: str, mailboxes: frozenset[str]) -> bool:
        definition, placeholders = self._registry.lookup(key)
        return definition.key in {KEY_MAILBOX_EXISTS, KEY_MAILBOX_QUOTA} and placeholders["address"] in mailboxes

    def _refuse_while_applying(self) -> None:
        if self._runs.running():
            raise DriftError("apply_running", "no drift is kept while an apply is running")

    def _takeover_guard(self, origin: str) -> Record | None:
        latest = self._desired.latest()
        if origin == ORIGIN_BOOTSTRAP and latest is not None:
            raise DriftError("already_initialized", "a Desired_State_Snapshot already exists")
        if origin == ORIGIN_ADOPT and latest is None:
            raise DriftError("not_initialized", "Adopt requires an existing Desired_State_Snapshot")
        if self._runs.running():
            raise DriftError("apply_running", "no state is taken over while an apply is running")
        return latest

    def _observe_takeover(self, origin: str) -> _Observation:
        self._takeover_guard(origin)
        return self._observe()

    def _write_snapshot(
        self,
        actor: Actor,
        origin: str,
        accepted: list[str],
        admit: Callable[[ActualState, list[Any]], None],
        observed: _Observation,
    ) -> TakeoverResult:
        """The body both takeovers share; ``admit`` refuses the state read before the transaction."""
        latest = self._takeover_guard(origin)
        self._require_current(observed, latest)
        actual = observed.actual
        if not actual.complete:
            raise DriftError("actual_incomplete", "the actual state is not fully readable")
        changes = self._external_changes()
        admit(actual, changes)
        payload = payload_from_actual(actual, self._registry)
        accepted.extend(change.name for change in changes)
        revision = self._desired.append(origin, actor.name, payload, base_revision=_revision(latest))
        return TakeoverResult(origin=origin, revision=revision, unknown=payload["unknown"])

    def _act(
        self,
        actor: Actor,
        action: str,
        work: Callable[..., Any],
        *,
        observe: Callable[[], _Observation] | None = None,
        context: _ActContext = _ActContext(),
    ) -> Any:
        """Permission, one transaction and the audit entry of the same transaction (Requirement 26.6).

        ``observe`` reads DMS before the transaction opens and hands its result to ``work``.
        """
        try:
            observed = None
            if observe is not None:
                self._permissions.require(actor, PERMISSION_DECIDE)
                observed = observe()
            with self._db.transaction():
                # Checked under the write lock, so a revocation committed meanwhile is honoured.
                self._permissions.require(actor, PERMISSION_DECIDE)
                outcome = work() if observed is None else work(observed)
                audit_actor = context.recorder or actor.name
                result = "success" if context.recorder is None else f"success; authorized by {actor.name}"
                self._audit.record(
                    AuditEvent(
                        audit_actor,
                        action,
                        result,
                        context.target,
                        actor.source_ip if context.recorder is None else None,
                    )
                )
        except PermissionDeniedError:
            audit_actor = context.recorder or actor.name
            result = "denied" if context.recorder is None else f"denied; authorized by {actor.name}"
            self._audit.record(
                AuditEvent(
                    audit_actor,
                    action,
                    result,
                    context.target,
                    actor.source_ip if context.recorder is None else None,
                )
            )
            raise
        except DriftError as error:
            if error.audited:
                self._audit.record(
                    AuditEvent(actor.name, action, f"rejected: {error.code}", context.target, actor.source_ip)
                )
            raise
        # External side effects run only once the decision and its audit entry are durable.
        if context.after_commit is not None:
            context.after_commit()
        self._options.changed()
        return outcome


@dataclass
class _Check:
    """What one comparison needs besides the two states."""

    decisions: dict[str, Record]
    awaiting: set[str]
    last_ok: str | None
    unknown: list[str] = field(default_factory=list)

    def item(self, key: str, kind: str, desired: Any, actual: Any, cause: str | None) -> DriftItem:
        decision = self.decisions.get(key)
        known = None
        if decision is not None and _same(decision["actual"], actual):
            known = Deviation(reason=decision["reason"], actor=decision["actor"], decided_at=decision["created_at"])
        return DriftItem(
            key=key,
            kind=kind,
            desired=desired,
            actual=actual,
            last_successful_check=self.last_ok,
            cause=cause,
            known_deviation=known,
        )


def _inventory_keys(actual: ActualState) -> list[str]:
    """The known keys that exist only because DMS lists them (mailboxes and aliases)."""
    return [key for key, observed in actual.values.items() if observed.known and observed.source == SOURCE_INVENTORY]


def _revision(latest: Record | None) -> int | None:
    return None if latest is None else int(latest["revision"])


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, list) and isinstance(right, list):
        return sorted(left) == sorted(right)
    return bool(left == right)


__all__ = ["PERMISSION_DECIDE", "DriftError", "DriftService"]
