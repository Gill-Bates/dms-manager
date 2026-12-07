#!/usr/bin/env python3
#
# app/adapters/base.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsAdapter protocol, result types and the shared execution path of every operation (design C.3).

The executor in this module is what every adapter implementation runs an operation through: it
validates the parameters against the contract before anything runs (Requirement 11.3, 11.4), answers
"unsupported" without execution (11.7), answers within the contract time limit (11.6; a handler
that is already running is not aborted, so a timeout does not prove "not applied"), separates
functional from technical errors (11.10) and returns a result with status, duration and a sanitized
message (11.5). Schema conformity alone never grants execution: role, capability and, for
configuration operations, the Apply_Engine grant are checked as well (11.9).
"""

from __future__ import annotations

import contextvars
import re
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from app.adapters.contract import (
    TECHNICAL_ERRORS,
    Classification,
    OperationDefinition,
    OperationStatus,
    ParameterError,
    Params,
    Role,
    UnknownOperationError,
    VersionResult,
    operation,
)
from app.schemas.capabilities import Capability
from app.schemas.domain import SettingValue
from app.settings.registry import ApplyClass

_MAX_MESSAGE_LENGTH = 300
_REMOVED = "[removed]"
_CRYPT_HASH = re.compile(r"\$[0-9A-Za-z_-]+\$[^\s]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_SECRET_PARAMETER_HINTS = ("hash", "password")
_ROLE_RANK = {Role.READ_ONLY: 0, Role.OPERATOR: 1, Role.ADMINISTRATOR: 2}


def role_permits(role: Role, required: Role) -> bool:
    """Whether a role reaches an operation that needs ``required``."""
    return _ROLE_RANK[role] >= _ROLE_RANK[required]


TECHNICAL_UNSUPPORTED = "unsupported_operation"
TECHNICAL_TIMEOUT = "timeout"
TECHNICAL_UNEXPECTED = "unexpected_response"
TECHNICAL_UNREACHABLE = "interface_unreachable"
MAX_RUNNING_HANDLERS = 8


class Availability(StrEnum):
    """Availability of a capability as observed; unobserved stays unknown (Requirement 13.9)."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class EvidenceBasis(StrEnum):
    """What a capability observation rests on (Requirement 13.9)."""

    STATUS_QUERY = "status_query"
    OBSERVED_BEHAVIOUR = "observed_behaviour"
    CONFIGURATION_VALUE = "configuration_value"


class CapabilityObservation(BaseModel):
    """One capability as reported by an adapter, with the basis of the statement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    capability: Capability
    state: Availability
    basis: EvidenceBasis | None = None


class DmsRepr(BaseModel):
    """Version-specific DMS representation of one setting; the value stays out of every repr."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target: str = Field(description="Where the value lives, for example env:NAME or file:NAME")
    name: str
    value: str = Field(repr=False)


class NotTranslatableError(ValueError):
    """The setting has no representation in this DMS version."""

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(f"{key}: {reason}")
        self.key = key
        self.reason = reason


class ApplyGrant(BaseModel):
    """Marks a call as made on behalf of a confirmed Apply (Requirement 11.9).

    The Apply_Engine creates it. The adapter cannot verify the confirmation itself; the grant keeps a
    configuration operation from running without an Apply and makes the origin visible in the call.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    change_set_id: int = Field(ge=1)
    plan_id: str = Field(min_length=1, max_length=128)


class OperationCall(BaseModel):
    """A request for one Approved_Operation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: str
    parameters: dict[str, Any] = Field(default_factory=dict, repr=False)
    role: Role
    grant: ApplyGrant | None = None


# technical_detail of a read that has not had its first attempt yet; the typed signal for a pending (not failed) read.
DETAIL_LOADING = "loading"


