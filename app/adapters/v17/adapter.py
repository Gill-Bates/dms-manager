#!/usr/bin/env python3
#
# app/adapters/v17/adapter.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DmsAdapterV17: the operations the integration gate proved for DMS 17.0.0, over the managed M2b volume.

Mailbox, password, alias and quota target are written into the four managed files through
ManagedVolume (lock file, ledger hash, compare-and-swap); reads parse the same files. Everything
else the contract lists (deployment state and export, DKIM, quota usage, training) has no
handler and answers unsupported; logs, Rspamd and the queue have one only when their source exists. The release
is declared by the operator, not read from DMS (13.5); every configuration operation stays locked
until the version provider confirms the declaration for the supported release.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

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
)
from app.adapters.binding import bind
from app.adapters.contract import (
    SPAM_ACTIONS,
    Acknowledged,
    AddressParams,
    CapabilityState,
    ChangeDetectionResult,
    CreateMailboxParams,
    DeleteAliasParams,
    DetectChangeParams,
    LogLines,
    LogSourceState,
    LogTail,
    NoParams,
    ReadLogsParams,
    ReadLogTailParams,
    ReadStateParams,
    ResetMarker,
    RestoreStartSettingsParams,
    RunningSettingReading,
    ServiceObservation,
    ServiceRole,
    ServiceState,
    SetAliasParams,
    SetPasswordParams,
    SetQuotaParams,
    SpamStatistics,
    StartKeysParams,
    StartSettingReading,
    StartWriteResult,
    VersionResult,
    WriteStartSettingsParams,
    action_counter,
)
from app.adapters.formats import (
    ACCOUNTS_FORMAT,
    QUOTAS_FORMAT,
    REGEXP_FORMAT,
    VIRTUAL_FORMAT,
    AccountEntry,
    ConfigFormatError,
    QuotaEntry,
    RegexAliasEntry,
    VirtualAliasEntry,
)
from app.adapters.formats.base import ConfigFile, Entry, LineFormat, split_targets
from app.adapters.formats.quotas import quota_bytes, quota_text
from app.adapters.v17.definitions import (
    CORE_SERVICES,
    MONITORED_SERVICES,
    PROGRAM_CHECK_PREFIX,
    SERVICE_NAMES,
    SERVICE_PARENT_PROGRAM,
    SERVICE_PROGRAM,
)
from app.adapters.v17.logcursor import CursorStore
from app.adapters.v17.service_probe import OPTIONAL_LISTENERS, ServiceCheck
from app.adapters.v17.sources import V17Sources, junk_count
from app.adapters.v17.start_operations import (
    APPLY_CHANGE_SET,
    START_VARIABLE_BY_KEY,
    StartSettingsOperations,
    start_from_dms,
    start_to_dms,
)
from app.adapters.v17.start_set import FIXED_SERVICE_VARIABLES
from app.adapters.version_declaration import LockState
from app.config.manager import ConfigManagerError
from app.config.volume import ExternalChange, LockTimeoutError, ManagedVolume
from app.schemas.capabilities import Capability
from app.schemas.domain import (
    Alias,
    AliasKind,
    Domain,
    Mailbox,
    Quota,
    SettingScalar,
    SettingValue,
    ValueSource,
    alias_kind_of,
    known_setting,
    unknown_setting,
)
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    default_registry,
)

log = logging.getLogger(__name__)
SUPPORTED_VERSION = "17.0.0"
MANAGED_FILES = (
    ACCOUNTS_FORMAT.file_name,
    VIRTUAL_FORMAT.file_name,
    REGEXP_FORMAT.file_name,
    QUOTAS_FORMAT.file_name,
)
SECRET_FILES = frozenset({ACCOUNTS_FORMAT.file_name})
QUOTAS_FILE = QUOTAS_FORMAT.file_name


def _validate_quotas(text: str) -> None:
    QUOTAS_FORMAT.parse(text)


# DMS 17 creates this file as root when `-f` fails on it, so it is a protected file written in place.
IN_PLACE_FILES: dict[str, Callable[[str], None]] = {QUOTAS_FILE: _validate_quotas}
SHA512_CRYPT = re.compile(r"^\{SHA512-CRYPT\}\$6\$[^\s|]+$", re.ASCII)
_PRESENT = "present"
_ABSENT = "absent"
_FILE_CAPABILITIES = (
    Capability.MAILBOX_MANAGEMENT,
    Capability.CREDENTIAL_CHANGE,
    Capability.ALIAS_MANAGEMENT,
    Capability.QUOTA_TARGET,
    Capability.DOMAIN_LISTING,
    Capability.CONFIG_STATE_READ,
    Capability.CONFIG_CHANGE_DETECTION,
    Capability.START_SETTINGS,
)
# Gate result 17.0.0: no proven way, so the capability is reported unavailable. Reading the queue is set separately.
_UNPROVEN_CAPABILITIES = (
    Capability.QUOTA_USAGE,
    Capability.SPAM_TRAINING,
    Capability.SPAM_RULES,
    Capability.MAIL_QUEUE_WRITE,
    Capability.RSPAMD,
    Capability.SPAM_STATISTICS,
    Capability.LOG_ACCESS,
)

