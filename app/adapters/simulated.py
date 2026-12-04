#!/usr/bin/env python3
#
# app/adapters/simulated.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""SimulatedDmsAdapter: an in-memory DMS_Configuration_State for tests and the prototype (Requirement 8.6, 33).

Nothing here talks to a DMS. Every result carries the simulation mark (47.8). The variable names follow
the DMS-17 starting proposal of the requirements and are not verified against a DMS version; the
Capability_Matrix is the place that records what is proven. Configuration operations change this
in-memory state only and require an Apply grant (11.9); the grant's origin is not verified here.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import (
    Availability,
    CapabilityObservation,
    DmsRepr,
    EvidenceBasis,
    FunctionalError,
    Handler,
    NotTranslatableError,
    OperationCall,
    OperationExecutor,
    OperationResult,
    TechnicalError,
    default_timeout,
)
from app.adapters.binding import bind
from app.adapters.contract import (
    OPERATION_EXPORT_DEPLOYMENT,
    Acknowledged,
    AddressParams,
    CapabilityState,
    ChangeDetectionResult,
    CreateMailboxParams,
    DeleteAliasParams,
    DetectChangeParams,
    DomainParams,
    ExportBundle,
    ExportDeploymentParams,
    LogLines,
    LogSourceState,
    LogTail,
    NoParams,
    Params,
    QueueReading,
    QueueReadingState,
    QueueUnknownReason,
    ReadLogsParams,
    ReadLogTailParams,
    ReadStateParams,
    ResetMarker,
    RestoreStartSettingsParams,
    ServiceObservation,
    ServiceRole,
    ServiceState,
    SetAliasParams,
    SetPasswordParams,
    SetQuotaParams,
    SpamStatistics,
    StartKeysParams,
    VersionResult,
    WriteStartSettingsParams,
)
from app.adapters.formats.quotas import quota_bytes, quota_text
from app.adapters.simulated_start import SimulatedStartSettings, default_running_values
from app.adapters.v17.definitions import (
    CORE_SERVICES,
    MONITORED_SERVICES,
    SERVICE_ENV,
    SERVICE_NAMES,
    STARTING_PROPOSAL_ENV,
)
from app.adapters.v17.start_operations import START_TARGET, START_VARIABLE_BY_KEY
from app.adapters.v17.start_set import FIXED_SERVICE_VARIABLES, MANAGED_START_VARIABLES, StartValueError, StartVariable
from app.schemas.capabilities import Capability
from app.schemas.domain import (
    Alias,
    AliasKind,
    DkimState,
    DkimStatus,
    Domain,
    Mailbox,
    Quota,
    SettingScalar,
    SettingValue,
    alias_kind_of,
    known_setting,
    unknown_setting,
)
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    ApplyClass,
    SettingsRegistry,
    SettingValueError,
    default_registry,
)

SOURCE = "simulated"
TARGET_ENV = "env"
TARGET_ACCOUNTS = "file:postfix-accounts.cf"
TARGET_QUOTAS = "file:dovecot-quotas.cf"
TARGET_VIRTUAL = "file:postfix-virtual.cf"
TARGET_REGEXP = "file:postfix-regexp.cf"
# The service switches the wizard writes at setup; the fixed ones and the two changeable ones.
_WIZARD_SERVICE_FILES = {
    name: STARTING_PROPOSAL_ENV[name]
    for name in (
        *(v.name for v in FIXED_SERVICE_VARIABLES.values()),
        *(n for n, v in MANAGED_START_VARIABLES.items() if v.logical_key.startswith("services.")),
    )
}
_PRESENT = "present"
_ABSENT = "absent"
_SERVICE_KEY = re.compile(r"^services\.([a-z0-9_]+)\.enabled$")

_DEFAULT_AVAILABLE = (
    Capability.SERVICE_STATUS,
    Capability.SERVICE_PROFILE,
    Capability.MAILBOX_MANAGEMENT,
    Capability.CREDENTIAL_CHANGE,
    Capability.ALIAS_MANAGEMENT,
    Capability.QUOTA_TARGET,
    Capability.DOMAIN_LISTING,
    Capability.RSPAMD,
    Capability.SPAM_STATISTICS,
    Capability.LOG_ACCESS,
    Capability.CONFIG_STATE_READ,
    Capability.CONFIG_CHANGE_DETECTION,
    Capability.DEPLOYMENT_EXPORT,
    Capability.DEPLOYMENT_STATE_READ,
    Capability.MAIL_QUEUE_READ,
    Capability.START_SETTINGS,
)
_DEFAULT_UNAVAILABLE = (
    Capability.QUOTA_USAGE,
    Capability.SPAM_TRAINING,
    Capability.MAIL_QUEUE_WRITE,
)


