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

import re
import socket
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
    Acknowledged,
    AddressParams,
    CapabilityState,
    ChangeDetectionResult,
    CreateMailboxParams,
    DeleteAliasParams,
    DetectChangeParams,
    LogLines,
    NoParams,
    ReadLogsParams,
    ReadStateParams,
    ServiceState,
    SetAliasParams,
    SetPasswordParams,
    SetQuotaParams,
    SpamStatistics,
    VersionResult,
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
from app.adapters.formats.base import ConfigFile, Entry, LineFormat
from app.adapters.formats.quotas import quota_bytes, quota_text
from app.adapters.v17.definitions import SERVICE_ENV
from app.adapters.v17.logcursor import CursorStore
from app.adapters.v17.sources import V17Sources, junk_count
from app.config.manager import ConfigManagerError
from app.config.volume import ExternalChange, LockTimeoutError, ManagedVolume
from app.schemas.capabilities import Capability
from app.schemas.domain import (
    Alias,
    AliasKind,
    Domain,
    Mailbox,
    ObservationState,
    Quota,
    SettingScalar,
    SettingValue,
    alias_kind_of,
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
IMAP_PORT = 143
SHA512_CRYPT = re.compile(r"^\{SHA512-CRYPT\}\$6\$[^\s|]+$", re.ASCII)
_NO_EXPLANATION: Any = object()
_PRESENT = "present"
_ABSENT = "absent"
_TARGET_SPLIT = re.compile(r"[ ,]+")
_FILE_CAPABILITIES = (
    Capability.MAILBOX_MANAGEMENT,
    Capability.CREDENTIAL_CHANGE,
    Capability.ALIAS_MANAGEMENT,
    Capability.QUOTA_TARGET,
    Capability.DOMAIN_LISTING,
    Capability.CONFIG_STATE_READ,
    Capability.CONFIG_CHANGE_DETECTION,
)
# Gate result 17.0.0: no proven way, so the capability is reported unavailable. Reading the queue is set separately.
_UNPROVEN_CAPABILITIES = (
    Capability.QUOTA_USAGE,
    Capability.SPAM_TRAINING,
    Capability.MAIL_QUEUE_WRITE,
    Capability.RSPAMD,
    Capability.SPAM_STATISTICS,
    Capability.LOG_ACCESS,
)

type ServiceProbe = Callable[[], Mapping[str, str]]
type VersionProvider = Callable[[], VersionResult]


class TcpServiceProbe:
    """Services seen through a TCP connect; an unanswered port stays unknown, never inactive."""

    def __init__(self, host: str, *, timeout: float = 3.0) -> None:
        self._host = host
        self._timeout = timeout

    def __call__(self) -> Mapping[str, str]:
        try:
            with socket.create_connection((self._host, IMAP_PORT), timeout=self._timeout):
                return {"imap": "active"}
        except OSError:
            return {}


def _scheme_tagged(password_hash: str) -> str:
    """The manager's hasher yields a bare $6$ hash; DMS stores it behind the scheme prefix."""
    return f"{{SHA512-CRYPT}}{password_hash}" if password_hash.startswith("$6$") else password_hash


def _known(key: str, value: SettingScalar) -> SettingValue:
    return SettingValue(key=key, state=ObservationState.KNOWN, value=value)


def _unknown(key: str) -> SettingValue:
    return SettingValue(key=key, state=ObservationState.UNKNOWN)


def _targets(text: str) -> list[str]:
    return [target for target in _TARGET_SPLIT.split(text) if target]


def _domain_of(address: str) -> str:
    return address.rsplit("@", 1)[1]


def _managed_source(source: str) -> str:
    """A virtual alias source that is an address or ``@domain``; a bare local name is not managed."""
    if "@" not in source:
        message = f"{VIRTUAL_FORMAT.file_name}: the local alias name {source!r} has no domain and is not managed"
        raise TechnicalError("unexpected_response", message)
    return source


def _append[E: Entry](file: ConfigFile[E], entry: E) -> ConfigFile[E]:
    return ConfigFile((*file.items, entry), trailing_newline=True)


def _without[E: Entry](file: ConfigFile[E], keep: Callable[[E], bool]) -> ConfigFile[E]:
    items = tuple(item for item in file.items if not isinstance(item, Entry) or keep(item))
    return replace(file, items=items, trailing_newline=file.trailing_newline and bool(items))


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
    updated = replace(file, items=tuple(items))
    return updated if done else _append(updated, new)


LOG_COUNTERS = ("inbound", "outbound")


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
        self._rspamd = sources.rspamd
        self._logs = sources.logs
        self._queue = sources.queue
        self._volume = volume
        self._version = version
        self._probe = probe
        self._allowed_domains = allowed_domains
        self._registry = default_registry()
        self._executor = OperationExecutor(
            self._handlers(),
            availability=lambda capability: self._availability().get(capability, Availability.UNKNOWN),
            simulated=False,
        )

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
        with self._volume.change_set(call.grant.change_set_id):
            return self._executor.run(call)

    def wait_for_writers(self, timeout: float) -> bool:
        return self._executor.wait_for_writers(timeout)

    def version_lock_reason(self) -> str | None:
        """Why writing is locked because of the version declaration; None when it is confirmed."""
        explain = getattr(self._version, "lock_reason", _NO_EXPLANATION)
        if explain is not _NO_EXPLANATION and explain is not None:
            return explain
        if self._availability()[Capability.VERSION_DETECTION] is Availability.AVAILABLE:
            return None
        return f"the DMS version is not confirmed or not {SUPPORTED_VERSION}"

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
            return {key: _unknown(key) for key in keys}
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
        expected = self._location(template, placeholders)
        if expected is None or (representation.target, representation.name) != expected:
            return _unknown(key)
        if template == KEY_MAILBOX_QUOTA:
            limit = quota_bytes(text)
            return _unknown(key) if limit is None else _known(key, limit)
        if template == KEY_MAILBOX_EXISTS and text in {_PRESENT, _ABSENT}:
            return _known(key, text == _PRESENT)
        if template in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
            return _known(key, _targets(text))
        return _unknown(key)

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

    def _load(self) -> _Files:
        # The file formats are those of the reviewed release; parsing them under another one proves nothing.
        if not self._version_confirmed():
            raise TechnicalError("version_unconfirmed", "DMS version not confirmed; the configuration is not read")
        try:
            return _Files(
                ACCOUNTS_FORMAT.parse(self._volume.read(ACCOUNTS_FORMAT.file_name)),
                VIRTUAL_FORMAT.parse(self._volume.read(VIRTUAL_FORMAT.file_name)),
                REGEXP_FORMAT.parse(self._volume.read(REGEXP_FORMAT.file_name)),
                QUOTAS_FORMAT.parse(self._volume.read(QUOTAS_FORMAT.file_name)),
            )
        except ConfigFormatError as error:
            raise TechnicalError("unexpected_response", str(error)) from error

    def _read_one(self, key: str, files: _Files) -> SettingValue:
        definition, placeholders = self._registry.lookup(key)
        if not definition.readable_actual:
            return _unknown(key)
        readers: dict[str, Callable[[], SettingValue]] = {
            KEY_MAILBOX_EXISTS: lambda: _known(key, placeholders["address"] in files.addresses()),
            KEY_DOMAIN_EXISTS: lambda: _known(key, placeholders["domain"] in files.domains()),
            KEY_MAILBOX_QUOTA: lambda: self._read_quota(key, placeholders["address"], files),
            KEY_ALIAS_TARGETS: lambda: _known(key, list(files.alias_targets(placeholders["alias"]))),
            KEY_REGEX_ALIAS_TARGETS: lambda: _known(key, list(files.regex_targets(placeholders["pattern"]))),
        }
        reader = readers.get(definition.key)
        return _unknown(key) if reader is None else reader()

    def _read_quota(self, key: str, address: str, files: _Files) -> SettingValue:
        if address not in files.addresses():
            return _unknown(key)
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
            **self._source_handlers(),
        }

    def _source_handlers(self) -> dict[str, Handler]:
        handlers: dict[str, Handler] = {}
        if self._rspamd is not None:
            handlers["read-spam-statistics"] = bind(NoParams, lambda _p: self._rspamd.statistics())
        if self._logs is not None:
            handlers["read-logs"] = bind(ReadLogsParams, self._read_logs)
        if self._queue is not None:
            queue = self._queue
            handlers["list-queue"] = bind(NoParams, lambda _p: queue.reading())
        return handlers

    def _read_logs(self, params: ReadLogsParams) -> LogLines:
        assert self._logs is not None  # noqa: S101 - registered only when a log reader exists
        return LogLines(lines=self._logs.read(params.category, params.max_lines))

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
            except TechnicalError:
                readings["scanned"] = readings["spam"] = ("rspamd", None)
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

    def _read_service_status(self, _params: NoParams) -> list[ServiceState]:
        seen = dict(self._probe()) if self._probe is not None else {}
        return [ServiceState(service=name, state=seen.get(name, "unknown")) for name in SERVICE_ENV]

    def _list_mailboxes(self, _params: NoParams) -> list[Mailbox]:
        files = self._load()
        return [
            Mailbox(address=address, quota=Quota(limit_bytes=files.quota_limit(address) or None))
            for address in sorted(files.addresses())
        ]

    def _list_aliases(self, _params: NoParams) -> list[Alias]:
        files = self._load()
        aliases = [
            Alias(source=e.source, kind=alias_kind_of(_managed_source(e.source)), targets=list(e.targets))
            for e in files.virtual.entries
        ]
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
            # The mailbox must not exist half-configured; the undo is best effort.
            self._remove_mailbox_entry(address)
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

    def _remove_mailbox_entry(self, address: str) -> None:
        try:
            self._edit(ACCOUNTS_FORMAT, lambda f: _without(f, lambda e: e.address != address))
        except TechnicalError, FunctionalError:
            return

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
        found |= {
            e.source.removeprefix("@") if e.source.startswith("@") else _domain_of(_managed_source(e.source))
            for e in self.virtual.entries
        }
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