class OperationResult(BaseModel):
    """Result of one operation (Requirement 11.5); ``simulated`` marks every simulated result (47.8)."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    operation: str
    status: OperationStatus
    duration_ms: int = Field(ge=0)
    message: str = ""
    functional_error: str | None = None
    technical_error: str | None = None
    technical_detail: str | None = None
    data: Any = None
    simulated: bool

    @model_validator(mode="after")
    def _codes_match_status(self) -> OperationResult:
        if self.functional_error and self.technical_error:
            raise ValueError(_BOTH_CODES)
        if self.technical_error is not None and self.technical_error not in TECHNICAL_ERRORS:
            raise ValueError(_UNKNOWN_TECHNICAL)
        if self.technical_detail is not None and self.technical_error is None:
            raise ValueError(_DETAIL_WITHOUT_CODE)
        failed = self.status is not OperationStatus.SUCCEEDED
        if (self.functional_error or self.technical_error) and not failed:
            raise ValueError(_CODE_ON_SUCCESS)
        if self.status is OperationStatus.FAILED and not (self.functional_error or self.technical_error):
            raise ValueError(_FAILED_WITHOUT_CODE)
        return self


_BOTH_CODES = "a result carries a functional or a technical error code, not both"
_UNKNOWN_TECHNICAL = "unknown technical error code"
_CODE_ON_SUCCESS = "a successful result carries no error code"
_DETAIL_WITHOUT_CODE = "a technical detail needs a technical error code"
_FAILED_WITHOUT_CODE = "a failed result carries an error code"


class FunctionalError(Exception):
    """A business error of the operation, for example ``mailbox_exists``; ``data`` is a typed state of the failure."""

    def __init__(self, code: str, message: str = "", data: Any = None) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.data = data


class TechnicalError(Exception):
    """A technical error, for example ``interface_unreachable``; ``detail`` is a stable sub-state of the code."""

    def __init__(self, code: str, message: str = "", detail: str | None = None, data: Any = None) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.detail = detail
        self.data = data


class ExecutionNotPermittedError(PermissionError):
    """A valid call lacks the role or the Apply grant; nothing was executed."""

    def __init__(self, operation_name: str, reason: str) -> None:
        super().__init__(f"{operation_name}: {reason}")
        self.operation = operation_name
        self.reason = reason


@runtime_checkable
class DmsAdapter(Protocol):
    """The interface every DMS_Adapter implements (Requirement 8.6, 39.14).

    ``simulated`` is True for adapters that do not talk to a DMS; every consumer that answers a request
    from such an adapter marks the answer as simulated (X-DMS-Simulated).
    """

    simulated: bool

    def detect_version(self) -> VersionResult: ...

    def detect_capabilities(self) -> list[CapabilityObservation]: ...

    def read_state(self, keys: list[str]) -> dict[str, SettingValue]:
        """DMS to Logical_Keys; a value that cannot be translated back is Unknown (Requirement 39.8)."""
        ...

    def to_dms(self, key: str, value: object) -> DmsRepr:
        """Logical_Key to the version-specific DMS representation (Requirement 39.7)."""
        ...

    def from_dms(self, key: str, representation: DmsRepr) -> SettingValue:
        """Back-translation of one representation; needed to test Requirement 39.9 per adapter."""
        ...

    def run_operation(self, call: OperationCall) -> OperationResult: ...

    def wait_for_writers(self, timeout: float) -> bool:
        """Wait until no handler of a non-read operation runs, timed-out ones included; False at the deadline."""
        ...


type Handler = Callable[[Params], Any]
type AvailabilityLookup = Callable[[Capability], Availability]


def sanitize_message(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Remove secrets, hashes and control characters and bound the length (Requirement 11.5)."""
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, _REMOVED)
    cleaned = _CRYPT_HASH.sub(_REMOVED, cleaned)
    cleaned = _CONTROL.sub(" ", cleaned).strip()
    return cleaned[:_MAX_MESSAGE_LENGTH]


def _secret_values(parameters: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        value
        for name, value in parameters.items()
        if isinstance(value, str) and any(hint in name for hint in _SECRET_PARAMETER_HINTS)
    )


