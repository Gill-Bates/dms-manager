#!/usr/bin/env python3
#
# app/adapters/contract.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS_Adapter_Contract: one definition per Approved_Operation (Requirement 39.4, 11).

The contract fixes names, parameter schemas, semantics and limits. It names no DMS parameter, file
format, path or command; that mapping stays in the version-specific adapter implementations (39.5).
"""

from __future__ import annotations

from enum import StrEnum
from functools import cache, partial
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from app.schemas.capabilities import Capability
from app.schemas.domain import (
    Address,
    Alias,
    AliasKind,
    DkimStatus,
    Domain,
    DomainName,
    Mailbox,
    SettingScalar,
    SettingValue,
    ValueSource,
    check_alias_source,
)
from app.settings.registry import ApplyClass, SettingsRegistry, UnknownSettingError, default_registry

SCHEMA_VERSION = 1
MIN_DMS_VERSION = "17"
OPERATION_WRITE_START_SETTINGS = "write-start-settings"
OPERATION_READ_START_SETTINGS = "read-start-settings"

TECHNICAL_ERRORS = (
    "interface_unreachable",
    "timeout",
    "unexpected_response",
    "unsupported_operation",
    "version_unconfirmed",
)


class Classification(StrEnum):
    READ = "read"
    CONFIGURATION = "configuration"
    OPERATIONAL_ACTION = "operational_action"


class Role(StrEnum):
    READ_ONLY = "read_only"
    OPERATOR = "operator"
    ADMINISTRATOR = "administrator"


class OperationStatus(StrEnum):
    """Result status of every operation (Requirement 11.5)."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"
    # The handler may keep running: a write that timed out has an undetermined state, so it is never retried blindly.
    TIMED_OUT = "timed_out"


class ParameterError(ValueError):
    """A parameter violates the schema; ``parameter`` names it (Requirement 11.4)."""

    def __init__(self, operation: str, parameter: str, reason: str) -> None:
        super().__init__(f"{operation}: parameter {parameter}: {reason}")
        self.operation = operation
        self.parameter = parameter
        self.reason = reason


class UnknownOperationError(KeyError):
    """The operation is not an Approved_Operation."""


class Params(BaseModel):
    """Base of all parameter schemas: no unknown parameters."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class NoParams(Params):
    pass


class AddressParams(Params):
    address: Address


class CreateMailboxParams(Params):
    address: Address
    password_hash: str = Field(min_length=1, max_length=512, repr=False)
    quota_bytes: int | None = Field(default=None, ge=0)


class SetPasswordParams(Params):
    address: Address
    password_hash: str = Field(min_length=1, max_length=512, repr=False)


class AliasSourceParams(Params):
    source: str = Field(min_length=1, max_length=512)
    kind: AliasKind = AliasKind.ADDRESS

    @model_validator(mode="after")
    def _source_matches_kind(self) -> AliasSourceParams:
        check_alias_source(self.kind, self.source)
        return self


class SetAliasParams(AliasSourceParams):
    targets: list[Address] = Field(min_length=1, max_length=100)


class DeleteAliasParams(AliasSourceParams):
    pass


class SetQuotaParams(Params):
    address: Address
    limit_bytes: int | None = Field(default=None, ge=0, description="None means no limit")


@cache
def _key_registry() -> SettingsRegistry:
    return default_registry()


class ReadStateParams(Params):
    keys: list[str] = Field(min_length=1, max_length=500, description="Logical_Keys")

    @field_validator("keys")
    @classmethod
    def _keys_are_registered(cls, keys: list[str]) -> list[str]:
        registry = _key_registry()
        for key in keys:
            try:
                registry.lookup(key)
            except UnknownSettingError:
                message = f"{key!r} is not a registered Logical_Key"
                raise ValueError(message) from None
        return keys


class DetectChangeParams(Params):
    baseline_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class DomainParams(Params):
    domain: DomainName


class ReadLogsParams(Params):
    category: str = Field(pattern=r"^(smtp|imap|spam|security)$")
    max_lines: int = Field(default=200, ge=1, le=2000)


class ReadLogTailParams(Params):
    category: str = Field(pattern=r"^(smtp|imap|spam|security)$")
    position: str | None = Field(default=None, pattern=r"^[A-Za-z0-9:._-]{1,200}$")
    max_lines: int = Field(default=500, ge=1, le=500)


class QueueEntriesParams(Params):
    entry_ids: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,32}$")]] = Field(
        min_length=1, max_length=500
    )


class TrainParams(Params):
    message: str = Field(min_length=1, max_length=1048576)
    verdict: str = Field(pattern=r"^(spam|ham)$")


class SpamEntry(Params):
    kind: Literal["sender", "domain", "ip"]
    value: str = Field(min_length=1, max_length=320)


class SpamList(Params):
    score: float = Field(ge=-50, le=50)
    entries: list[SpamEntry] = Field(max_length=1000)


class SetSpamRulesParams(Params):
    """Full replacement of both lists; the score of a list applies to all of its entries."""

    allow: SpamList
    block: SpamList


class SpamRulesReading(BaseModel):
    """The lists the executor holds and the symbols Rspamd's configuration shows for them (None: not observable)."""

    allow: SpamList
    block: SpamList
    expected_symbols: list[str]
    loaded_symbols: list[str] | None


