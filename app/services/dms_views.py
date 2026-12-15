#!/usr/bin/env python3
#
# app/services/dms_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read views of the DMS-backed API areas (Requirements 15.5, 16 to 22, 47.7, 47.8).

Every read goes through the DMS_Adapter. The answer carries the capability status with its reason: the
evidence of the Capability_Matrix, the availability the adapter observes and whether the adapter is
simulated. A function without a proven integration path is answered as "unsupported" with the
reason and is never replaced by invented values.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import (
    DETAIL_LOADING,
    Availability,
    DmsAdapter,
    ExecutionNotPermittedError,
    OperationCall,
    role_permits,
)
from app.adapters.capability_matrix import CapabilityMatrix, Evidence
from app.adapters.contract import (
    OperationStatus,
    QueueReading,
    QueueReadingState,
    QueueUnknownReason,
    Role,
    ServiceObservation,
    ServiceState,
    operation,
)
from app.adapters.version_declaration import LockState
from app.auth.roles import PERMISSION_OPERATIONAL_ACTION, PERMISSION_SETTINGS
from app.schemas.capabilities import Capability
from app.services.ports import Actor, PermissionChecker
from app.services.read_state import BADGE_KEY_PENDING
from app.services.service_condition import SERVICE_STATUS_MAX_AGE, ServiceCondition, service_condition
from app.services.staging import PERMISSION_VIEW

LOG_CATEGORIES = ("smtp", "imap", "spam", "security")
MAX_LOG_PAGE = 500
MAX_LOG_LINES = 2000
_MASK = "[masked]"
# A key counts as secret when a secret word sits anywhere in its name (access_token, db_password, client_secret).
_SENSITIVE_KEY = (
    r"[\w.-]{0,40}(?:password|passwd|passphrase|secret|token|api[_-]?key|private[_-]?key|credential|session[_-]?id)"
    r"[\w.-]{0,40}"
    r"|pass|pwd"
)
_SECRET_PAIR = re.compile(
    rf"""(?i)\b({_SENSITIVE_KEY})(["'`]?\s*[=:]\s*)"""
    r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`|["'`].*|\S+)"""
)
_URL_CREDENTIALS = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{0,20}://[^\s/:@]{1,64}:)[^/@\r\n]{1,256}@")
_CRYPT_HASH = re.compile(r"\$[0-9A-Za-z_-]+\$[^\s]+")
_AUTH_PAYLOAD = re.compile(
    r"(?i)\b(AUTH\s+(?:PLAIN|LOGIN)\s+|Authorization:\s*(?:Bearer|Basic|Token|Digest|Negotiate|NTLM)\s+)\S+"
)
_REASON_NO_PATH = "no integration path has been verified"
_REASON_NO_SERVICE_ANSWER = "The service check gave no answer for this service."
_REASON_NO_SERVICE_SOURCE = "Not observable. The service check reports no state for this service."
_REASON_FIRST_CHECK = "The first check is running."
QUEUE_REFRESH_SECONDS = 30
QUEUE_STALE_AFTER_SECONDS = 90
_QUEUE_CACHE_SECONDS = 10


class CapabilityStatus(BaseModel):
    """Why a function is available, simulated or not supported (Requirement 15.5)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    capability: str
    evidence: str
    availability: str
    simulated: bool