def default_timeout(definition: OperationDefinition) -> float:
    return float(definition.timeout_seconds)


@dataclass(frozen=True)
class _Outcome:
    duration_ms: int = 0
    message: str = ""
    functional: str | None = None
    technical: str | None = None
    detail: str | None = None
    data: Any = None


class OperationExecutor:
    """The execution path shared by all adapter implementations."""

    def __init__(
        self,
        handlers: Mapping[str, Handler],
        *,
        availability: AvailabilityLookup,
        simulated: bool,
        timeout_for: Callable[[OperationDefinition], float] = default_timeout,
        max_running: int = MAX_RUNNING_HANDLERS,
    ) -> None:
        self._handlers = dict(handlers)
        self._availability = availability
        # An adapter that knows why a capability can never be available sets this after construction.
        self.unavailable_reason: Callable[[Capability], str | None] = lambda _capability: None
        self._simulated = simulated
        self._timeout_for = timeout_for
        # A slot is held until the handler really returns, so timed-out handlers count too.
        self._slots = threading.BoundedSemaphore(max_running)
        self._pool = ThreadPoolExecutor(max_workers=max_running, thread_name_prefix="adapter-operation")
        self._writers = 0
        self._writers_changed = threading.Condition()

    def run(self, call: OperationCall) -> OperationResult:
        """Run one call. Raises ParameterError or ExecutionNotPermittedError before any execution."""
        try:
            definition = operation(call.operation)
        except UnknownOperationError:
            outcome = _Outcome(message="not an approved operation", technical=TECHNICAL_UNSUPPORTED)
            return self._answer(call.operation, OperationStatus.UNSUPPORTED, outcome)
        params = definition.validate_parameters(call.parameters)
        if definition.apply_class is ApplyClass.UNSUPPORTED:
            return self._unsupported(definition, "no integration path has been verified")
        self._check_permission(definition, call)
        blocked = self._blocked_capability(definition)
        if blocked is not None:
            return self._unsupported(definition, blocked)
        handler = self._handlers.get(definition.name)
        if handler is None:
            return self._unsupported(definition, "not provided by this adapter implementation")
        return self._execute(definition, handler, params, call)

    def _check_permission(self, definition: OperationDefinition, call: OperationCall) -> None:
        if not role_permits(call.role, definition.required_role):
            raise ExecutionNotPermittedError(definition.name, f"role {definition.required_role.value} required")
        if definition.classification is Classification.CONFIGURATION and call.grant is None:
            raise ExecutionNotPermittedError(definition.name, "configuration operations run only inside an Apply")

    def _blocked_capability(self, definition: OperationDefinition) -> str | None:
        strict = definition.classification is Classification.CONFIGURATION
        for capability in definition.capabilities:
            state = self._availability(capability)
            if state is Availability.UNAVAILABLE or (strict and state is not Availability.AVAILABLE):
                return self.unavailable_reason(capability) or f"Capability {capability.value} is {state.value}"
        return None

    def _unsupported(self, definition: OperationDefinition, reason: str) -> OperationResult:
        outcome = _Outcome(message=reason, technical=TECHNICAL_UNSUPPORTED)
        return self._answer(definition.name, OperationStatus.UNSUPPORTED, outcome)

    def _execute(
        self, definition: OperationDefinition, handler: Handler, params: Params, call: OperationCall
    ) -> OperationResult:
        started = time.monotonic()
        if not self._slots.acquire(blocking=False):
            message = "too many running operations; nothing was executed"
            outcome = _Outcome(_elapsed(started), message, technical=TECHNICAL_UNREACHABLE)
            return self._answer(definition.name, OperationStatus.FAILED, outcome)
        # The handler keeps the context it was started in, such as the change set of its Apply.
        context = contextvars.copy_context()
        writes = definition.classification is not Classification.READ
        if writes:
            self._count_writer(1)
        try:
            future = self._pool.submit(self._run_handler, context, handler, params, writes)
        except BaseException:
            self._slots.release()
            if writes:
                self._count_writer(-1)
            raise
        try:
            error = future.exception(timeout=self._timeout_for(definition))
        except FutureTimeoutError:
            # A running handler cannot be cancelled and may still change state after this answer.
            message = "time limit exceeded; execution state undetermined"
            outcome = _Outcome(_elapsed(started), message, technical=TECHNICAL_TIMEOUT)
            return self._answer(definition.name, OperationStatus.TIMED_OUT, outcome)
        elapsed = _elapsed(started)
        if error is not None:
            return self._failure(definition, error, elapsed, _secret_values(call.parameters))
        try:
            checked = TypeAdapter(definition.result).validate_python(future.result())
        except ValidationError:
            return self._unexpected(definition, elapsed, "response does not match the result type of the contract")
        return self._answer(definition.name, OperationStatus.SUCCEEDED, _Outcome(elapsed, data=checked))

    def _run_handler(self, context: contextvars.Context, handler: Handler, params: Params, writes: bool) -> Any:
        try:
            return context.run(handler, params)
        finally:
            self._slots.release()
            if writes:
                self._count_writer(-1)

    def _count_writer(self, delta: int) -> None:
        with self._writers_changed:
            self._writers += delta
            self._writers_changed.notify_all()

    def wait_for_writers(self, timeout: float) -> bool:
        """Wait until no handler of a non-read operation runs, timed-out ones included; False at the deadline."""
        with self._writers_changed:
            return self._writers_changed.wait_for(lambda: self._writers == 0, timeout)

    def _failure(
        self, definition: OperationDefinition, error: BaseException, elapsed: int, secrets: tuple[str, ...]
    ) -> OperationResult:
        if isinstance(error, FunctionalError):
            if error.code not in definition.functional_errors:
                return self._unexpected(definition, elapsed, "unknown functional error code")
            message = sanitize_message(error.message, secrets)
            outcome = _Outcome(elapsed, message, functional=error.code, data=error.data)
            return self._answer(definition.name, OperationStatus.FAILED, outcome)
        if isinstance(error, TechnicalError):
            known = error.code in TECHNICAL_ERRORS
            code = error.code if known else TECHNICAL_UNEXPECTED
            detail = error.detail if known else None
            message = sanitize_message(error.message, secrets)
            outcome = _Outcome(elapsed, message, technical=code, detail=detail, data=error.data)
            return self._answer(definition.name, OperationStatus.FAILED, outcome)
        # Details of an implementation error stay out of the result.
        return self._unexpected(definition, elapsed, "unexpected error in the adapter implementation")

    def _unexpected(self, definition: OperationDefinition, elapsed: int, message: str) -> OperationResult:
        outcome = _Outcome(elapsed, message, technical=TECHNICAL_UNEXPECTED)
        return self._answer(definition.name, OperationStatus.FAILED, outcome)

    def _answer(self, name: str, status: OperationStatus, outcome: _Outcome) -> OperationResult:
        return OperationResult(
            operation=name,
            status=status,
            duration_ms=outcome.duration_ms,
            message=outcome.message,
            functional_error=outcome.functional,
            technical_error=outcome.technical,
            technical_detail=outcome.detail,
            data=outcome.data,
            simulated=self._simulated,
        )


def _elapsed(started: float) -> int:
    return max(0, round((time.monotonic() - started) * 1000))


__all__ = [
    "ApplyGrant",
    "Availability",
    "AvailabilityLookup",
    "CapabilityObservation",
    "DmsAdapter",
    "DmsRepr",
    "EvidenceBasis",
    "ExecutionNotPermittedError",
    "FunctionalError",
    "Handler",
    "NotTranslatableError",
    "OperationCall",
    "OperationExecutor",
    "OperationResult",
    "ParameterError",
    "TechnicalError",
    "sanitize_message",
]