class SpamRulesResult(BaseModel):
    """`applied` only when the running Rspamd configuration shows every expected symbol."""

    applied: bool
    reloaded: bool
    entries: int
    reason: str | None = None


class ResetMarker(Params):
    """A start setting value of ``{"reset": true}``: remove the value so the mail server applies its own default."""

    reset: Literal[True]


class WriteStartSettingsParams(Params):
    settings: dict[str, bool | int | str | list[str] | ResetMarker] = Field(
        min_length=1, max_length=50, description="Logical_Key to target value or reset"
    )
    expected_before: dict[str, str | None] = Field(
        description="Logical_Key to the stored text the Apply observed before; null for a missing value",
    )
    order: list[str] = Field(min_length=1, max_length=50, description="Logical_Keys in write order")

    @model_validator(mode="after")
    def _same_keys(self) -> WriteStartSettingsParams:
        keys = set(self.settings)
        if set(self.expected_before) != keys:
            message = "expected_before names exactly the keys of settings"
            raise ValueError(message)
        if len(self.order) != len(keys) or set(self.order) != keys:
            message = "order names every key of settings once"
            raise ValueError(message)
        return self


class StartKeysParams(ReadStateParams):
    """Logical_Keys of start settings."""


class RestoreStartSettingsParams(StartKeysParams):
    """Logical_Keys whose stored values return to the state the running Apply found them in."""

    keys: list[str] = Field(min_length=1, max_length=50, description="Logical_Keys")


class StartWriteState(StrEnum):
    """State of the start values after ``write-start-settings``, read back from the volume."""

    APPLIED = "applied"
    UNCHANGED = "unchanged"
    ROLLED_BACK = "rolled_back"
    RESIDUAL = "residual"
    UNCLEAR = "unclear"


class StartWriteResult(BaseModel):
    """Keys by what happened to their stored value; a failed write carries it as the typed state of the failure."""

    state: StartWriteState
    written: list[str] = Field(default_factory=list, description="a value was stored")
    removed: list[str] = Field(default_factory=list, description="a stored value was removed (reset)")
    rolled_back: list[str] = Field(default_factory=list, description="written, then confirmed back at the old state")
    residual: list[str] = Field(default_factory=list, description="still hold the change of this run")
    unclear: list[str] = Field(default_factory=list, description="neither the old nor the new state was found")