# Gate result 17.0.0 (log-access): DMS can leave mail.log root:root 0640, so the log is checked at runtime.
LOG_ACCESS_REASON = (
    "The file mail.log is not readable for the manager; DMS 17 can leave it root:root 0640 "
    "after a restart and a rotation. The image bootstrap grants read access with a POSIX ACL on the log "
    "directory, which needs a host filesystem with ACL support (not NFS or CIFS); its log names the state."
)
DEPLOYMENT_REASON = "replaced by the start settings applied by the executor"
# Operations without a handler in this adapter; Rspamd statistics, logs and the queue are implemented.
_UNIMPLEMENTED_CAPABILITIES = frozenset(
    {
        Capability.QUOTA_USAGE,
        Capability.SPAM_TRAINING,
        Capability.MAIL_QUEUE_WRITE,
        Capability.RSPAMD,
        Capability.DEPLOYMENT_STATE_READ,
    }
)
_UNSUPPORTED_REASONS = {
    Capability.LOG_ACCESS: LOG_ACCESS_REASON,
    Capability.DEPLOYMENT_STATE_READ: DEPLOYMENT_REASON,
}

NO_CHECK_YET = "No check has run yet"

type ServiceProbe = Callable[[], Mapping[str, ServiceCheck]]
type VersionProvider = Callable[[], VersionResult]


def _service_role(name: str) -> ServiceRole:
    if name in CORE_SERVICES:
        return ServiceRole.CORE
    return ServiceRole.MONITORED if name in MONITORED_SERVICES else ServiceRole.OTHER


def _unavailable(name: str, role: ServiceRole, detail: str) -> ServiceState:
    return ServiceState(
        service=name, state="unknown", role=role, observation=ServiceObservation.UNAVAILABLE, detail=detail
    )


def _scheme_tagged(password_hash: str) -> str:
    """The manager's hasher yields a bare $6$ hash; DMS stores it behind the scheme prefix."""
    return f"{{SHA512-CRYPT}}{password_hash}" if password_hash.startswith("$6$") else password_hash


def _domain_of(address: str) -> str:
    return address.rsplit("@", 1)[1]


def _append[E: Entry](file: ConfigFile[E], entry: E) -> ConfigFile[E]:
    return ConfigFile((*file.items, entry), trailing_newline=True)


def _without[E: Entry](file: ConfigFile[E], keep: Callable[[E], bool]) -> ConfigFile[E]:
    items = tuple(item for item in file.items if not isinstance(item, Entry) or keep(item))
    # DMS skips the last line of a file without a final newline, so a written file always has one.
    return replace(file, items=items, trailing_newline=bool(items))


def _edited[E: Entry](file: ConfigFile[E], match: Callable[[E], bool], new: E) -> ConfigFile[E]:
    """Replace the first matching entry (keeping its comments) or append; further matches are removed."""
    done = False
    items: list[Any] = []
    for item in file.items:
        if isinstance(item, Entry) and match(item):
            if not done:
                items.append(replace(new, comments=item.comments))
                done = True
            continue
        items.append(item)
    updated = replace(file, items=tuple(items), trailing_newline=bool(items))
    return updated if done else _append(updated, new)


LOG_COUNTERS = ("inbound", "outbound")
SERVICE_READ_REUSE_SECONDS = 5.0
_clock: Callable[[], float] = time.monotonic