class CounterQueryError(RuntimeError):
    """The simulated counter query failed (a simulated interface failure)."""


class CounterSnapshot(BaseModel):
    """Cumulative simulated counters; the source is always ``simulated`` (Requirement 51)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scanned: int
    spam: int
    inbound: int
    outbound: int
    source: str = SOURCE


@dataclass
class SimulatedState:
    """The in-memory DMS_Configuration_State; tests may change it to simulate an external writer."""

    env: dict[str, str] = field(default_factory=lambda: dict(STARTING_PROPOSAL_ENV))
    running_env: dict[str, str] = field(default_factory=lambda: dict(STARTING_PROPOSAL_ENV))
    operational: dict[str, str] = field(default_factory=dict)
    # One value file text per start variable name, as the manager stored it; a missing name has no file.
    start_values: dict[str, str] = field(default_factory=lambda: dict(_WIZARD_SERVICE_FILES))
    # What the running mail server reports per start setting, and since when it runs.
    running: dict[str, SettingScalar] = field(default_factory=default_running_values)
    running_started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # When the simulated service states were checked; None means now (the browser suite sets it to age them).
    service_checked_at: datetime | None = None
    mailboxes: dict[str, dict[str, Any]] = field(default_factory=dict)
    aliases: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    logs: dict[str, list[str]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=lambda: {"scanned": 0, "spam": 0, "inbound": 0, "outbound": 0})
    exports: int = 0
    # Simulated queue counts (total, deferred, active, hold); None simulates an unreadable queue.
    queue: tuple[int, int, int, int] | None = (0, 0, 0, 0)
    # Age of the simulated queue measurement; the browser suite uses it to show an outdated reading.
    queue_age_seconds: int = 0

    def configuration(self) -> dict[str, Any]:
        """Everything a Configuration operation or an external writer can change."""
        return {
            "env": dict(sorted(self.env.items())),
            "mailboxes": {address: dict(entry) for address, entry in sorted(self.mailboxes.items())},
            "aliases": {f"{kind}|{source}": list(targets) for (kind, source), targets in sorted(self.aliases.items())},
        }

    def snapshot(self) -> dict[str, Any]:
        """A deep copy of the whole state, to compare before and after (Property 3)."""
        return copy.deepcopy(
            {
                "configuration": self.configuration(),
                "running_env": self.running_env,
                "operational": self.operational,
                "start_values": self.start_values,
                "running": self.running,
                "running_started_at": self.running_started_at,
                "service_checked_at": self.service_checked_at,
                "logs": self.logs,
                "counters": self.counters,
                "exports": self.exports,
                "queue": self.queue,
                "queue_age_seconds": self.queue_age_seconds,
            }
        )

    def fingerprint(self) -> str:
        text = json.dumps(self.configuration(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()


def _as_int(value: SettingScalar) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _as_list(value: SettingScalar) -> list[str]:
    return list(value) if isinstance(value, list) else [str(value)]


def _env(variable: str, value: SettingScalar) -> DmsRepr:
    return DmsRepr(target=TARGET_ENV, name=variable, value="1" if value else "0")


_ENCODERS: dict[str, Callable[[dict[str, str], SettingScalar], DmsRepr]] = {
    KEY_MAILBOX_QUOTA: lambda ph, v: DmsRepr(target=TARGET_QUOTAS, name=ph["address"], value=quota_text(_as_int(v))),
    KEY_MAILBOX_EXISTS: lambda ph, v: DmsRepr(
        target=TARGET_ACCOUNTS, name=ph["address"], value=_PRESENT if v else _ABSENT
    ),
    KEY_MAILBOX_CREDENTIAL: lambda ph, v: DmsRepr(target=TARGET_ACCOUNTS, name=ph["address"], value=str(v)),
    KEY_ALIAS_TARGETS: lambda ph, v: DmsRepr(target=TARGET_VIRTUAL, name=ph["alias"], value=" ".join(_as_list(v))),
    KEY_REGEX_ALIAS_TARGETS: lambda ph, v: DmsRepr(
        target=TARGET_REGEXP, name=ph["pattern"], value=" ".join(_as_list(v))
    ),
}


_FILE_SLOTS = {
    KEY_MAILBOX_QUOTA: (TARGET_QUOTAS, "address"),
    KEY_MAILBOX_EXISTS: (TARGET_ACCOUNTS, "address"),
    KEY_ALIAS_TARGETS: (TARGET_VIRTUAL, "alias"),
    KEY_REGEX_ALIAS_TARGETS: (TARGET_REGEXP, "pattern"),
}


def _env_variable(key: str) -> str | None:
    """The DMS environment variable that carries a setting; None for a setting stored in a file."""
    service = _SERVICE_KEY.fullmatch(key)
    if service and service.group(1) in SERVICE_ENV:
        return SERVICE_ENV[service.group(1)]
    return None


def _location(key: str, template: str, placeholders: Mapping[str, str]) -> tuple[str, str] | None:
    """The (target, name) at which a key's representation lives; None when it has none."""
    variable = _env_variable(key)
    if variable is not None:
        return TARGET_ENV, variable
    slot = _FILE_SLOTS.get(template)
    return None if slot is None else (slot[0], placeholders[slot[1]])