class StartSettingReading(BaseModel):
    """The stored value of one start setting; ``value`` is null while nothing is stored (never set)."""

    key: str
    state: Literal["known", "unknown"]
    value: SettingScalar | None = None
    value_source: ValueSource | None = None
    error: str | None = Field(default=None, description="Why the stored value is unknown")

    @model_validator(mode="after")
    def _consistent(self) -> StartSettingReading:
        known = self.state == "known"
        if known != (self.value_source is not None) or known == (self.error is not None):
            message = "a known reading has a value source and no error; an unknown one has an error and no source"
            raise ValueError(message)
        if not known and self.value is not None:
            message = "an unknown reading carries no value"
            raise ValueError(message)
        return self


class RunningSettingReading(BaseModel):
    """The value a running mail server reports for one start setting."""

    key: str
    state: Literal["known", "unknown", "not_observable"]
    value: SettingScalar | None = None
    started_at: AwareDatetime | None = None
    observed_at: AwareDatetime | None = None
    source: str | None = None
    covers: str | None = Field(default=None, description="What the observation proves and what it does not")

    @model_validator(mode="after")
    def _consistent(self) -> RunningSettingReading:
        if (self.state == "known") != (self.value is not None):
            message = "a running value is set exactly when the state is known"
            raise ValueError(message)
        return self


class VersionResult(BaseModel):
    version: str | None = None
    confirmed: bool = Field(
        description="True only when the operator-declared version and image digest are a reviewed pair "
        "and the SMTP/IMAP behaviour probes match; the probes show plausibility, not the release identity"
    )


class CapabilityState(BaseModel):
    capability: Capability
    state: str = Field(pattern=r"^(available|unavailable|unknown)$")


class ServiceRole(StrEnum):
    CORE = "core"
    MONITORED = "monitored"
    OTHER = "other"


class ServiceObservation(StrEnum):
    CHECKED = "checked"
    UNAVAILABLE = "unavailable"
    DISABLED = "disabled"
    NOT_OBSERVABLE = "not_observable"


class ServiceState(BaseModel):
    service: str
    state: str = Field(pattern=r"^(active|inactive|unknown)$")
    role: ServiceRole = Field(
        default=ServiceRole.OTHER,
        description="core: required for the overall status; monitored: shown separately; other: informational",
    )
    observation: ServiceObservation | None = Field(
        default=None,
        description="checked: a check gave a reliable answer; unavailable: a check is intended but gave none; "
        "disabled: the service profile disables it; not_observable: the adapter has no check for it",
    )
    checked_at: AwareDatetime | None = Field(default=None, description="When the check finished; None when never")
    detail: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _consistent(self) -> ServiceState:
        if self.observation is None:
            self.observation = (
                ServiceObservation.NOT_OBSERVABLE if self.state == "unknown" else ServiceObservation.CHECKED
            )
        checked = self.observation is ServiceObservation.CHECKED
        if checked and self.state == "unknown":
            message = "a checked service is active or inactive"
            raise ValueError(message)
        disabled_down = self.observation is ServiceObservation.DISABLED and self.state == "inactive"
        if not checked and self.state != "unknown" and not disabled_down:
            message = "an unchecked service is unknown"
            raise ValueError(message)
        return self


class ChangeDetectionResult(BaseModel):
    changed: bool | None = Field(description="None means not observable")


# Rspamd actions the statistics chart records, in display order.
SPAM_ACTIONS = ("reject", "soft reject", "rewrite subject", "add header", "greylist", "no action")


def action_counter(action: str) -> str:
    """Counter name of one Rspamd action, such as ``action_soft_reject``."""
    return "action_" + action.replace(" ", "_")


class SpamStatistics(BaseModel):
    scanned: int | None = Field(ge=0)
    actions: dict[str, int]


class LogLines(BaseModel):
    lines: list[str]


class LogSourceState(StrEnum):
    READABLE = "readable"
    MISSING = "missing"
    UNREADABLE = "unreadable"


class LogTail(BaseModel):
    source: LogSourceState
    lines: list[str] = Field(description="complete lines after the position, oldest first, unmasked")
    position: str | None = Field(description="opaque; None while the source is not readable")
    restarted: bool = Field(default=False, description="rotated or truncated since the position")
    gap: bool = Field(default=False, description="lines between the position and now were skipped")