class DmsAdapterV17:
    """The real adapter for DMS 17.0.0; ``simulated`` is False."""

    simulated = False

    def __init__(
        self,
        volume: ManagedVolume,
        *,
        version: VersionProvider,
        probe: ServiceProbe | None = None,
        allowed_domains: frozenset[str] | None = None,
        sources: V17Sources | None = None,
    ) -> None:
        sources = sources or V17Sources()
        self._checks_guard = threading.Lock()
        self._checks: tuple[float, Mapping[str, ServiceCheck]] | None = None
        self._rspamd = sources.rspamd
        self._logs = sources.logs
        self._queue = sources.queue
        self._volume = volume
        self._start = StartSettingsOperations(volume, running=sources.running)
        self._version = version
        self._probe = probe
        self._profile = sources.profile
        self._allowed_domains = allowed_domains
        self._registry = default_registry()
        self._executor = OperationExecutor(
            self._handlers(),
            availability=lambda capability: self._availability().get(capability, Availability.UNKNOWN),
            simulated=False,
        )
        self._executor.unavailable_reason = _UNSUPPORTED_REASONS.get

    def detect_version(self) -> VersionResult:
        return self._version()

    def refresh_version(self) -> None:
        """Probe DMS now; the capability detection and every Apply call this, a page request never does."""
        refresh = getattr(self._version, "refresh", None)
        if refresh is not None:
            refresh()

    def detect_capabilities(self) -> list[CapabilityObservation]:
        observations = []
        for capability, state in self._availability().items():
            basis = None if state is Availability.UNKNOWN else EvidenceBasis.OBSERVED_BEHAVIOUR
            observations.append(CapabilityObservation(capability=capability, state=state, basis=basis))
        return observations

    def run_operation(self, call: OperationCall) -> OperationResult:
        if call.grant is None:
            return self._executor.run(call)
        token = APPLY_CHANGE_SET.set(call.grant.change_set_id)
        try:
            with self._volume.change_set(call.grant.change_set_id):
                return self._executor.run(call)
        finally:
            APPLY_CHANGE_SET.reset(token)

    def wait_for_writers(self, timeout: float) -> bool:
        return self._executor.wait_for_writers(timeout)

    def version_lock_reason(self) -> str | None:
        """Why writing is locked because of the version declaration; None when it is confirmed."""
        explain = getattr(self._version, "lock_reason", None)
        if explain is not None:
            return explain
        if self._availability()[Capability.VERSION_DETECTION] is Availability.AVAILABLE:
            return None
        return f"the DMS version is not confirmed or not {SUPPORTED_VERSION}"

    def version_lock_state(self) -> str | None:
        """Stable identifier of ``version_lock_reason``; None when the version is confirmed."""
        explain = getattr(self._version, "lock_state", None)
        if explain is not None:
            return str(explain)
        if self._availability()[Capability.VERSION_DETECTION] is Availability.AVAILABLE:
            return None
        return LockState.UNCONFIRMED

    def fingerprint(self) -> str:
        return self._volume.fingerprint()

    def external_changes(self) -> list[ExternalChange]:
        """Managed files changed outside the manager since its last write (read-only)."""
        return self._volume.external_changes()

    def accept_external_changes(self, names: list[str]) -> list[str]:
        """Adopt the content found in the named files as the new baseline after an operator decision."""
        return self._volume.accept_external_changes(names)

    def read_state(self, keys: list[str]) -> dict[str, SettingValue]:
        if not self._version_confirmed():
            return {key: unknown_setting(key) for key in keys}
        files = self._load()
        return {key: self._read_one(key, files) for key in keys}

    def credential_matches(self, address: str, target_hash: str) -> bool | None:
        """Whether the hash in postfix-accounts.cf equals the target; None for an unknown mailbox or a read error."""
        try:
            entries = self._load().accounts.entries
        except TechnicalError:
            return None
        stored = next((e.password_hash for e in entries if e.address == address), None)
        return None if stored is None else stored == _scheme_tagged(target_hash)

    def to_dms(self, key: str, value: object) -> DmsRepr:
        definition, placeholders = self._registry.lookup(key)
        checked = definition.validate_value(value)
        template = definition.key
        start = START_VARIABLE_BY_KEY.get(template)
        if start is not None:
            return start_to_dms(key, start, checked)
        if template == KEY_MAILBOX_EXISTS:
            text = _PRESENT if checked else _ABSENT
            return DmsRepr(target=_FILE[ACCOUNTS_FORMAT], name=placeholders["address"], value=text)
        if template == KEY_MAILBOX_CREDENTIAL:
            tagged = _scheme_tagged(checked) if isinstance(checked, str) else checked
            if not isinstance(tagged, str) or not SHA512_CRYPT.fullmatch(tagged):
                raise NotTranslatableError(key, "only a {SHA512-CRYPT} hash is a proven credential")
            return DmsRepr(target=_FILE[ACCOUNTS_FORMAT], name=placeholders["address"], value=tagged)
        if template == KEY_MAILBOX_QUOTA:
            limit = checked if isinstance(checked, int) and not isinstance(checked, bool) else 0
            return DmsRepr(target=_FILE[QUOTAS_FORMAT], name=placeholders["address"], value=quota_text(limit))
        if template in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
            target_list = list(checked) if isinstance(checked, list) else [str(checked)]
            regex = template == KEY_REGEX_ALIAS_TARGETS
            file = REGEXP_FORMAT if regex else VIRTUAL_FORMAT
            name = placeholders["pattern" if regex else "alias"]
            return DmsRepr(target=_FILE[file], name=name, value=",".join(target_list))
        raise NotTranslatableError(key, "deployment settings are exported for the operator, not written to the volume")

    def from_dms(self, key: str, representation: DmsRepr) -> SettingValue:
        definition, placeholders = self._registry.lookup(key)
        template, text = definition.key, representation.value
        if template in START_VARIABLE_BY_KEY:
            return start_from_dms(key, START_VARIABLE_BY_KEY[template], representation)
        expected = self._location(template, placeholders)
        if expected is None or (representation.target, representation.name) != expected:
            return unknown_setting(key)
        if template == KEY_MAILBOX_QUOTA:
            limit = quota_bytes(text)
            return unknown_setting(key) if limit is None else known_setting(key, limit)
        if template == KEY_MAILBOX_EXISTS and text in {_PRESENT, _ABSENT}:
            return known_setting(key, text == _PRESENT)
        if template in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
            return known_setting(key, list(split_targets(text)))
        return unknown_setting(key)

    def _location(self, template: str, placeholders: Mapping[str, str]) -> tuple[str, str] | None:
        slots = {
            KEY_MAILBOX_QUOTA: (QUOTAS_FORMAT, "address"),
            KEY_MAILBOX_EXISTS: (ACCOUNTS_FORMAT, "address"),
            KEY_MAILBOX_CREDENTIAL: (ACCOUNTS_FORMAT, "address"),
            KEY_ALIAS_TARGETS: (VIRTUAL_FORMAT, "alias"),
            KEY_REGEX_ALIAS_TARGETS: (REGEXP_FORMAT, "pattern"),
        }
        slot = slots.get(template)
        return None if slot is None else (_FILE[slot[0]], placeholders[slot[1]])

    def _availability(self) -> dict[Capability, Availability]:
        confirmed = self._version_confirmed()
        table = dict.fromkeys(Capability, Availability.UNKNOWN)
        table.update(dict.fromkeys(_UNPROVEN_CAPABILITIES, Availability.UNAVAILABLE))
        proven = Availability.AVAILABLE if confirmed else Availability.UNKNOWN
        table.update(dict.fromkeys(_FILE_CAPABILITIES, proven))
        table[Capability.VERSION_DETECTION] = proven
        if self._probe is not None:
            table[Capability.SERVICE_STATUS] = Availability.AVAILABLE
        if self._rspamd is not None:
            table[Capability.SPAM_STATISTICS] = proven
        if self._logs is not None and self._logs.readable():
            table[Capability.LOG_ACCESS] = proven
        # Reading the queue is proven for 17.0.0 only through the configured showq socket; writing never is.
        table[Capability.MAIL_QUEUE_READ] = proven if self._queue is not None else Availability.UNAVAILABLE
        return table

    def _version_confirmed(self) -> bool:
        version = self._version()
        return version.confirmed and version.version == SUPPORTED_VERSION

    def _require_confirmed(self) -> None:
        # The file formats are those of the reviewed release; parsing them under another one proves nothing.
        if not self._version_confirmed():
            reason = self.version_lock_reason() or "DMS version not confirmed; the configuration is not read"
            state = self.version_lock_state() or LockState.UNCONFIRMED
            raise TechnicalError("version_unconfirmed", reason, detail=str(state))

    def _read_logged(self, name: str) -> str:
        """Read one managed file; the log gets its size and a hash prefix, never content."""
        text = self._volume.read(name)
        if log.isEnabledFor(logging.DEBUG):
            digest = hashlib.sha256(text.encode()).hexdigest()[:12]
            log.debug("adapter read config file=%s bytes=%d sha256=%s", name, len(text.encode()), digest)
        return text

    def _load(self) -> _Files:
        self._require_confirmed()
        try:
            return _Files(
                ACCOUNTS_FORMAT.parse(self._read_logged(ACCOUNTS_FORMAT.file_name)),
                VIRTUAL_FORMAT.parse(self._read_logged(VIRTUAL_FORMAT.file_name)),
                REGEXP_FORMAT.parse(self._read_logged(REGEXP_FORMAT.file_name)),
                QUOTAS_FORMAT.parse(self._read_logged(QUOTAS_FORMAT.file_name)),
            )
        except ConfigFormatError as error:
            raise TechnicalError("unexpected_response", str(error)) from error

    def _read_one(self, key: str, files: _Files) -> SettingValue:
        definition, placeholders = self._registry.lookup(key)
        if not definition.readable_actual:
            return unknown_setting(key)
        readers: dict[str, Callable[[], SettingValue]] = {
            KEY_MAILBOX_EXISTS: lambda: known_setting(key, placeholders["address"] in files.addresses()),
            KEY_DOMAIN_EXISTS: lambda: known_setting(key, placeholders["domain"] in files.domains()),
            KEY_MAILBOX_QUOTA: lambda: self._read_quota(key, placeholders["address"], files),
            KEY_ALIAS_TARGETS: lambda: known_setting(key, list(files.alias_targets(placeholders["alias"]))),
            KEY_REGEX_ALIAS_TARGETS: lambda: known_setting(key, list(files.regex_targets(placeholders["pattern"]))),
        }
        reader = readers.get(definition.key)
        return unknown_setting(key) if reader is None else reader()

    def _read_quota(self, key: str, address: str, files: _Files) -> SettingValue:
        if address not in files.addresses():
            return unknown_setting(key)
        representation = DmsRepr(target=_FILE[QUOTAS_FORMAT], name=address, value=files.quota_text(address))
        return self.from_dms(key, representation)

    def _handlers(self) -> dict[str, Handler]:
        return {
            "detect-version": bind(NoParams, lambda _p: self.detect_version()),
            "detect-capabilities": bind(NoParams, self._detect_capabilities),
            "read-service-status": bind(NoParams, self._read_service_status),
            "read-state": bind(ReadStateParams, lambda p: list(self.read_state(p.keys).values())),
            "list-domains": bind(NoParams, lambda _p: [Domain(name=d) for d in sorted(self._load().domains())]),
            "list-mailboxes": bind(NoParams, self._list_mailboxes),
            "list-aliases": bind(NoParams, self._list_aliases),
            "detect-config-change": bind(DetectChangeParams, self._detect_config_change),
            "create-mailbox": bind(CreateMailboxParams, self._create_mailbox),
            "set-mailbox-password": bind(SetPasswordParams, self._set_password),
            "delete-mailbox": bind(AddressParams, self._delete_mailbox),
            "set-alias": bind(SetAliasParams, self._set_alias),
            "delete-alias": bind(DeleteAliasParams, self._delete_alias),
            "set-quota-target": bind(SetQuotaParams, self._set_quota),
            "write-start-settings": bind(WriteStartSettingsParams, self._write_start_settings),
            "restore-start-settings": bind(RestoreStartSettingsParams, self._restore_start_settings),
            "read-start-settings": bind(StartKeysParams, self._read_start_settings),
            "read-running-settings": bind(StartKeysParams, self._read_running_settings),
            **self._source_handlers(),
        }

    def _source_handlers(self) -> dict[str, Handler]:
        handlers: dict[str, Handler] = {}
        if self._rspamd is not None:
            handlers["read-spam-statistics"] = bind(NoParams, lambda _p: self._rspamd.statistics())
        # Registered, but the log capability is never available, so the executor answers before a handler runs.
        handlers["read-logs"] = bind(ReadLogsParams, self._read_logs)
        handlers["read-log-tail"] = bind(ReadLogTailParams, self._read_log_tail)
        if self._queue is not None:
            queue = self._queue
            handlers["list-queue"] = bind(NoParams, lambda _p: queue.reading())
        return handlers

    def prepare_start_write(self, target: Mapping[str, SettingScalar | ResetMarker]) -> WriteStartSettingsParams:
        """Plan the ``write-start-settings`` batch from the stored value files; reads only, writes nothing."""
        self._require_confirmed()
        return self._start.prepare_write(target)

    def _write_start_settings(self, params: WriteStartSettingsParams) -> StartWriteResult:
        self._require_confirmed()
        return self._start.write(params)

    def _restore_start_settings(self, params: RestoreStartSettingsParams) -> StartWriteResult:
        self._require_confirmed()
        return self._start.restore(params)

    def _read_start_settings(self, params: StartKeysParams) -> list[StartSettingReading]:
        self._require_confirmed()
        managed = {r.key: r for r in self._start.read([k for k in params.keys if k not in FIXED_SERVICE_VARIABLES])}
        return [managed[key] if key in managed else self._read_fixed_service(key) for key in params.keys]

    def _read_fixed_service(self, key: str) -> StartSettingReading:
        """A service switch the setup fixes, from the read-only profile reader: no file, no default."""
        variable = FIXED_SERVICE_VARIABLES.get(key)
        if variable is None or self._profile is None:
            error = "setting_not_managed" if variable is None else "unreadable"
            return StartSettingReading(key=key, state="unknown", error=error)
        enabled = self._profile.enabled(variable.name)
        if enabled is None:
            return StartSettingReading(key=key, state="unknown", error="value_file_unavailable")
        return StartSettingReading(key=key, state="known", value=enabled, value_source=ValueSource.PROFILE_FIXED)

    def _read_running_settings(self, params: StartKeysParams) -> list[RunningSettingReading]:
        self._require_confirmed()
        return self._start.running(params.keys)

    def _read_logs(self, params: ReadLogsParams) -> LogLines:
        if self._logs is None:
            raise TechnicalError("interface_unreachable", "no log directory is configured")
        return LogLines(lines=self._logs.read(params.category, params.max_lines))

    def _read_log_tail(self, params: ReadLogTailParams) -> LogTail:
        if self._logs is None:
            return LogTail(source=LogSourceState.MISSING, lines=[], position=None)
        return self._logs.tail(params.category, params.position, params.max_lines)

    def use_cursor_store(self, store: CursorStore) -> None:
        if self._logs is not None:
            self._logs.use_cursor_store(store)

    def read_live_counters(self) -> dict[str, tuple[str, int | None]]:
        """Cumulative counters of the real sources by counter name: (source, value); None when a source failed."""
        readings: dict[str, tuple[str, int | None]] = {}
        if self._rspamd is not None and self._availability()[Capability.SPAM_STATISTICS] is Availability.AVAILABLE:
            try:
                stats: SpamStatistics = self._rspamd.statistics()
                readings["scanned"] = ("rspamd", stats.scanned)
                readings["spam"] = ("rspamd", junk_count(stats))
                # An action Rspamd does not report is unknown, not zero.
                for action in SPAM_ACTIONS:
                    readings[action_counter(action)] = ("rspamd", stats.actions.get(action))
            except TechnicalError:
                readings["scanned"] = readings["spam"] = ("rspamd", None)
                readings.update((action_counter(action), ("rspamd", None)) for action in SPAM_ACTIONS)
        if self._logs is not None and self._availability()[Capability.LOG_ACCESS] is Availability.AVAILABLE:
            try:
                counts = self._logs.counters()
                for name in LOG_COUNTERS:
                    readings[name] = ("log", counts[name])
            except TechnicalError:
                readings.update(dict.fromkeys(LOG_COUNTERS, ("log", None)))
        return readings

    def _detect_capabilities(self, _params: NoParams) -> list[CapabilityState]:
        return [CapabilityState(capability=c, state=s.value) for c, s in self._availability().items()]

    def unsupported_capabilities(self) -> frozenset[Capability]:
        """Capabilities this adapter does not implement. A missing or failing data source is not listed here."""
        return _UNIMPLEMENTED_CAPABILITIES

    def unsupported_reasons(self) -> Mapping[Capability, str]:
        """Why an unimplemented capability has no proven path, for the capabilities that have a stated reason."""
        return _UNSUPPORTED_REASONS

    def unreadable_reasons(self) -> Mapping[Capability, str]:
        """Capabilities whose configured source exists but cannot be read now; an unconfigured source is not listed."""
        if self._logs is not None and not self._logs.readable():
            return {Capability.LOG_ACCESS: LOG_ACCESS_REASON}
        return {}

    def service_status_pending(self) -> bool:
        """The first background service check has not finished; a finished check, even a failed one, is not pending."""
        return bool(getattr(self._probe, "pending", False))

    def _read_service_status(self, _params: NoParams) -> list[ServiceState]:
        checks: Mapping[str, ServiceCheck] | None = None
        failure: str | None = None
        if self._probe is not None:
            try:
                checks = self._cached_checks(self._probe)
            except Exception:  # a stored probe error is reported as unavailable, never as the older success
                log.warning("service probe failed", exc_info=True)
                failure = "The service check could not run"
        return [self._service_state(name, checks, failure) for name in SERVICE_NAMES]

    def _cached_checks(self, probe: ServiceProbe) -> Mapping[str, ServiceCheck]:
        """The probe answer for 5 s, so a polling page spares the executor; a failed read is not kept."""
        with self._checks_guard:
            now = _clock()
            if self._checks is not None and now - self._checks[0] < SERVICE_READ_REUSE_SECONDS:
                return self._checks[1]
            checks = probe()
            programs = [check for name, check in checks.items() if name.startswith(PROGRAM_CHECK_PREFIX)]
            unreadable = not checks or (bool(programs) and all(check.state == "unknown" for check in programs))
            self._checks = None if unreadable else (_clock(), checks)
            return checks

    def _service_state(self, name: str, checks: Mapping[str, ServiceCheck] | None, failure: str | None) -> ServiceState:
        role = _service_role(name)
        parent = SERVICE_PARENT_PROGRAM.get(name)
        if parent is not None and name not in OPTIONAL_LISTENERS:
            detail = f"Not a Supervisord program of its own; it runs inside {parent}"
            return ServiceState(
                service=name, state="unknown", role=role, observation=ServiceObservation.NOT_OBSERVABLE, detail=detail
            )
        program = SERVICE_PROGRAM.get(name)
        if self._probe is None or not (role is ServiceRole.CORE or program is not None or name in OPTIONAL_LISTENERS):
            detail = "The current DMS Manager adapter has no check for this service"
            return ServiceState(
                service=name, state="unknown", role=role, observation=ServiceObservation.NOT_OBSERVABLE, detail=detail
            )
        if checks is None:
            return _unavailable(name, role, failure or NO_CHECK_YET)
        # A network check proves reachability and wins; the Supervisord state covers a service without one.
        check = checks.get(name)
        if check is None and program is not None:
            check = checks.get(PROGRAM_CHECK_PREFIX + program)
        if check is None:
            return _unavailable(name, role, NO_CHECK_YET)
        observation = ServiceObservation.UNAVAILABLE if check.state == "unknown" else ServiceObservation.CHECKED
        return ServiceState(
            service=name,
            state=check.state,
            role=role,
            observation=observation,
            checked_at=check.checked_at,
            detail=check.detail,
        )

    def _list_mailboxes(self, _params: NoParams) -> list[Mailbox]:
        files = self._load()
        return [
            Mailbox(address=address, quota=Quota(limit_bytes=files.quota_limit(address) or None))
            for address in sorted(files.addresses())
        ]

    def _list_aliases(self, _params: NoParams) -> list[Alias]:
        files = self._load()
        local = [e.source for e in files.virtual.entries if "@" not in e.source]
        if local:
            log.warning(
                "%s: %d local alias name(s) without a domain are not managed and not listed: %s",
                VIRTUAL_FORMAT.file_name,
                len(local),
                ", ".join(sorted(local)),
            )
        aliases = [
            Alias(source=e.source, kind=alias_kind_of(e.source), targets=list(e.targets))
            for e in files.virtual.entries
            if "@" in e.source
        ]
        # Raises when the entries of one pattern disagree on their flags.
        for pattern in {e.pattern for e in files.regexp.entries}:
            files.regex_flags(pattern)
        aliases += [
            Alias(source=e.pattern, kind=AliasKind.REGEX, targets=list(e.targets)) for e in files.regexp.entries
        ]
        return sorted(aliases, key=lambda alias: (alias.kind.value, alias.source))

    def _detect_config_change(self, params: DetectChangeParams) -> ChangeDetectionResult:
        return ChangeDetectionResult(changed=params.baseline_fingerprint != self.fingerprint())

    def _create_mailbox(self, params: CreateMailboxParams) -> Acknowledged:
        password_hash = _scheme_tagged(params.password_hash)
        self._check_hash(password_hash)
        if self._allowed_domains is not None and _domain_of(params.address) not in self._allowed_domains:
            raise FunctionalError("domain_not_allowed")
        entry = AccountEntry(params.address, password_hash)

        def add(file: ConfigFile[AccountEntry]) -> ConfigFile[AccountEntry]:
            if any(e.address == params.address for e in file.entries):
                raise FunctionalError("mailbox_exists")
            return _append(file, entry)

        self._edit(ACCOUNTS_FORMAT, add)
        if params.quota_bytes:
            self._write_quota_or_undo(params.address, params.quota_bytes)
        return Acknowledged(applied=True)

    def _write_quota_or_undo(self, address: str, limit: int) -> None:
        try:
            self._edit(QUOTAS_FORMAT, lambda f: self._with_quota(f, address, limit))
        except TechnicalError, FunctionalError:
            # The mailbox must not exist half-configured; when the undo fails too, say so instead of the quota error.
            if not self._remove_mailbox_entry(address):
                message = f"mailbox {address} exists without its quota limit; set the limit or delete the mailbox"
                raise TechnicalError("unexpected_response", message) from None
            raise

    def _with_quota(self, file: ConfigFile[QuotaEntry], address: str, limit: int | None) -> ConfigFile[QuotaEntry]:
        if not limit:
            return _without(file, lambda e: e.address != address)
        return _edited(file, lambda e: e.address == address, QuotaEntry(address, quota_text(limit)))

    def _set_password(self, params: SetPasswordParams) -> Acknowledged:
        password_hash = _scheme_tagged(params.password_hash)
        self._check_hash(password_hash)

        def change(file: ConfigFile[AccountEntry]) -> ConfigFile[AccountEntry]:
            current = next((e for e in file.entries if e.address == params.address), None)
            if current is None:
                raise FunctionalError("mailbox_not_found")
            return _edited(file, lambda e: e.address == params.address, replace(current, password_hash=password_hash))

        self._edit(ACCOUNTS_FORMAT, change)
        return Acknowledged(applied=True)

    def _delete_mailbox(self, params: AddressParams) -> Acknowledged:
        def remove(file: ConfigFile[AccountEntry]) -> ConfigFile[AccountEntry]:
            if not any(e.address == params.address for e in file.entries):
                raise FunctionalError("mailbox_not_found")
            return _without(file, lambda e: e.address != params.address)

        self._edit(ACCOUNTS_FORMAT, remove)
        self._edit(QUOTAS_FORMAT, lambda f: _without(f, lambda e: e.address != params.address))
        return Acknowledged(applied=True)

    def _remove_mailbox_entry(self, address: str) -> bool:
        try:
            self._edit(ACCOUNTS_FORMAT, lambda f: _without(f, lambda e: e.address != address))
        except TechnicalError, FunctionalError:
            return False
        return True

    def _set_alias(self, params: SetAliasParams) -> Acknowledged:
        targets = tuple(params.targets)
        if params.kind is AliasKind.REGEX:
            new = RegexAliasEntry(params.source, self._load().regex_flags(params.source) or "", targets)
            self._edit(REGEXP_FORMAT, lambda f: _edited(f, lambda e: e.pattern == params.source, new))
            return Acknowledged(applied=True)
        if params.kind is AliasKind.ADDRESS and self._load().reaches(list(targets), params.source):
            raise FunctionalError("alias_loop")
        entry = VirtualAliasEntry(params.source, targets)
        self._edit(VIRTUAL_FORMAT, lambda f: _edited(f, lambda e: e.source == params.source, entry))
        return Acknowledged(applied=True)

    def _delete_alias(self, params: DeleteAliasParams) -> Acknowledged:
        if params.kind is AliasKind.REGEX:

            def remove_regex(file: ConfigFile[RegexAliasEntry]) -> ConfigFile[RegexAliasEntry]:
                self._load().regex_flags(params.source)
                if not any(e.pattern == params.source for e in file.entries):
                    raise FunctionalError("alias_not_found")
                return _without(file, lambda e: e.pattern != params.source)

            self._edit(REGEXP_FORMAT, remove_regex)
            return Acknowledged(applied=True)

        def remove(file: ConfigFile[VirtualAliasEntry]) -> ConfigFile[VirtualAliasEntry]:
            if not any(e.source == params.source for e in file.entries):
                raise FunctionalError("alias_not_found")
            return _without(file, lambda e: e.source != params.source)

        self._edit(VIRTUAL_FORMAT, remove)
        return Acknowledged(applied=True)

    def _set_quota(self, params: SetQuotaParams) -> Acknowledged:
        if params.address not in self._load().addresses():
            raise FunctionalError("mailbox_not_found")
        self._edit(QUOTAS_FORMAT, lambda f: self._with_quota(f, params.address, params.limit_bytes))
        return Acknowledged(applied=True)

    def _check_hash(self, password_hash: str) -> None:
        if not SHA512_CRYPT.fullmatch(password_hash):
            message = "the password hash is not a {SHA512-CRYPT} $6$ hash"
            raise TechnicalError("unexpected_response", message)

    def _edit[E: Entry](self, fmt: LineFormat[E], change: Callable[[ConfigFile[E]], ConfigFile[E]]) -> None:
        def render(text: str) -> str:
            return fmt.print(change(fmt.parse(text)))

        try:
            self._volume.update(fmt.file_name, render)
        except ConfigFormatError as error:
            raise TechnicalError("unexpected_response", str(error)) from error
        except LockTimeoutError as error:
            raise TechnicalError("timeout", str(error)) from error
        except ConfigManagerError as error:
            # An external change (ConflictError) leaves the foreign content in place and writes nothing.
            raise TechnicalError("unexpected_response", f"nothing written: {error}") from error


