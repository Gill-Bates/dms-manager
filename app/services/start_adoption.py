#!/usr/bin/env python3
#
# app/services/start_adoption.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Adoption of written start settings by the running mail server (Requirements 3.4, 3.5, 3.8).

`evaluate_adoption` is pure. It states per Logical_Key whether the running mail server shows the written
value (Effective), does not show it yet (Recreate_Pending) or has no observable value at all
(Applied_Unverified). A recreation of the container is never assumed and never claimed: the only inputs are
the recorded generation, the stored value and a measurement taken after the write.

The service around it reads through the adapter only, writes nothing but one audit event and never talks
to Docker. The operator step it shows is text for the operator; the manager does not run it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import (
    OPERATION_READ_START_SETTINGS,
    OperationStatus,
    Role,
    RunningSettingReading,
    StartSettingReading,
)
from app.apply.model import OperatorStep
from app.apply.plan import (
    OPERATOR_RECREATE_COMMAND,
    OPERATOR_RECREATE_DIRECTORY,
    OPERATOR_RECREATE_KIND,
    OPERATOR_RECREATE_NOTE,
)
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    AuditEvent,
    AuditLogRepository,
    GenerationTarget,
    Record,
    StartGenerationRepository,
    utc_now,
)
from app.schemas.domain import Adoption, ValueSource
from app.services.actual_state import ActualStateReader, Observed
from app.services.ports import Actor, AuditSink, PermissionChecker
from app.services.staging import (
    LABEL_LAST_APPROVED,
    OPEN_STATUSES,
    PERMISSION_APPLY,
    PERMISSION_VIEW,
    ChangeItemKind,
    StagingService,
)
from app.settings.registry import (
    KEY_MESSAGE_SIZE_LIMIT,
    ApplyClass,
    SettingDefinition,
    SettingsRegistry,
    SettingType,
    UnknownSettingError,
)

logger = logging.getLogger(__name__)

OBSERVATION_NONE = "none"
OBSERVATION_UNREADABLE = "unreadable"
MEASUREMENT_INTERVAL = timedelta(seconds=30)
AUDIT_RECREATE_REPORTED = "mail_server.recreate_reported"
AUDIT_RESULT_REPORTED = "reported"
AUDIT_TARGET = "mail-server"
NOTE_UNCONFIRMED = "adoption not confirmed"
NOTE_UNREADABLE = f"{NOTE_UNCONFIRMED}: the running mail server could not be read"
NOTE_PENDING = "the running mail server does not show the written value yet"
NOTE_EFFECTIVE = "the running mail server shows the written value"
NOTE_DIFFERS = "the written value differs from the last recorded write"
NOTE_REPORTED = "reported by the operator, not proven"
# Keys the Privileged_Executor applies at runtime: there is no container recreation to wait for or to ask for.
RUNTIME_HANDLER_KEYS = frozenset(
    {
        "services.clamav.enabled",
        "services.postgrey.enabled",
        "spam.greylisting.enabled",
        "spam.learning.auto.enabled",
        "spam.move_to_junk.enabled",
        "spam.check_authenticated.enabled",
        "security.sender_spoof_protection.enabled",
        "tls.level",
        "smtp.dnsbl.enabled",
        "smtp.postscreen.action",
        "mail.message_size_limit",
        "mail.mailbox_size_limit",
        "relay.default_host",
        "forwarding.srs.enabled",
        "forwarding.srs.exclude_domains",
        "forwarding.srs.sender_classes",
        "logs.rotation.interval",
        "logs.rotation.count",
        "reports.pflogsumm.trigger",
        "reports.pflogsumm.recipient",
        "reports.pflogsumm.sender",
        "reports.logwatch.interval",
        "reports.logwatch.recipient",
        "reports.logwatch.sender",
        "reports.recipient",
        "reports.sender",
    }
)
# DMS announces a bare SIZE without a number for a limit of 0 (RFC 1870), which the reader maps to Unknown.
UNOBSERVABLE_VALUES: Mapping[str, frozenset[Any]] = {KEY_MESSAGE_SIZE_LIMIT: frozenset({0})}
NOTE_UNOBSERVABLE_VALUE = f"{NOTE_UNCONFIRMED}: the running mail server shows no number for this value"


@dataclass(frozen=True)
class Generation:
    """The last recorded write of one Start_Setting."""

    key: str
    id: int
    written_at: datetime
    target: GenerationTarget