class QuotaUsage(BaseModel):
    address: Address
    used_bytes: int | None = Field(ge=0)


class QueueReadingState(StrEnum):
    KNOWN = "known"
    ZERO = "zero"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"


class QueueUnknownReason(StrEnum):
    PERMISSION = "permission"
    MISSING = "missing"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    PROTOCOL = "protocol"
    TRUNCATED = "truncated"


class QueueReading(BaseModel):
    """Counts of the combined mail queue (incoming, maildrop, active, deferred, hold); no entry data.

    ``known``: a complete stream with at least one message, counts are integers. ``zero``: a complete
    stream without any entry, all counts are 0. ``unknown`` and ``unsupported``: no counts, never 0.
    ``hold`` is null when the source does not report it. Staleness is not part of a reading: the service
    derives it from ``measured_at``.
    """

    state: QueueReadingState
    reason: QueueUnknownReason | None = Field(default=None, description="Only with state unknown")
    measured_at: AwareDatetime | None = Field(description="End of the last complete read; null without a read")
    total: int | None = Field(ge=0, description="All waiting messages, one per message, not per recipient")
    deferred: int | None = Field(ge=0)
    active: int | None = Field(ge=0)
    hold: int | None = Field(ge=0, description="Null when not reported")


class Acknowledged(BaseModel):
    """Result of a changing operation without payload."""

    applied: bool