@dataclass(frozen=True)
class SimulationOptions:
    """Switches of the simulation; the defaults are the honest ones (version unconfirmed)."""

    simulated_version: str | None = None
    capabilities: Mapping[Capability, Availability] | None = None
    allowed_domains: frozenset[str] | None = None
    timeout_for: Callable[..., float] | None = None


class SimulatedDmsAdapter:
    """In-memory DMS_Adapter; ``simulated`` is True and marks every result."""

    simulated = True

    def __init__(
        self,
        state: SimulatedState | None = None,
        options: SimulationOptions | None = None,
        *,
        registry: SettingsRegistry | None = None,
    ) -> None:
        options = options or SimulationOptions()
        self.state = state or SimulatedState()
        self._registry = registry or default_registry()
        self._simulated_version = options.simulated_version
        self._allowed_domains = options.allowed_domains
        self._query_failure = False
        self._lock = threading.RLock()
        self.start = SimulatedStartSettings(self.state, self._lock)
        self.executed: list[str] = []
        self._capabilities = self._initial_capabilities(options.capabilities)
        self._executor = OperationExecutor(
            self._handlers(),
            availability=lambda capability: self._capabilities.get(capability, Availability.UNKNOWN),
            simulated=True,
            timeout_for=options.timeout_for or default_timeout,
        )

    def _initial_capabilities(
        self, override: Mapping[Capability, Availability] | None
    ) -> dict[Capability, Availability]:
        table = dict.fromkeys(Capability, Availability.UNKNOWN)
        table.update(dict.fromkeys(_DEFAULT_AVAILABLE, Availability.AVAILABLE))
        table.update(dict.fromkeys(_DEFAULT_UNAVAILABLE, Availability.UNAVAILABLE))
        if self._simulated_version is not None:
            table[Capability.VERSION_DETECTION] = Availability.AVAILABLE
        table.update(override or {})
        return table

    def detect_version(self) -> VersionResult:
        """Unconfirmed unless a simulated version was configured; the simulation never guesses one."""
        if self._simulated_version is None:
            return VersionResult(version=None, confirmed=False)
        return VersionResult(version=self._simulated_version, confirmed=True)

    def detect_capabilities(self) -> list[CapabilityObservation]:
        """The configured table; entries without a verdict stay unknown and carry no basis."""
        observations = []
        for capability in Capability:
            state = self._capabilities[capability]
            basis = None if state is Availability.UNKNOWN else EvidenceBasis.STATUS_QUERY
            observations.append(CapabilityObservation(capability=capability, state=state, basis=basis))
        return observations

    def read_state(self, keys: list[str]) -> dict[str, SettingValue]:
        with self._lock:
            return {key: self._read_one(key) for key in keys}

    def to_dms(self, key: str, value: object) -> DmsRepr:
        definition, placeholders = self._registry.lookup(key)
        checked = definition.validate_value(value)
        start = START_VARIABLE_BY_KEY.get(definition.key)
        if start is not None:
            try:
                return DmsRepr(target=START_TARGET, name=start.name, value=start.render(checked))
            except StartValueError as error:
                raise SettingValueError(key, str(error)) from error
        variable = _env_variable(key)
        if variable is not None:
            return _env(variable, checked)
        encoder = _ENCODERS.get(definition.key)
        if encoder is None:
            raise NotTranslatableError(key, "no native representation is proven or simulated")
        return encoder(placeholders, checked)

    def from_dms(self, key: str, representation: DmsRepr) -> SettingValue:
        definition, placeholders = self._registry.lookup(key)
        start = START_VARIABLE_BY_KEY.get(definition.key)
        if start is not None:
            return self._from_start(key, start, representation)
        return self._from_native(key, definition.key, placeholders, representation)

    @staticmethod
    def _from_native(key: str, template: str, placeholders: Mapping[str, str], representation: DmsRepr) -> SettingValue:
        text = representation.value
        if (representation.target, representation.name) != _location(key, template, placeholders):
            return unknown_setting(key)
        if representation.target == TARGET_ENV:
            return known_setting(key, text == "1") if text in {"0", "1"} else unknown_setting(key)
        if template == KEY_MAILBOX_QUOTA:
            limit = quota_bytes(text)
            return unknown_setting(key) if limit is None else known_setting(key, limit)
        if template == KEY_MAILBOX_EXISTS and text in {_PRESENT, _ABSENT}:
            return known_setting(key, text == _PRESENT)
        if template in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
            return known_setting(key, text.split(" ") if text else [])
        return unknown_setting(key)

    @staticmethod
    def _from_start(key: str, start: StartVariable, representation: DmsRepr) -> SettingValue:
        if (representation.target, representation.name) != (START_TARGET, start.name):
            return unknown_setting(key)
        try:
            return known_setting(key, start.parse(representation.value))
        except StartValueError:
            return unknown_setting(key)

    def run_operation(self, call: OperationCall) -> OperationResult:
        return self._executor.run(call)

    def wait_for_writers(self, timeout: float) -> bool:
        return self._executor.wait_for_writers(timeout)

    def set_capability(self, capability: Capability, availability: Availability) -> None:
        self._capabilities[capability] = availability

    def fingerprint(self) -> str:
        with self._lock:
            return self.state.fingerprint()

    def credential_matches(self, address: str, target_hash: str) -> bool | None:
        """Simulation only: whether the stored hash equals the target; None for an unknown mailbox.

        Real adapters have no such read (a password hash is write-only); they prove a credential by behaviour.
        """
        with self._lock:
            entry = self.state.mailboxes.get(address)
            return None if entry is None else entry["password_hash"] == target_hash

    def simulate_recreate(self) -> None:
        """The container was recreated: the declared environment becomes the running one."""
        with self._lock:
            self.state.running_env = dict(self.state.env)
            self.state.operational = {
                name: ("active" if self.state.running_env.get(variable) == "1" else "inactive")
                for name, variable in SERVICE_ENV.items()
                if variable in self.state.running_env
            }

    def prepare_start_write(self, target: Mapping[str, SettingScalar | ResetMarker]) -> WriteStartSettingsParams:
        """Plan the ``write-start-settings`` batch from the stored value files; reads only, writes nothing."""
        return self.start.prepare_write(target)

    def recreate(self) -> None:
        """The mail server container was recreated: the stored start values become the running ones."""
        self.start.recreate()

    def restart(self) -> None:
        """The mail server restarted without a recreate: the running start values stay as they were."""
        self.start.restart()

    def advance_counters(self, *, scanned: int = 0, spam: int = 0, inbound: int = 0, outbound: int = 0) -> None:
        with self._lock:
            for name, amount in {"scanned": scanned, "spam": spam, "inbound": inbound, "outbound": outbound}.items():
                self.state.counters[name] += amount

    def reset_counters(self) -> None:
        """Simulate a counter reset (the filter restarted); the sampler must show a measurement gap."""
        with self._lock:
            self.state.counters = dict.fromkeys(self.state.counters, 0)

    def fail_counter_queries(self, *, failing: bool = True) -> None:
        self._query_failure = failing

    def read_counters(self) -> CounterSnapshot:
        """Cumulative counters for the time-series sampler, source ``simulated``."""
        if self._query_failure:
            message = "simulated counter query failure"
            raise CounterQueryError(message)
        with self._lock:
            return CounterSnapshot(**self.state.counters)

    def append_log(self, category: str, line: str) -> None:
        with self._lock:
            self.state.logs.setdefault(category, []).append(line)

    def _read_one(self, key: str) -> SettingValue:
        definition, placeholders = self._registry.lookup(key)
        if not definition.readable_actual:
            return unknown_setting(key)
        reader = self._readers().get(definition.key)
        if reader is not None:
            return reader(key, placeholders)
        return unknown_setting(key)

    def _readers(self) -> dict[str, Callable[[str, dict[str, str]], SettingValue]]:
        return {
            KEY_MAILBOX_EXISTS: lambda key, ph: known_setting(key, ph["address"] in self.state.mailboxes),
            KEY_MAILBOX_QUOTA: self._read_quota,
            KEY_ALIAS_TARGETS: lambda key, ph: known_setting(
                key, list(self.state.aliases.get((alias_kind_of(ph["alias"]).value, ph["alias"]), []))
            ),
            KEY_REGEX_ALIAS_TARGETS: lambda key, ph: known_setting(
                key, list(self.state.aliases.get((AliasKind.REGEX.value, ph["pattern"]), []))
            ),
        }

    def _read_quota(self, key: str, placeholders: dict[str, str]) -> SettingValue:
        entry = self.state.mailboxes.get(placeholders["address"])
        if entry is None:
            return unknown_setting(key)
        text = quota_text(entry["quota_bytes"] or 0)
        return self.from_dms(key, DmsRepr(target=TARGET_QUOTAS, name=placeholders["address"], value=text))

    def _handlers(self) -> dict[str, Handler]:
        return {name: self._recorded(name, handler) for name, handler in self._raw_handlers().items()}

    def _recorded(self, name: str, handler: Handler) -> Handler:
        def run(params: Params) -> Any:
            with self._lock:
                self.executed.append(name)
            return handler(params)

        return run

    def _raw_handlers(self) -> dict[str, Handler]:
        return {
            "detect-version": bind(NoParams, lambda _p: self.detect_version()),
            "detect-capabilities": bind(NoParams, self._detect_capabilities),
            "read-service-status": bind(NoParams, self._read_service_status),
            "read-state": bind(ReadStateParams, self._read_state_operation),
            "list-domains": bind(NoParams, self._list_domains),
            "list-mailboxes": bind(NoParams, self._list_mailboxes),
            "list-aliases": bind(NoParams, self._list_aliases),
            "detect-config-change": bind(DetectChangeParams, self._detect_config_change),
            "read-dkim-status": bind(DomainParams, self._read_dkim_status),
            "read-spam-statistics": bind(NoParams, self._read_spam_statistics),
            "read-logs": bind(ReadLogsParams, self._read_logs),
            "read-log-tail": bind(ReadLogTailParams, self._read_log_tail),
            "list-queue": bind(NoParams, self._list_queue),
            "read-deployment-state": bind(NoParams, self._read_deployment_state),
            "create-mailbox": bind(CreateMailboxParams, self._create_mailbox),
            "set-mailbox-password": bind(SetPasswordParams, self._set_password),
            "delete-mailbox": bind(AddressParams, self._delete_mailbox),
            "set-alias": bind(SetAliasParams, self._set_alias),
            "delete-alias": bind(DeleteAliasParams, self._delete_alias),
            "set-quota-target": bind(SetQuotaParams, self._set_quota),
            OPERATION_EXPORT_DEPLOYMENT: bind(ExportDeploymentParams, self._export_deployment),
            "write-start-settings": bind(WriteStartSettingsParams, self.start.write),
            "restore-start-settings": bind(RestoreStartSettingsParams, self.start.restore),
            "read-start-settings": bind(StartKeysParams, lambda p: self.start.read(p.keys)),
            "read-running-settings": bind(StartKeysParams, lambda p: self.start.running(p.keys)),
        }

    def _list_queue(self, _params: NoParams) -> QueueReading:
        with self._lock:
            counts = self.state.queue
        if counts is None:
            return QueueReading(
                state=QueueReadingState.UNKNOWN,
                reason=QueueUnknownReason.UNREACHABLE,
                measured_at=None,
                total=None,
                deferred=None,
                active=None,
                hold=None,
            )
        total, deferred, active, hold = counts
        measured_at = datetime.now(UTC) - timedelta(seconds=self.state.queue_age_seconds)
        return QueueReading(
            state=QueueReadingState.ZERO if total == 0 else QueueReadingState.KNOWN,
            reason=None,
            measured_at=measured_at,
            total=total,
            deferred=deferred,
            active=active,
            hold=hold,
        )

    def _detect_capabilities(self, _params: NoParams) -> list[CapabilityState]:
        return [CapabilityState(capability=c, state=state.value) for c, state in self._capabilities.items()]

    def unsupported_capabilities(self) -> frozenset[Capability]:
        return frozenset()

    def _read_service_status(self, _params: NoParams) -> list[ServiceState]:
        with self._lock:
            checked_at = self.state.service_checked_at or datetime.now(UTC)
            states = []
            for name in SERVICE_NAMES:
                variable = SERVICE_ENV.get(name)
                disabled = variable is not None and self.state.running_env.get(variable) == "0"
                role = (
                    ServiceRole.CORE
                    if name in CORE_SERVICES
                    else ServiceRole.MONITORED
                    if name in MONITORED_SERVICES
                    else ServiceRole.OTHER
                )
                state = self.state.operational.get(name, "unknown")
                observation = ServiceObservation.DISABLED if disabled else None
                stamp = None if state == "unknown" else checked_at
                states.append(
                    ServiceState(service=name, state=state, role=role, observation=observation, checked_at=stamp)
                )
            return states

    def _read_state_operation(self, params: ReadStateParams) -> list[SettingValue]:
        return list(self.read_state(params.keys).values())

    def _list_domains(self, _params: NoParams) -> list[Domain]:
        with self._lock:
            domains = {address.rsplit("@", 1)[1] for address in self.state.mailboxes}
            domains |= {source.rsplit("@", 1)[1] for (kind, source) in self.state.aliases if kind != "regex"}
        return [Domain(name=name) for name in sorted(domains)]

    def _list_mailboxes(self, _params: NoParams) -> list[Mailbox]:
        with self._lock:
            return [
                Mailbox(address=address, quota=Quota(limit_bytes=entry["quota_bytes"]))
                for address, entry in sorted(self.state.mailboxes.items())
            ]

    def _list_aliases(self, _params: NoParams) -> list[Alias]:
        with self._lock:
            return [
                Alias(source=source, kind=AliasKind(kind), targets=list(targets))
                for (kind, source), targets in sorted(self.state.aliases.items())
            ]

    def _detect_config_change(self, params: DetectChangeParams) -> ChangeDetectionResult:
        return ChangeDetectionResult(changed=params.baseline_fingerprint != self.fingerprint())

    def _read_dkim_status(self, params: DomainParams) -> DkimStatus:
        return DkimStatus(domain=params.domain, state=DkimState.UNKNOWN)

    def _read_spam_statistics(self, _params: NoParams) -> SpamStatistics:
        try:
            counters = self.read_counters()
        except CounterQueryError as error:
            raise TechnicalError("interface_unreachable", str(error)) from error
        return SpamStatistics(scanned=counters.scanned, actions={"spam": counters.spam})

    def _read_logs(self, params: ReadLogsParams) -> LogLines:
        with self._lock:
            return LogLines(lines=list(self.state.logs.get(params.category, []))[-params.max_lines :])

    def _read_log_tail(self, params: ReadLogTailParams) -> LogTail:
        with self._lock:
            lines = list(self.state.logs.get(params.category, []))
        start = int(params.position) if params.position and params.position.isdecimal() else None
        if start is None:
            return LogTail(source=LogSourceState.READABLE, lines=[], position=str(len(lines)))
        if start > len(lines):
            return LogTail(
                source=LogSourceState.READABLE,
                lines=lines[-params.max_lines :],
                position=str(len(lines)),
                restarted=True,
            )
        fresh = lines[start:]
        return LogTail(
            source=LogSourceState.READABLE,
            lines=fresh[-params.max_lines :],
            position=str(len(lines)),
            gap=len(fresh) > params.max_lines,
        )

    def _read_deployment_state(self, _params: NoParams) -> list[SettingValue]:
        keys = {f"services.{service}.enabled": variable for service, variable in SERVICE_ENV.items()}
        with self._lock:
            values = [self._running_value(key, variable) for key, variable in keys.items()]
        values.append(unknown_setting("dkim.signing.engine"))
        return values

    def _running_value(self, key: str, variable: str) -> SettingValue:
        running = self.state.running_env.get(variable)
        if running is None:
            return unknown_setting(key)
        return self.from_dms(key, DmsRepr(target=TARGET_ENV, name=variable, value=running))

    def _create_mailbox(self, params: CreateMailboxParams) -> Acknowledged:
        with self._lock:
            domain = params.address.rsplit("@", 1)[1]
            if self._allowed_domains is not None and domain not in self._allowed_domains:
                raise FunctionalError("domain_not_allowed")
            if params.address in self.state.mailboxes:
                raise FunctionalError("mailbox_exists")
            quota = params.quota_bytes or None
            self.state.mailboxes[params.address] = {"password_hash": params.password_hash, "quota_bytes": quota}
        return Acknowledged(applied=True)

    def _set_password(self, params: SetPasswordParams) -> Acknowledged:
        with self._lock:
            entry = self._mailbox(params.address)
            entry["password_hash"] = params.password_hash
        return Acknowledged(applied=True)

    def _delete_mailbox(self, params: AddressParams) -> Acknowledged:
        with self._lock:
            self._mailbox(params.address)
            del self.state.mailboxes[params.address]
        return Acknowledged(applied=True)

    def _set_alias(self, params: SetAliasParams) -> Acknowledged:
        with self._lock:
            if params.kind is AliasKind.ADDRESS and self._reaches(params.targets, params.source):
                raise FunctionalError("alias_loop")
            self.state.aliases[(params.kind.value, params.source)] = list(params.targets)
        return Acknowledged(applied=True)

    def _reaches(self, targets: list[str], source: str) -> bool:
        # Follows exact address and catch-all sources only; regex aliases are matched by the server, not chained here.
        pending, seen = list(targets), set()
        while pending:
            node = pending.pop()
            if node == source:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(self.state.aliases.get((alias_kind_of(node).value, node), []))
        return False

    def _delete_alias(self, params: DeleteAliasParams) -> Acknowledged:
        with self._lock:
            if (params.kind.value, params.source) not in self.state.aliases:
                raise FunctionalError("alias_not_found")
            del self.state.aliases[(params.kind.value, params.source)]
        return Acknowledged(applied=True)

    def _set_quota(self, params: SetQuotaParams) -> Acknowledged:
        with self._lock:
            self._mailbox(params.address)["quota_bytes"] = params.limit_bytes or None
        return Acknowledged(applied=True)

    def _export_deployment(self, params: ExportDeploymentParams) -> ExportBundle:
        with self._lock:
            planned: dict[str, str] = {}
            effective = self._declared_values()
            for key, value in params.settings.items():
                definition = self._known_recreate_setting(key)
                try:
                    representation = self.to_dms(key, definition.validate_value(value))
                except NotTranslatableError as error:
                    raise FunctionalError("setting_not_managed", str(error)) from error
                planned[representation.name] = representation.value
                effective[key] = value
            if self._registry.check_dependencies(effective):
                raise FunctionalError("dependency_violated")
            self.state.env.update(planned)
            self.state.exports += 1
            return ExportBundle(reference=f"simulated-export-{self.state.exports}")

    def _mailbox(self, address: str) -> dict[str, Any]:
        entry = self.state.mailboxes.get(address)
        if entry is None:
            raise FunctionalError("mailbox_not_found")
        return entry

    def _known_recreate_setting(self, key: str) -> Any:
        try:
            definition, _ = self._registry.lookup(key)
        except KeyError as error:
            raise FunctionalError("setting_not_managed", "setting is not in the Settings_Registry") from error
        if definition.apply_class is not ApplyClass.CONTAINER_RECREATE:
            raise FunctionalError("setting_not_managed", "setting does not need a container recreate")
        return definition

    def _declared_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for service, variable in SERVICE_ENV.items():
            text = self.state.env.get(variable)
            if text in {"0", "1"}:
                values[f"services.{service}.enabled"] = text == "1"
        return values