@dataclass(frozen=True)
class Observation:
    """One measurement of a running value; a non-known state carries no value."""

    state: str
    value: Any
    started_at: datetime | None
    observed_at: datetime | None


@dataclass(frozen=True)
class ObservationContract:
    """What the adapter contract says a running mail server can show for one key."""

    observation: str
    covers: str | None
    default: Any
    unobservable: frozenset[Any] = frozenset()


class AdoptionView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    state: Adoption
    generation: int
    written_at: datetime
    observed_at: datetime | None
    covers: str | None
    note: str
    operator_step: OperatorStep | None


def recreate_step(written_at: datetime, *, unconfirmed: bool = False, unreadable: bool = False) -> OperatorStep:
    """The step the operator runs by hand; it is shown, never executed (Requirement 3.2)."""
    note = f"{OPERATOR_RECREATE_NOTE} Run it after {written_at.isoformat()}."
    if unreadable:
        note += " The adoption stays unconfirmed because the running mail server could not be read."
    elif unconfirmed:
        note += " The adoption stays unconfirmed because the running mail server shows no value for this setting."
    return OperatorStep(
        kind=OPERATOR_RECREATE_KIND,
        working_directory=OPERATOR_RECREATE_DIRECTORY,
        command=OPERATOR_RECREATE_COMMAND,
        note=note,
    )