class OperationDefinition(BaseModel):
    """The contract of one Approved_Operation."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    name: str = Field(pattern=r"^[a-z]+(-[a-z]+)*$")
    classification: Classification
    semantics: str
    parameters: type[Params]
    result: Any
    capabilities: list[Capability]
    functional_errors: list[str] = Field(default_factory=list)
    required_role: Role
    security: list[str]
    timeout_seconds: int = Field(ge=1, le=600)
    apply_class: ApplyClass
    min_dms_version: str = MIN_DMS_VERSION
    idempotent: bool
    compensating_actions: list[dict[str, Any]] = Field(default_factory=list)

    def validate_parameters(self, raw: dict[str, Any]) -> Params:
        """Validate before execution; the error names the offending parameter (Requirement 11.3, 11.4)."""
        try:
            return self.parameters.model_validate(raw)
        except ValidationError as exc:
            error = exc.errors()[0]
            parameter = ".".join(str(part) for part in error["loc"]) or "(parameters)"
            raise ParameterError(self.name, parameter, error["msg"]) from exc

    def export(self) -> dict[str, Any]:
        """Machine-readable form for ``dms-adapter/<operation>.json``."""
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "classification": self.classification.value,
            "semantics": self.semantics,
            "parameters": self.parameters.model_json_schema(),
            "result": TypeAdapter(self.result).json_schema(),
            "result_status": [status.value for status in OperationStatus],
            "capabilities": [capability.value for capability in self.capabilities],
            "errors": {"functional": self.functional_errors, "technical": list(TECHNICAL_ERRORS)},
            "required_role": self.required_role.value,
            "security": self.security,
            "timeout_seconds": self.timeout_seconds,
            "apply_class": self.apply_class.value,
            "min_dms_version": self.min_dms_version,
            "idempotent": self.idempotent,
            "compensating_actions": self.compensating_actions,
        }


_READ_SECURITY = ["fixed argument list without shell interpretation", "parameters validated before execution"]
_WRITE_SECURITY = [
    *_READ_SECURITY,
    "runs only on behalf of the Apply_Engine inside a confirmed apply",
    "secrets and target hashes never appear in results, errors or logs",
]
_ACTION_SECURITY = [*_READ_SECURITY, "separate permission check and confirmation before execution"]
_NO_CHANNEL = "no integration channel without a container socket is proven; the operation reports unsupported"

_read = partial(
    OperationDefinition,
    classification=Classification.READ,
    required_role=Role.READ_ONLY,
    security=_READ_SECURITY,
    timeout_seconds=15,
    apply_class=ApplyClass.OPERATIONAL_ACTION,
    idempotent=True,
)
_change = partial(
    OperationDefinition,
    classification=Classification.CONFIGURATION,
    result=Acknowledged,
    required_role=Role.ADMINISTRATOR,
    security=_WRITE_SECURITY,
    timeout_seconds=30,
    apply_class=ApplyClass.RUNTIME_CHANGE,
)
_unsupported_read = partial(
    _read, security=[*_READ_SECURITY, _NO_CHANNEL], timeout_seconds=30, apply_class=ApplyClass.UNSUPPORTED
)
_unsupported_action = partial(
    OperationDefinition,
    classification=Classification.OPERATIONAL_ACTION,
    result=Acknowledged,
    required_role=Role.OPERATOR,
    security=[*_ACTION_SECURITY, _NO_CHANNEL],
    timeout_seconds=30,
    apply_class=ApplyClass.UNSUPPORTED,
    idempotent=False,
)

OPERATIONS: tuple[OperationDefinition, ...] = (
    _read(
        name="detect-version",
        semantics="Determine the DMS release version from the operator declaration and behaviour probes; "
        "unknown stays unknown.",
        parameters=NoParams,
        result=VersionResult,
        capabilities=[Capability.VERSION_DETECTION],
        timeout_seconds=10,
    ),
    _read(
        name="detect-capabilities",
        semantics="Determine which capabilities are available from status queries or observed behaviour.",
        parameters=NoParams,
        result=list[CapabilityState],
        capabilities=[Capability.SERVICE_STATUS],
        timeout_seconds=30,
    ),
    _read(
        name="read-service-status",
        semantics="Report the operational state of each managed service; a service without a reliable check "
        "is unknown and says why.",
        parameters=NoParams,
        result=list[ServiceState],
        capabilities=[Capability.SERVICE_STATUS],
    ),
    _read(
        name="read-state",
        semantics="Read the actual value of Logical_Keys and translate it back; untranslatable values are unknown.",
        parameters=ReadStateParams,
        result=list[SettingValue],
        capabilities=[Capability.CONFIG_STATE_READ],
        timeout_seconds=30,
    ),
    _read(
        name="list-domains",
        semantics="List the domains derived from mailboxes and aliases.",
        parameters=NoParams,
        result=list[Domain],
        capabilities=[Capability.DOMAIN_LISTING],
    ),
    _read(
        name="list-mailboxes",
        semantics="List all mailboxes with their target quota.",
        parameters=NoParams,
        result=list[Mailbox],
        capabilities=[Capability.MAILBOX_MANAGEMENT],
    ),
    _read(
        name="list-aliases",
        semantics="List all aliases, forwardings and catch-alls.",
        parameters=NoParams,
        result=list[Alias],
        capabilities=[Capability.ALIAS_MANAGEMENT],
    ),
    _read(
        name="detect-config-change",
        semantics="Compare the current configuration with a baseline fingerprint and report an external change.",
        parameters=DetectChangeParams,
        result=ChangeDetectionResult,
        capabilities=[Capability.CONFIG_CHANGE_DETECTION],
    ),
    _read(
        name="read-dkim-status",
        semantics="Report the DKIM state of a domain without private key material.",
        parameters=DomainParams,
        result=DkimStatus,
        capabilities=[Capability.DKIM_STATUS],
    ),
    _read(
        name="read-spam-statistics",
        semantics="Read scan counters of the spam filter without addresses or content.",
        parameters=NoParams,
        result=SpamStatistics,
        capabilities=[Capability.SPAM_STATISTICS],
    ),
    _read(
        name="read-logs",
        semantics="Read a bounded number of log lines of one category.",
        parameters=ReadLogsParams,
        result=LogLines,
        capabilities=[Capability.LOG_ACCESS],
        timeout_seconds=30,
        required_role=Role.OPERATOR,
    ),
    _read(
        name="read-log-tail",
        semantics="Read the log lines of one category appended since an earlier position, bounded.",
        parameters=ReadLogTailParams,
        result=LogTail,
        capabilities=[Capability.LOG_ACCESS],
        timeout_seconds=10,
        required_role=Role.OPERATOR,
    ),
    _read(
        name="read-deployment-state",
        semantics="Read the running configuration of the mail server container as logical settings.",
        parameters=NoParams,
        result=list[SettingValue],
        capabilities=[Capability.DEPLOYMENT_STATE_READ],
    ),
    _change(
        name="create-mailbox",
        semantics="Create a mailbox with a target password hash and optional quota.",
        parameters=CreateMailboxParams,
        capabilities=[Capability.MAILBOX_MANAGEMENT],
        functional_errors=["mailbox_exists", "domain_not_allowed"],
        idempotent=False,
    ),
    _change(
        name="set-mailbox-password",
        semantics="Replace the target password hash of a mailbox.",
        parameters=SetPasswordParams,
        capabilities=[Capability.CREDENTIAL_CHANGE],
        functional_errors=["mailbox_not_found"],
        idempotent=True,
    ),
    _change(
        name="delete-mailbox",
        semantics="Remove a mailbox entry.",
        parameters=AddressParams,
        capabilities=[Capability.MAILBOX_MANAGEMENT],
        functional_errors=["mailbox_not_found"],
        idempotent=True,
    ),
    _change(
        name="set-alias",
        semantics="Create an alias or replace its targets.",
        parameters=SetAliasParams,
        capabilities=[Capability.ALIAS_MANAGEMENT],
        functional_errors=["alias_loop", "target_not_allowed"],
        idempotent=True,
        compensating_actions=[
            {"operation": "delete-alias", "safe": True, "condition": "the alias did not exist before"}
        ],
    ),
    _change(
        name="delete-alias",
        semantics="Remove an alias.",
        parameters=DeleteAliasParams,
        capabilities=[Capability.ALIAS_MANAGEMENT],
        functional_errors=["alias_not_found"],
        idempotent=True,
    ),
    _change(
        name="set-quota-target",
        semantics="Set or remove the target quota of a mailbox.",
        parameters=SetQuotaParams,
        capabilities=[Capability.QUOTA_TARGET],
        functional_errors=["mailbox_not_found"],
        idempotent=True,
    ),
    _change(
        name=OPERATION_WRITE_START_SETTINGS,
        semantics="Store or remove the value files of start settings in the given order, compared with the state "
        "observed before. A failed write restores the files it changed where their state proves them to be its own "
        "and reports the state read back.",
        parameters=WriteStartSettingsParams,
        result=StartWriteResult,
        capabilities=[Capability.START_SETTINGS],
        functional_errors=["setting_not_managed", "invalid_value", "external_change", "unsafe_target"],
        security=[
            *_WRITE_SECURITY,
            "changes only the managed start settings of the Settings_Registry",
            "values are validated against the registry and the shell-safe character set before any write",
        ],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        idempotent=False,
        compensating_actions=[
            {
                "operation": "restore-start-settings",
                "safe": True,
                "condition": "a write failed after it changed at least one stored value",
            }
        ],
    ),
    _change(
        name="restore-start-settings",
        semantics="Put the stored values of start settings back to the state the running Apply found them in. A value "
        "is changed only while it still holds what the same Apply wrote; any other state is left in place and "
        "reported. The state read back is the result.",
        parameters=RestoreStartSettingsParams,
        result=StartWriteResult,
        capabilities=[Capability.START_SETTINGS],
        functional_errors=["setting_not_managed", "external_change", "unsafe_target"],
        security=[
            *_WRITE_SECURITY,
            "changes only the managed start settings of the Settings_Registry",
            "runs only inside the change set of the Apply that wrote the values, never from a client request",
        ],
        apply_class=ApplyClass.MAIL_SERVER_RESTART,
        idempotent=True,
    ),
    _read(
        name=OPERATION_READ_START_SETTINGS,
        semantics="Read the stored value and its source of start settings; an invalid stored value is unknown.",
        parameters=StartKeysParams,
        result=list[StartSettingReading],
        capabilities=[Capability.START_SETTINGS],
        timeout_seconds=30,
    ),
    _read(
        name="read-running-settings",
        semantics="Read the value the running mail server reports for start settings; a setting without a proven "
        "observation is not observable.",
        parameters=StartKeysParams,
        result=list[RunningSettingReading],
        capabilities=[Capability.START_SETTINGS],
        timeout_seconds=30,
    ),
    _unsupported_read(
        name="read-quota-usage",
        semantics="Read the used quota of a mailbox.",
        parameters=AddressParams,
        result=QuotaUsage,
        capabilities=[Capability.QUOTA_USAGE],
    ),
    _read(
        name="list-queue",
        semantics="Read the message counts of the mail queue; counts only, no addresses, ids or message data, "
        "and no operation that changes the queue.",
        parameters=NoParams,
        result=QueueReading,
        capabilities=[Capability.MAIL_QUEUE_READ],
        security=[
            *_READ_SECURITY,
            "counts only: all entry fields except the queue name are discarded while parsing",
            "an incomplete or unreachable read is unknown, never zero",
        ],
        timeout_seconds=10,
    ),
    _read(
        name="read-spam-rules",
        semantics="Read the allow and block lists of the manager with their scores and the symbols "
        "Rspamd loaded for them.",
        parameters=NoParams,
        result=SpamRulesReading,
        capabilities=[Capability.SPAM_RULES],
        timeout_seconds=30,
    ),
    OperationDefinition(
        name="set-spam-rules",
        classification=Classification.OPERATIONAL_ACTION,
        semantics="Replace the allow and block lists of the manager (sender, domain, IP or CIDR entries, one score "
        "per list, at most 1000 entries). The result is applied only when Rspamd's configuration shows the symbols.",
        parameters=SetSpamRulesParams,
        result=SpamRulesResult,
        capabilities=[Capability.SPAM_RULES],
        required_role=Role.ADMINISTRATOR,
        functional_errors=["invalid_entry", "too_many_entries", "score_out_of_range"],
        security=[
            *_ACTION_SECURITY,
            "the entries are validated again by the executor; the manager never writes the map or config files",
        ],
        timeout_seconds=30,
        apply_class=ApplyClass.OPERATIONAL_ACTION,
        idempotent=True,
    ),
    OperationDefinition(
        name="train-spam",
        classification=Classification.OPERATIONAL_ACTION,
        semantics="Teach the spam filter one RFC 822 message (at most 1 MiB) as spam or ham. The learning database "
        "is global; the manager never reads a mailbox.",
        parameters=TrainParams,
        result=Acknowledged,
        capabilities=[Capability.SPAM_TRAINING],
        required_role=Role.OPERATOR,
        security=[*_ACTION_SECURITY, "the message is staged for the executor and is never logged or audited"],
        timeout_seconds=90,
        apply_class=ApplyClass.OPERATIONAL_ACTION,
        idempotent=False,
    ),
    _unsupported_action(
        name="delete-queue-entries",
        semantics="Delete entries of the mail queue.",
        parameters=QueueEntriesParams,
        capabilities=[Capability.MAIL_QUEUE_WRITE],
    ),
)

_DUPLICATE_OPERATIONS = "duplicate operation names"
_BY_NAME = {operation.name: operation for operation in OPERATIONS}
if len(_BY_NAME) != len(OPERATIONS):
    raise ValueError(_DUPLICATE_OPERATIONS)


def operation(name: str) -> OperationDefinition:
    """Return the contract of an Approved_Operation or raise UnknownOperationError."""
    try:
        return _BY_NAME[name]
    except KeyError:
        raise UnknownOperationError(name) from None


def export_operations() -> dict[str, dict[str, Any]]:
    """Map ``<operation>.json`` file names to their exports."""
    return {f"{op.name}.json": op.export() for op in OPERATIONS}