class NotSupportedError(Exception):
    """The function has no proven integration path; nothing was executed (Requirement 47.8)."""

    def __init__(self, status: CapabilityStatus | None, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


VERSION_UNCONFIRMED_CODE = "version_unconfirmed"


class DmsUnavailableError(Exception):
    """The adapter failed technically or in time; ``code`` is the contract's error code, ``detail`` its sub-state."""

    def __init__(self, code: str, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    @property
    def pending(self) -> bool:
        """True while the first read or the first version check has not finished; any other failure is final."""
        return self.detail == DETAIL_LOADING or (
            self.code == VERSION_UNCONFIRMED_CODE and self.detail == LockState.CHECKING.value
        )


class ResourceUnreadableError(DmsUnavailableError):
    """The DMS is connected but a resource the adapter was configured to read is unreadable now."""

    CODE = "resource_unreadable"

    def __init__(self, status: CapabilityStatus, reason: str) -> None:
        super().__init__(self.CODE, reason)
        self.status = status


@dataclass(frozen=True)
class View:
    status: CapabilityStatus
    data: Any
    stale_since: datetime | None = None


@dataclass(frozen=True)
class ServiceRuntimeRow:
    """What the Services page shows for one service: a badge key, the observation and the cause as text.
    ``badge`` is a status key of the shared vocabulary (active, inactive, unknown, analyzing); not-observable,
    unavailable and outdated are causes in ``cause``, never badges.
    """

    service: str
    badge: str
    observation: ServiceObservation | None
    checked_at: datetime | None
    age_seconds: int | None
    cause: str | None


@dataclass(frozen=True)
class ServiceRuntime:
    """The runtime state of every service the probe reports; a failed read leaves ``rows`` empty with its reason."""

    rows: dict[str, ServiceRuntimeRow]
    reason: str | None = None
    pending: bool = False

    def row(self, service: str) -> ServiceRuntimeRow:
        found = self.rows.get(service)
        if found is not None:
            return found
        if self.rows:
            # The read worked and names no state for this service, so there is no runtime source for it.
            return ServiceRuntimeRow(
                service, "unknown", ServiceObservation.NOT_OBSERVABLE, None, None, _REASON_NO_SERVICE_SOURCE
            )
        badge = BADGE_KEY_PENDING if self.pending else "unknown"
        return ServiceRuntimeRow(service, badge, None, None, None, self.reason or _REASON_NO_SERVICE_ANSWER)


@dataclass(frozen=True)
class QueueStatus:
    """The mail queue as shown to a reader: counts of the combined queue, never entry data.

    ``known`` and ``zero`` carry integer counts; ``unknown`` (reason set) and ``unsupported`` carry none,
    so an unreadable source is never 0. ``measured_at`` is the end of the last complete read, also kept
    while the state is unknown. ``stale`` marks counts older than ``stale_after_seconds``.
    """

    state: QueueReadingState
    reason: QueueUnknownReason | None
    stale: bool
    measured_at: datetime | None
    age_seconds: int | None
    refresh_interval_seconds: int
    stale_after_seconds: int
    total: int | None
    deferred: int | None
    active: int | None
    hold: int | None
    capability: CapabilityStatus
    simulated: bool
    scope: str = "combined"


@dataclass(frozen=True)
class LogPage:
    category: str
    page: int
    page_size: int
    total: int
    lines: list[str]
    truncated: bool = False


def mask_secrets(line: str) -> str:
    """Remove passwords, hashes and authentication payloads from a log line (Requirement 21.5)."""
    masked = _SECRET_PAIR.sub(lambda match: f"{match.group(1)}{match.group(2)}{_masked_value(match.group(3))}", line)
    masked = _URL_CREDENTIALS.sub(lambda match: f"{match.group(1)}{_MASK}@", masked)
    masked = _AUTH_PAYLOAD.sub(lambda match: f"{match.group(1)}{_MASK}", masked)
    return _CRYPT_HASH.sub(_MASK, masked)


def _masked_value(value: str) -> str:
    # A closed quote keeps its quotes; an unterminated one hides everything to the end of the line.
    quote = value[0] if len(value) > 1 and value[0] in "\"'`" and value[-1] == value[0] else ""
    return f"{quote}{_MASK}{quote}"


def _queue_reading(state: QueueReadingState, reason: QueueUnknownReason | None = None) -> QueueReading:
    return QueueReading(state=state, reason=reason, measured_at=None, total=None, deferred=None, active=None, hold=None)


def _queue_counts_consistent(reading: QueueReading) -> bool:
    """A counted reading needs a time and every mandatory count; a zero reading only zeros; others no counts."""
    if reading.state is QueueReadingState.ZERO:
        return (
            reading.measured_at is not None
            and (reading.total, reading.deferred, reading.active) == (0, 0, 0)
            and reading.hold in (0, None)
        )
    if reading.state is QueueReadingState.KNOWN:
        return (
            reading.measured_at is not None
            and reading.total is not None
            and reading.total > 0
            and reading.deferred is not None
            and reading.active is not None
        )
    return reading.total is None


def _queue_fingerprint(status: QueueStatus) -> tuple[Any, ...]:
    return (status.state, status.reason, status.stale, status.total, status.deferred, status.active, status.hold)


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _cause(item: ServiceState, condition: ServiceCondition, stale: bool) -> str | None:
    detail = item.detail or ""
    if stale:
        minutes = int(SERVICE_STATUS_MAX_AGE.total_seconds() // 60)
        return f"The last check is older than {minutes} minutes and no longer counts."
    if condition is ServiceCondition.NOT_OBSERVABLE:
        return _sentence(f"Not observable. {detail}") if detail else "Not observable."
    if item.observation is ServiceObservation.UNAVAILABLE:
        return _sentence(f"Unavailable. {detail}") if detail else "Unavailable."
    return _sentence(detail) if detail else None


def _runtime_row(item: ServiceState, now: datetime, pending: bool) -> ServiceRuntimeRow:
    """One row; an outdated or failed check is Unknown, never the last green value (``service_condition``)."""
    condition, stale = service_condition(item, now)
    if pending and item.observation is ServiceObservation.UNAVAILABLE:
        badge, cause = BADGE_KEY_PENDING, _REASON_FIRST_CHECK
    else:
        badge = {ServiceCondition.ACTIVE: "active", ServiceCondition.FAILED: "inactive"}.get(condition, "unknown")
        cause = _cause(item, condition, stale)
    checked_at = item.checked_at
    age = None if checked_at is None else max(0, int((now - checked_at).total_seconds()))
    return ServiceRuntimeRow(item.service, badge, item.observation, checked_at, age, cause)


class DmsViewService:
    """Reads of the Actual_State and of the capability status; the one place the API areas read DMS."""

    def __init__(
        self,
        adapter: DmsAdapter,
        matrix: CapabilityMatrix,
        permissions: PermissionChecker,
        adapter_role: Callable[[Actor], Role],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._adapter = adapter
        self._matrix = matrix
        self._permissions = permissions
        self._adapter_role = adapter_role
        self._evidence = {entry.id: entry.evidence for entry in matrix.functions}
        self._clock = clock
        self._queue_lock = threading.Lock()
        self._queue_refresh_lock = threading.Lock()
        self._queue_read_at: datetime | None = None
        self._queue_reading: QueueReading | None = None
        self._queue_last_good: datetime | None = None
        self._queue_seen: tuple[Any, ...] | None = None
        self._services_seen: tuple[tuple[str, ...], ...] | bool | None = False
        self._services_measured: tuple[tuple[str, ...], ...] | bool | None = False

    @property
    def simulated(self) -> bool:
        return bool(self._adapter.simulated)

    def capability_status(self, capability: Capability) -> CapabilityStatus:
        observed = {item.capability: item.state for item in self._adapter.detect_capabilities()}
        return CapabilityStatus(
            capability=capability.value,
            evidence=self._evidence.get(capability, Evidence.UNVERIFIED).value,
            availability=observed.get(capability, Availability.UNKNOWN).value,
            simulated=self.simulated,
        )

    def capability_statuses(self, actor: Actor) -> list[CapabilityStatus]:
        self._permissions.require(actor, PERMISSION_VIEW)
        return [self.capability_status(capability) for capability in Capability]

    def domains(self, actor: Actor) -> View:
        return self._read(actor, "list-domains", Capability.DOMAIN_LISTING)

    def mailboxes(self, actor: Actor) -> View:
        return self._read(actor, "list-mailboxes", Capability.MAILBOX_MANAGEMENT)

    def aliases(self, actor: Actor) -> View:
        return self._read(actor, "list-aliases", Capability.ALIAS_MANAGEMENT)

    def service_status(self, actor: Actor) -> View:
        return self._read(actor, "read-service-status", Capability.SERVICE_STATUS)

    def dkim_status(self, actor: Actor, domain: str) -> View:
        return self._read(actor, "read-dkim-status", Capability.DKIM_STATUS, {"domain": domain})

    def spam_statistics(self, actor: Actor) -> View:
        return self._read(actor, "read-spam-statistics", Capability.SPAM_STATISTICS)

    def quota_usage(self, actor: Actor, address: str) -> View:
        return self._read(actor, "read-quota-usage", Capability.QUOTA_USAGE, {"address": address})

    def queue(self, actor: Actor) -> View:
        return self._read(actor, "list-queue", Capability.MAIL_QUEUE_READ)

    def queue_status(self, actor: Actor) -> QueueStatus:
        """Counts, measurement time and an explicit state; a failing read is unknown, never 0.

        The adapter is asked at most every few seconds. An unsupported capability is a state of its own.
        """
        self._permissions.require(actor, PERMISSION_VIEW)
        now = self._clock()
        with self._queue_lock:
            known = self._queue_reading is not None
            fresh = known and self._queue_is_fresh(now)
        if not fresh:
            # Without any stored reading the caller has to wait; otherwise it serves the stored one.
            self._refresh_queue(self._adapter_role(actor), wait=not known)
        with self._queue_lock:
            reading, last_good = self._queue_reading, self._queue_last_good
        return self._queue_status(reading or _queue_reading(QueueReadingState.UNKNOWN), last_good, now)

    def _queue_is_fresh(self, now: datetime) -> bool:
        return self._queue_read_at is not None and (now - self._queue_read_at).total_seconds() < _QUEUE_CACHE_SECONDS

    def _refresh_queue(self, role: Role, *, wait: bool, force: bool = False) -> tuple[Any, ...] | None:
        """Read the adapter outside the cache lock; refreshes are serialized so an older read cannot win.

        Returns the fingerprint served before this refresh.
        """
        if not self._queue_refresh_lock.acquire(blocking=wait):
            return None
        try:
            now = self._clock()
            if not force:
                with self._queue_lock:
                    if self._queue_reading is not None and self._queue_is_fresh(now):
                        return None
            reading = self._read_queue(role)
            with self._queue_lock:
                previous = self._queue_seen
                self._queue_reading = reading
                self._queue_read_at = now
                if reading.measured_at is not None:
                    self._queue_last_good = reading.measured_at
                # The watcher compares against what requests served, so a change back to an older value counts.
                self._queue_seen = _queue_fingerprint(self._queue_status(reading, self._queue_last_good, now))
            return previous
        finally:
            self._queue_refresh_lock.release()

    def forget_queue_reading(self) -> None:
        """Drops the cached queue reading so the next call asks the adapter again (simulated test server)."""
        with self._queue_lock:
            self._queue_read_at = None

    def reset_queue_reading(self) -> None:
        """Forgets the whole queue reading, the last good measurement time included (test server baseline)."""
        with self._queue_lock:
            self._queue_reading = None
            self._queue_read_at = None
            self._queue_last_good = None

    def observe_live(self) -> tuple[str, ...]:
        """Read the live sources (queue, services) and name the events for what differs from the last call.
        The first call only takes the baseline. It refreshes the cached queue reading, so the request path
        reuses it instead of asking DMS again. ``services.updated`` follows what the Services page shows: a
        changed state, observation, reason, first-check phase, outdated flag or a new real measurement time.
        """
        previous_queue = self._refresh_queue(Role.READ_ONLY, wait=True, force=True)
        with self._queue_lock:
            queue = self._queue_seen
        services, measured = self._service_fingerprints()
        previous_services, self._services_seen = self._services_seen, services
        previous_measured, self._services_measured = self._services_measured, measured
        names: list[str] = []
        if previous_queue is not None and previous_queue != queue:
            names.append("queue.changed")
        if names or (previous_services is not False and previous_services != services):
            names.append("dashboard.changed")
        if previous_measured is not False and previous_measured != measured:
            names.append("services.updated")
        return tuple(names)

    def service_runtime(self, actor: Actor) -> ServiceRuntime:
        """The runtime state per service for the Services page; a stale or failed check is Unknown with its reason."""
        self._permissions.require(actor, PERMISSION_VIEW)
        try:
            view = self._run_read(self._adapter_role(actor), "read-service-status", Capability.SERVICE_STATUS)
        except NotSupportedError as error:
            return ServiceRuntime({}, f"Not supported: {error.reason}")
        except DmsUnavailableError as error:
            if error.pending:
                return ServiceRuntime({}, _REASON_FIRST_CHECK, pending=True)
            return ServiceRuntime({}, f"The service check failed: {error.message or error.code}")
        if not isinstance(view.data, list):
            return ServiceRuntime({}, _REASON_NO_SERVICE_ANSWER)
        now, pending = self._clock(), self._first_check_pending()
        rows = [_runtime_row(item, now, pending) for item in view.data]
        return ServiceRuntime({row.service: row for row in rows})

    def _first_check_pending(self) -> bool:
        reader = getattr(self._adapter, "service_status_pending", None)
        return bool(reader is not None and reader())

    def _service_fingerprints(
        self,
    ) -> tuple[tuple[tuple[str, ...], ...] | None, tuple[tuple[str, ...], ...] | None]:
        """The dashboard fingerprint (no measurement time) and the Services page fingerprint (with it)."""
        try:
            view = self._run_read(Role.READ_ONLY, "read-service-status", Capability.SERVICE_STATUS)
        except NotSupportedError, DmsUnavailableError:
            return None, None
        if not isinstance(view.data, list):
            return None, None
        now, pending = self._clock(), self._first_check_pending()
        base = []
        full = []
        for item in sorted(view.data, key=lambda entry: entry.service):
            row = (item.service, item.state, item.role, str(item.observation), item.detail or "")
            stale = service_condition(item, now)[1]
            # The measurement time is the probe's own: a value served again from its cache keeps it.
            measured_at = item.checked_at.isoformat() if item.checked_at else ""
            base.append(row)
            full.append((*row, measured_at, str(stale), str(pending)))
        return tuple(base), tuple(full)

    def _read_queue(self, role: Role) -> QueueReading:
        try:
            view = self._run_read(role, "list-queue", Capability.MAIL_QUEUE_READ)
        except NotSupportedError:
            return _queue_reading(QueueReadingState.UNSUPPORTED)
        except DmsUnavailableError as error:
            reason = QueueUnknownReason.TIMEOUT if error.code == "timeout" else QueueUnknownReason.UNREACHABLE
            return _queue_reading(QueueReadingState.UNKNOWN, reason)
        data = view.data
        if isinstance(data, QueueReading) and _queue_counts_consistent(data):
            return data
        return _queue_reading(QueueReadingState.UNKNOWN, QueueUnknownReason.PROTOCOL)

    def _queue_status(self, reading: QueueReading, last_good: datetime | None, now: datetime) -> QueueStatus:
        counted = reading.state in (QueueReadingState.KNOWN, QueueReadingState.ZERO)
        measured = reading.measured_at if counted else last_good
        age = None if measured is None else max(0, int((now - measured).total_seconds()))
        return QueueStatus(
            state=reading.state,
            reason=reading.reason if reading.state is QueueReadingState.UNKNOWN else None,
            stale=counted and age is not None and age > QUEUE_STALE_AFTER_SECONDS,
            measured_at=measured,
            age_seconds=age,
            refresh_interval_seconds=QUEUE_REFRESH_SECONDS,
            stale_after_seconds=QUEUE_STALE_AFTER_SECONDS,
            total=reading.total if counted else None,
            deferred=reading.deferred if counted else None,
            active=reading.active if counted else None,
            hold=reading.hold if counted else None,
            capability=self.capability_status(Capability.MAIL_QUEUE_READ),
            simulated=self.simulated,
        )

    def train(self, actor: Actor, message: str, verdict: str) -> View:
        """Spam or ham training is an Operational_Action; refused unexecuted while its capability is unverified."""
        return self._action(actor, "train-spam", {"message": message, "verdict": verdict}, Capability.SPAM_TRAINING)

    def spam_rules(self, actor: Actor) -> View:
        """The allow and block lists with their scores and the symbols Rspamd loaded for them."""
        return self._read(actor, "read-spam-rules", Capability.SPAM_RULES)

    def set_spam_rules(self, actor: Actor, rules: dict[str, Any]) -> View:
        """Replace both lists; needs the settings permission and a verified capability, else refused unexecuted."""
        self._permissions.require(actor, PERMISSION_SETTINGS)
        result = self._adapter.run_operation(
            OperationCall(operation="set-spam-rules", parameters=rules, role=self._adapter_role(actor))
        )
        status = self.capability_status(Capability.SPAM_RULES)
        if result.status is OperationStatus.UNSUPPORTED:
            raise self._refusal(Capability.SPAM_RULES, status, result.message)
        if result.status is OperationStatus.SUCCEEDED:
            return View(status, result.data)
        raise DmsUnavailableError(
            result.technical_error or result.functional_error or "unexpected_response",
            result.message,
            result.technical_detail,
        )

    def delete_queue_entries(self, actor: Actor, entry_ids: list[str]) -> View:
        """Deleting queue entries is an Operational_Action; without a proven channel it is refused unexecuted."""
        return self._action(actor, "delete-queue-entries", {"entry_ids": entry_ids}, Capability.MAIL_QUEUE_WRITE)

    def filter_rules(self, actor: Actor) -> View:
        """The active filter rules are the entries of the manager lists; no Sieve or regexp rules exist."""
        return self.spam_rules(actor)

    def logs(
        self, actor: Actor, category: str, *, page: int = 1, page_size: int = 100, contains: str | None = None
    ) -> LogPage:
        """Masked, filtered and paged log lines of one category; at most 500 lines per page (Requirement 21.3)."""
        if page < 1 or not 1 <= page_size <= MAX_LOG_PAGE:
            message = f"page must be at least 1 and page_size between 1 and {MAX_LOG_PAGE}"
            raise ValueError(message)
        lines, truncated = self.log_lines(actor, category)
        if contains:
            needle = contains.casefold()
            lines = [line for line in lines if needle in line.casefold()]
        start = (page - 1) * page_size
        return LogPage(category, page, page_size, len(lines), lines[start : start + page_size], truncated)

    def log_lines(self, actor: Actor, category: str) -> tuple[list[str], bool]:
        """All readable masked lines of one category, oldest first, and whether older lines were not loaded."""
        if category not in LOG_CATEGORIES:
            message = f"unknown log category: {category}"
            raise ValueError(message)
        view = self._read(actor, "read-logs", Capability.LOG_ACCESS, {"category": category, "max_lines": MAX_LOG_LINES})
        return [mask_secrets(line) for line in view.data.lines], len(view.data.lines) >= MAX_LOG_LINES

    def require_log_reader(self, actor: Actor) -> None:
        """The permission of the static Logs page: the view permission and the adapter role of ``read-logs``."""
        self._permissions.require(actor, PERMISSION_VIEW)
        needed = operation("read-logs").required_role
        if not role_permits(self._adapter_role(actor), needed):
            raise ExecutionNotPermittedError("read-logs", f"role {needed.value} required")

    def logs_status(self, actor: Actor) -> CapabilityStatus:
        self._permissions.require(actor, PERMISSION_VIEW)
        return self.capability_status(Capability.LOG_ACCESS)

    def _action(self, actor: Actor, name: str, parameters: dict[str, Any], capability: Capability) -> View:
        self._permissions.require(actor, PERMISSION_OPERATIONAL_ACTION)
        result = self._adapter.run_operation(
            OperationCall(operation=name, parameters=parameters, role=self._adapter_role(actor))
        )
        status = self.capability_status(capability)
        if result.status is OperationStatus.UNSUPPORTED:
            raise self._refusal(capability, status, result.message)
        if result.status is OperationStatus.SUCCEEDED:
            return View(status, result.data)
        raise DmsUnavailableError(
            result.technical_error or "unexpected_response", result.message, result.technical_detail
        )

    def _read(self, actor: Actor, name: str, capability: Capability, parameters: dict[str, Any] | None = None) -> View:
        self._permissions.require(actor, PERMISSION_VIEW)
        return self._run_read(self._adapter_role(actor), name, capability, parameters)

    def _refusal(
        self, capability: Capability, status: CapabilityStatus, message: str
    ) -> NotSupportedError | ResourceUnreadableError:
        """Unreadable when the adapter says its configured source is unreadable; otherwise unsupported."""
        reader = getattr(self._adapter, "unreadable_reasons", None)
        reason = None if reader is None else reader().get(capability)
        if reason is not None:
            return ResourceUnreadableError(status, message or reason)
        return NotSupportedError(status, message or _REASON_NO_PATH)

    def _run_read(
        self, role: Role, name: str, capability: Capability, parameters: dict[str, Any] | None = None
    ) -> View:
        call = OperationCall(operation=name, parameters=parameters or {}, role=role)
        result = self._adapter.run_operation(call)
        status = self.capability_status(capability)
        if result.status is OperationStatus.UNSUPPORTED:
            raise self._refusal(capability, status, result.message)
        if result.status is not OperationStatus.SUCCEEDED:
            raise DmsUnavailableError(
                result.technical_error or result.functional_error or "unexpected_response",
                result.message,
                result.technical_detail,
            )
        probe = getattr(self._adapter, "stale_since", None)
        return View(status, result.data, None if probe is None else probe(call))