def _same_value(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right


def written_matches(generation: Generation, written: Observed | None) -> bool:
    """Whether the stored value is the target of the last generation; Unknown never matches."""
    if written is None or not written.known:
        return False
    if not generation.target.present:
        return not written.present
    return written.present and _same_value(written.value, generation.target.value)


def _current_evidence(observations: Sequence[Observation], written_at: datetime, now: datetime) -> Observation | None:
    """The newest observation when it is known, began after the write and is still current; else None."""
    timed = [o for o in observations if o.observed_at is not None]
    if not timed:
        return None
    newest = max(timed, key=lambda o: o.observed_at or written_at)
    if newest.state != "known" or newest.started_at is None or newest.observed_at is None:
        return None
    if newest.started_at <= written_at or newest.observed_at <= newest.started_at:
        return None
    return newest if now - newest.observed_at <= MEASUREMENT_INTERVAL else None


def evaluate_adoption(
    generations: Mapping[str, Generation],
    written: Mapping[str, Observed],
    observations: Mapping[str, Sequence[Observation]],
    contract: Mapping[str, ObservationContract],
    *,
    now: datetime,
) -> dict[str, AdoptionView | None]:
    """The adoption state per key; None where there is no generation or the stored value is not its target.

    A key depends only on its own generation, stored value and observations.
    """
    return {
        key: _evaluate_key(
            generation,
            written.get(key),
            observations.get(key, ()),
            contract.get(key) or ObservationContract(OBSERVATION_UNREADABLE, None, None),
            now,
        )
        for key, generation in sorted(generations.items())
    }


def _evaluate_key(
    generation: Generation,
    written: Observed | None,
    observations: Sequence[Observation],
    contract: ObservationContract,
    now: datetime,
) -> AdoptionView | None:
    if not written_matches(generation, written):
        return None
    target = generation.target
    expected = target.value if target.present else contract.default

    runtime = generation.key in RUNTIME_HANDLER_KEYS

    def view(state: Adoption, note: str, *, observed: Observation | None = None, step: bool = False) -> AdoptionView:
        if runtime and state is Adoption.RECREATE_PENDING:
            state, note = Adoption.APPLIED_UNVERIFIED, f"{NOTE_UNCONFIRMED}: {note}"
        unconfirmed = state is Adoption.APPLIED_UNVERIFIED
        unreadable = unconfirmed and contract.observation == OBSERVATION_UNREADABLE
        return AdoptionView(
            key=generation.key,
            state=state,
            generation=generation.id,
            written_at=generation.written_at,
            observed_at=None if observed is None else observed.observed_at,
            covers=contract.covers if state is Adoption.EFFECTIVE else None,
            note=note,
            operator_step=recreate_step(generation.written_at, unconfirmed=unconfirmed, unreadable=unreadable)
            if step and not runtime
            else None,
        )

    if contract.observation == OBSERVATION_NONE:
        return view(Adoption.APPLIED_UNVERIFIED, NOTE_UNCONFIRMED, step=True)
    if any(_same_value(expected, value) for value in contract.unobservable):
        return view(Adoption.APPLIED_UNVERIFIED, NOTE_UNOBSERVABLE_VALUE, step=True)
    if contract.observation == OBSERVATION_UNREADABLE:
        return view(Adoption.APPLIED_UNVERIFIED, NOTE_UNREADABLE, step=True)
    # An observation counts only if DMS produces it solely in _setup(), so a plain restart cannot fake it;
    # a running daemon never counts.
    evidence = _current_evidence(observations, generation.written_at, now)
    if evidence is not None and _same_value(evidence.value, expected):
        return view(Adoption.EFFECTIVE, NOTE_EFFECTIVE, observed=evidence)
    return view(Adoption.RECREATE_PENDING, NOTE_PENDING, step=True)


class ReportedRecreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    actor: str
    reported_at: datetime
    note: str = NOTE_REPORTED


class AdoptionSummary(BaseModel):
    """The shared read case behind the Web_GUI and the REST API (Requirement 4.3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    writing: bool
    settings: dict[str, AdoptionView | None]
    differing: list[str]
    operator_step: OperatorStep | None
    last_written_at: datetime | None
    recreate_evidence: None = None
    reported_recreate: ReportedRecreate | None


@dataclass(frozen=True)
class AdoptionDependencies:
    database: Database
    registry: SettingsRegistry
    adapter: DmsAdapter
    permissions: PermissionChecker
    audit: AuditSink
    writing: Callable[[], bool]


@dataclass(frozen=True)
class AdoptionOptions:
    clock: Callable[[], datetime] = utc_now
    interval: timedelta = MEASUREMENT_INTERVAL


@dataclass(frozen=True)
class _Measurement:
    signature: tuple[tuple[str, int], ...]
    attempted_at: datetime
    observations: dict[str, list[Observation]] = field(default_factory=dict)
    observed: dict[str, str] = field(default_factory=dict)
    covers: dict[str, str | None] = field(default_factory=dict)


class StartAdoptionService:
    """Reads the adoption state; one measurement per interval is shared by every caller."""

    def __init__(self, dependencies: AdoptionDependencies, options: AdoptionOptions | None = None) -> None:
        self._deps = dependencies
        self._options = options or AdoptionOptions()
        self._generations = StartGenerationRepository(dependencies.database)
        self._audit_log = AuditLogRepository(dependencies.database)
        self._reader = ActualStateReader(dependencies.adapter, dependencies.registry, self._options.clock)
        self._lock = threading.Lock()
        self._measurement: _Measurement | None = None

    def summary(self, actor: Actor) -> AdoptionSummary:
        """The adoption state of every written start setting; the permission is checked before any read."""
        self._deps.permissions.require(actor, PERMISSION_VIEW)
        generations = self._load_generations()
        reported = self._last_report()
        last_written = max((g.written_at for g in generations.values()), default=None)
        if self._deps.writing():
            return AdoptionSummary(
                writing=True,
                settings={},
                differing=[],
                operator_step=None,
                last_written_at=last_written,
                reported_recreate=reported,
            )
        keys = sorted(generations)
        written = self._reader.read(keys).values if keys else {}
        now = self._options.clock()
        measurement = self._measure(keys, now) if keys else None
        contract = self._contract(generations, measurement)
        observations = {} if measurement is None else measurement.observations
        views = evaluate_adoption(generations, written, observations, contract, now=now)
        steps = [view.operator_step for view in views.values() if view is not None and view.operator_step]
        return AdoptionSummary(
            writing=False,
            settings=views,
            differing=[key for key, view in views.items() if view is None],
            operator_step=steps[0] if steps else None,
            last_written_at=last_written,
            reported_recreate=reported,
        )

    def report_recreated(self, actor: Actor) -> ReportedRecreate:
        """Records the operator's statement; no adoption state changes (Requirement 3.8)."""
        self._deps.permissions.require(actor, PERMISSION_APPLY)
        event = AuditEvent(
            actor=actor.name,
            action=AUDIT_RECREATE_REPORTED,
            result=AUDIT_RESULT_REPORTED,
            target=AUDIT_TARGET,
            source_ip=actor.source_ip,
        )
        self._deps.audit.record(event)
        reported = self._last_report()
        if reported is None:
            return ReportedRecreate(actor=actor.name, reported_at=self._options.clock())
        return reported

    def _load_generations(self) -> dict[str, Generation]:
        result: dict[str, Generation] = {}
        for key, record in self._generations.latest_per_key().items():
            try:
                self._deps.registry.lookup(key)
            except UnknownSettingError:
                logger.warning("a recorded generation names the unknown setting %s", key)
                continue
            result[key] = _generation(key, record)
        return result

    def _last_report(self) -> ReportedRecreate | None:
        rows = self._audit_log.query(action=AUDIT_RECREATE_REPORTED, newest_first=True, limit=1)
        if not rows:
            return None
        return ReportedRecreate(actor=rows[0]["actor"], reported_at=datetime.fromisoformat(rows[0]["ts_utc"]))

    def _contract(
        self, generations: Mapping[str, Generation], measurement: _Measurement | None
    ) -> dict[str, ObservationContract]:
        contract: dict[str, ObservationContract] = {}
        for key in generations:
            definition, _ = self._deps.registry.lookup(key)
            observed = OBSERVATION_UNREADABLE if measurement is None else measurement.observed.get(key)
            contract[key] = ObservationContract(
                observation=observed or OBSERVATION_UNREADABLE,
                covers=None if measurement is None else measurement.covers.get(key),
                default=definition.default,
                unobservable=UNOBSERVABLE_VALUES.get(key, frozenset()),
            )
        return contract

    def _measure(self, keys: list[str], now: datetime) -> _Measurement:
        """The shared measurement; a new generation or an expired interval starts a new one."""
        signature = tuple((key, record["id"]) for key, record in sorted(self._generations.latest_per_key().items()))
        with self._lock:
            current = self._measurement
            if (
                current is not None
                and current.signature == signature
                and now - current.attempted_at < self._options.interval
            ):
                return current
            self._measurement = self._take(keys, signature, now)
            return self._measurement

    def _take(self, keys: list[str], signature: tuple[tuple[str, int], ...], now: datetime) -> _Measurement:
        readings, unsupported = self.read_running(keys)
        if unsupported:
            return _Measurement(signature, now, observed=dict.fromkeys(keys, OBSERVATION_NONE))
        measurement = _Measurement(signature, now)
        for reading in (readings or {}).values():
            measurement.observed[reading.key] = (
                OBSERVATION_NONE if reading.state == "not_observable" else reading.source or "observed"
            )
            measurement.covers[reading.key] = reading.covers
            measurement.observations[reading.key] = [
                Observation(reading.state, reading.value, reading.started_at, reading.observed_at)
            ]
        return measurement

    def read_running(self, keys: Sequence[str]) -> tuple[dict[str, RunningSettingReading] | None, bool]:
        """The running values of start settings and whether the adapter has no such reading; (None, False) = failed."""
        call = OperationCall(operation="read-running-settings", parameters={"keys": list(keys)}, role=Role.READ_ONLY)
        try:
            result = self._deps.adapter.run_operation(call)
        except Exception:
            logger.warning("reading the running start settings failed", exc_info=True)
            return None, False
        if result.status is OperationStatus.UNSUPPORTED:
            return None, True
        if result.status is not OperationStatus.SUCCEEDED:
            return None, False
        return {reading.key: reading for reading in result.data or ()}, False

    def read_stored(self, keys: Sequence[str]) -> dict[str, StartSettingReading] | None:
        """The stored (written) values of start settings; None when no reading exists."""
        call = OperationCall(
            operation=OPERATION_READ_START_SETTINGS, parameters={"keys": list(keys)}, role=Role.READ_ONLY
        )
        try:
            result = self._deps.adapter.run_operation(call)
        except Exception:
            logger.warning("reading the stored start values failed", exc_info=True)
            return None
        if result.status is not OperationStatus.SUCCEEDED:
            return None
        return {reading.key: reading for reading in result.data or ()}


class StateKind(StrEnum):
    """How a single state of a setting is known; a missing value is never shown as a value."""

    KNOWN = "known"
    NOT_SET = "not_set"
    UNKNOWN = "unknown"
    NOT_OBSERVABLE = "not_observable"
    NOT_APPLICABLE = "not_applicable"


class StateValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: StateKind
    value: Any = None
    observed_at: datetime | None = None
    covers: str | None = None


class StagedValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    change_set_id: int
    label: str
    kind: ChangeItemKind
    value: Any = None


class SettingStates(BaseModel):
    """The separate states of one setting (Requirement 4.2); nothing is derived from another one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    desired: StateValue
    staged: list[StagedValue]
    written: StateValue
    running: StateValue
    adoption: AdoptionView | None
    value_source: ValueSource | None


class SettingStatesView(SettingStates):
    key: str


class MailServerSetting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    group: str
    type: SettingType
    description: str
    apply_class: ApplyClass
    default: Any = None
    minimum: str | None = None
    maximum: str | None = None
    allowed_values: list[str] | None = None
    sensitive: bool = False
    states: SettingStates


class MailServerGroup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group: str
    settings: list[MailServerSetting]


class MailServerSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    writing: bool
    groups: list[MailServerGroup]


class StartSettingExtras(BaseModel):
    """What `/settings/status` adds for one start setting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    group: str | None
    value_source: ValueSource | None
    adoption: Adoption | None


GROUP_ORDER = ("delivery", "security", "forwarding", "spam", "reports")
_NO_GROUP = "other"


def is_start_setting(definition: SettingDefinition) -> bool:
    return definition.apply_class is ApplyClass.MAIL_SERVER_RECREATE


def wire_value(definition: SettingDefinition, value: Any) -> Any:
    """Integers of integer settings travel as decimal strings, so no client rounds a 64-bit limit (Requirement 5.6)."""
    if definition.type is SettingType.INTEGER and type(value) is int:
        return str(value)
    return value


# An integer start setting never needs more digits; a longer text stays a string so staging refuses it (invalid_value).
MAX_WIRE_DIGITS = 64


def parse_wire_value(definition: SettingDefinition, value: Any) -> Any:
    """The integer behind a decimal string of an integer start setting; every other value stays as sent."""
    if is_start_setting(definition) and definition.type is SettingType.INTEGER and isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdecimal() and len(text) <= MAX_WIRE_DIGITS:
            return int(text)
    return value


@dataclass(frozen=True)
class MailServerDependencies:
    registry: SettingsRegistry
    staging: StagingService
    adoption: StartAdoptionService
    permissions: PermissionChecker


class MailServerSettingsService:
    """The read case behind `GET /mail-server/settings`, `/settings/{key}/states` and the Web_GUI (Requirement 4.3)."""

    def __init__(self, dependencies: MailServerDependencies) -> None:
        self._deps = dependencies

    def settings(self, actor: Actor) -> MailServerSettings:
        self._deps.permissions.require(actor, PERMISSION_VIEW)
        definitions = [d for d in self._deps.registry.definitions if is_start_setting(d)]
        context = self._context(actor, definitions)
        grouped: dict[str, list[MailServerSetting]] = {}
        for definition in sorted(definitions, key=lambda d: d.key):
            group = definition.group or _NO_GROUP
            grouped.setdefault(group, []).append(self._setting(actor, definition, context))
        order = [g for g in GROUP_ORDER if g in grouped] + sorted(g for g in grouped if g not in GROUP_ORDER)
        return MailServerSettings(
            writing=context.summary.writing, groups=[MailServerGroup(group=g, settings=grouped[g]) for g in order]
        )

    def states(self, actor: Actor, key: str) -> SettingStatesView:
        self._deps.permissions.require(actor, PERMISSION_VIEW)
        definition, _ = self._deps.registry.lookup(key)
        context = self._context(actor, [definition] if is_start_setting(definition) else [])
        return SettingStatesView(key=key, **self._states(actor, key, definition, context).model_dump())

    def extras(self, actor: Actor) -> dict[str, StartSettingExtras]:
        """Group, Value_Source and adoption state of every start setting."""
        self._deps.permissions.require(actor, PERMISSION_VIEW)
        definitions = [d for d in self._deps.registry.definitions if is_start_setting(d)]
        context = self._context(actor, definitions, running=False)
        result: dict[str, StartSettingExtras] = {}
        for definition in definitions:
            adoption = context.summary.settings.get(definition.key)
            result[definition.key] = StartSettingExtras(
                group=definition.group,
                value_source=self._value_source(definition, context),
                adoption=None if adoption is None else adoption.state,
            )
        return result

    def _context(self, actor: Actor, definitions: list[SettingDefinition], *, running: bool = True) -> _Context:
        summary = self._deps.adoption.summary(actor)
        keys = [d.key for d in definitions if not d.sensitive]
        stored = self._deps.adoption.read_stored(keys) if keys else {}
        live, unsupported = self._deps.adoption.read_running(keys) if keys and running else ({}, False)
        return _Context(summary, stored, live, unsupported, self._deps.staging.list_change_sets(actor, None))

    def _setting(self, actor: Actor, definition: SettingDefinition, context: _Context) -> MailServerSetting:
        return MailServerSetting(
            key=definition.key,
            group=definition.group or _NO_GROUP,
            type=definition.type,
            description=definition.description,
            apply_class=definition.apply_class,
            default=wire_value(definition, definition.default),
            minimum=None if definition.minimum is None else str(definition.minimum),
            maximum=None if definition.maximum is None else str(definition.maximum),
            allowed_values=definition.allowed_values,
            sensitive=definition.sensitive,
            states=self._states(actor, definition.key, definition, context),
        )

    def _states(self, actor: Actor, key: str, definition: SettingDefinition, context: _Context) -> SettingStates:
        hidden = StateValue(state=StateKind.NOT_OBSERVABLE)
        not_applicable = StateValue(state=StateKind.NOT_APPLICABLE)
        approved = next(
            (s for s in self._deps.staging.setting_states(actor, key) if s.label == LABEL_LAST_APPROVED), None
        )
        if definition.sensitive:
            desired = hidden
        elif approved is None:
            desired = StateValue(state=StateKind.NOT_SET)
        else:
            desired = StateValue(state=StateKind.KNOWN, value=wire_value(definition, approved.value))
        staged = self._staged(key, definition, context)
        if not is_start_setting(definition):
            return SettingStates(
                desired=desired,
                staged=staged,
                written=not_applicable,
                running=not_applicable,
                adoption=None,
                value_source=None,
            )
        if definition.sensitive:
            return SettingStates(
                desired=hidden, staged=staged, written=hidden, running=hidden, adoption=None, value_source=None
            )
        return SettingStates(
            desired=desired,
            staged=staged,
            written=self._written(key, definition, context),
            running=self._running(key, definition, context),
            adoption=context.summary.settings.get(key),
            value_source=self._value_source(definition, context),
        )

    def _staged(self, key: str, definition: SettingDefinition, context: _Context) -> list[StagedValue]:
        if definition.sensitive:
            return []
        found: list[StagedValue] = []
        for change_set in context.change_sets:
            if change_set.status not in OPEN_STATUSES:
                continue
            for item in change_set.items:
                if item.logical_key == key:
                    value = None if item.kind is ChangeItemKind.RESET else wire_value(definition, item.new_value)
                    found.append(
                        StagedValue(
                            change_set_id=change_set.id, label=change_set.status_label, kind=item.kind, value=value
                        )
                    )
        return found

    @staticmethod
    def _value_source(definition: SettingDefinition, context: _Context) -> ValueSource | None:
        if definition.sensitive or context.stored is None:
            return None
        reading = context.stored.get(definition.key)
        return None if reading is None or reading.state != "known" else reading.value_source

    @staticmethod
    def _written(key: str, definition: SettingDefinition, context: _Context) -> StateValue:
        if context.stored is None:
            return StateValue(state=StateKind.UNKNOWN)
        reading = context.stored.get(key)
        if reading is None or reading.state != "known":
            return StateValue(state=StateKind.UNKNOWN)
        if reading.value_source is ValueSource.NEVER_SET:
            return StateValue(state=StateKind.NOT_SET)
        return StateValue(state=StateKind.KNOWN, value=wire_value(definition, reading.value))

    @staticmethod
    def _running(key: str, definition: SettingDefinition, context: _Context) -> StateValue:
        if context.running_unsupported:
            return StateValue(state=StateKind.NOT_OBSERVABLE)
        if context.running is None:
            return StateValue(state=StateKind.UNKNOWN)
        reading = context.running.get(key)
        if reading is None or reading.state == "unknown":
            return StateValue(state=StateKind.UNKNOWN)
        if reading.state == "not_observable":
            return StateValue(state=StateKind.NOT_OBSERVABLE, covers=reading.covers)
        return StateValue(
            state=StateKind.KNOWN,
            value=wire_value(definition, reading.value),
            observed_at=reading.observed_at,
            covers=reading.covers,
        )


@dataclass(frozen=True)
class _Context:
    summary: AdoptionSummary
    stored: dict[str, StartSettingReading] | None
    running: dict[str, RunningSettingReading] | None
    running_unsupported: bool
    change_sets: list[Any]


def _generation(key: str, record: Record) -> Generation:
    target = GenerationTarget(present=record["present"], value=record["value"], value_source=record["value_source"])
    return Generation(key, int(record["id"]), datetime.fromisoformat(record["written_at"]), target)