_FILE: dict[LineFormat[Any], str] = {
    ACCOUNTS_FORMAT: f"file:{ACCOUNTS_FORMAT.file_name}",
    VIRTUAL_FORMAT: f"file:{VIRTUAL_FORMAT.file_name}",
    REGEXP_FORMAT: f"file:{REGEXP_FORMAT.file_name}",
    QUOTAS_FORMAT: f"file:{QUOTAS_FORMAT.file_name}",
}


class _Files:
    """The four parsed managed files of one read."""

    def __init__(
        self,
        accounts: ConfigFile[AccountEntry],
        virtual: ConfigFile[VirtualAliasEntry],
        regexp: ConfigFile[RegexAliasEntry],
        quotas: ConfigFile[QuotaEntry],
    ) -> None:
        self.accounts, self.virtual, self.regexp, self.quotas = accounts, virtual, regexp, quotas

    def addresses(self) -> set[str]:
        return {e.address for e in self.accounts.entries}

    def domains(self) -> set[str]:
        found = {_domain_of(address) for address in self.addresses()}
        # A bare local alias name applies to every local domain and names none of its own.
        found |= {_domain_of(e.source) for e in self.virtual.entries if "@" in e.source}
        return found

    def regex_flags(self, pattern: str) -> str | None:
        """The flags of the entry for ``pattern``; None when absent, an error when entries disagree."""
        flags = {e.flags for e in self.regexp.entries if e.pattern == pattern}
        if len(flags) > 1:
            message = f"{REGEXP_FORMAT.file_name}: the pattern {pattern!r} appears with different flags"
            raise TechnicalError("unexpected_response", message)
        return next(iter(flags), None)

    def quota_text(self, address: str) -> str:
        return next((e.quota for e in self.quotas.entries if e.address == address), "0")

    def quota_limit(self, address: str) -> int:
        return quota_bytes(self.quota_text(address)) or 0

    def alias_targets(self, source: str) -> tuple[str, ...]:
        return next((e.targets for e in self.virtual.entries if e.source == source), ())

    def regex_targets(self, pattern: str) -> tuple[str, ...]:
        return next((e.targets for e in self.regexp.entries if e.pattern == pattern), ())

    def reaches(self, targets: list[str], source: str) -> bool:
        # Follows exact address and catch-all sources only; regex aliases are matched by the server.
        pending, seen = list(targets), set()
        while pending:
            node = pending.pop()
            if node == source:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(self.alias_targets(node))
        return False
