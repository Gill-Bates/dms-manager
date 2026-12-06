#!/usr/bin/env python3
#
# app/apply/model.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Value types of the Apply_Engine: findings, plan, confirmation, outcome and errors (Requirement 43)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.apply.deployment_export import DeploymentExport
from app.services.staging import ChangeSetView

STEP_PLANNED = "planned"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_VERIFIED = "verified"
STEP_NOT_RUN = "not_run"
STEP_UNCONFIRMED = "unconfirmed"

CODE_NOT_INITIALIZED = "not_initialized"
CODE_EMPTY = "empty_change_set"
CODE_UNMANAGED = "unmanaged_setting"
CODE_INVALID_VALUE = "invalid_value"
CODE_UNSUPPORTED = "unsupported_class"
CODE_NOT_TRANSLATABLE = "not_translatable"
CODE_PERMISSION = "permission_missing"
CODE_CAPABILITY = "capability_unavailable"
CODE_WRITES_LOCKED = "writes_locked"
CODE_DEPENDENCY = "dependency_violated"
CODE_MIXED = "mixed_apply_classes"
CODE_BASELINE_UNKNOWN = "baseline_unknown"
CODE_MISSING_CREDENTIAL = "missing_credential"
CODE_NO_BACKUP = "management_backup_unavailable"
CODE_UNREADABLE_STATE = "actual_state_unreadable"
CODE_EXPORT_INVALID = "export_invalid"
CODE_CONSTRAINT = "constraint_violated"
CODE_NO_SAFE_ORDER = "no_safe_write_order"
CODE_COUPLED_UNPROVEN = "coupled_start_batch_unproven"


class Verification(StrEnum):
    """Result of verifying one step against the Actual_State (Requirement 43.11)."""

    VERIFIED = "verified"
    MISMATCH = "mismatch"
    NOT_OBSERVABLE = "not_observable"
    NOT_RUN = "not_run"


class ModelBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Finding(ModelBase):
    """One reason a Change_Set cannot be applied."""

    code: str
    message: str
    keys: list[str] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)


class SplitOffer(ModelBase):
    """The split offered for a mixed Change_Set (Requirement 43.16, 3.9)."""

    container_recreate_keys: list[str]
    other_keys: list[str]
    mail_server_recreate_keys: list[str] = Field(default_factory=list)
    message: str


class PreflightResult(ModelBase):
    ok: bool
    findings: list[Finding]
    apply_classes: list[str]
    split_offer: SplitOffer | None = None

    def codes(self) -> set[str]:
        return {finding.code for finding in self.findings}


class PlanStep(ModelBase):
    """One adapter operation of the plan; secrets never appear here, only the names of secret parameters."""

    index: int
    operation: str
    logical_keys: list[str]
    apply_class: str
    parameters: dict[str, Any]
    secret_parameters: list[str] = Field(default_factory=list)
    expected: dict[str, Any] = Field(default_factory=dict)
    before: dict[str, Any] = Field(default_factory=dict)
    components: list[str] = Field(default_factory=list)
    credential_address: str | None = None
    compensation: dict[str, Any] | None = None


class OperatorStep(ModelBase):
    """A step the operator runs after the apply; the manager never executes it (Requirement 3.2)."""

    kind: str
    working_directory: str
    command: str
    note: str


class ExecutionPlan(ModelBase):
    """The deterministic plan an Apply confirmation is bound to (Requirement 43.6, 43.7, 43.21)."""

    plan_id: str
    change_set_id: int
    content_digest: str
    base_revision: int | None
    steps: list[PlanStep]
    apply_classes: list[str]
    affected_components: list[str]
    recreations: list[str]
    operator_steps: list[OperatorStep] = Field(default_factory=list)
    interruption_expected: bool
    requires_management_backup: bool
    last_verified_dms_backup: str | None = None
    requires_risk_confirmation: bool
    risk_reasons: list[str] = Field(default_factory=list)
    adapter_state: dict[str, Any]
    simulated: bool
    notes: list[str] = Field(default_factory=list)

    def logical_keys(self) -> list[str]:
        """Every Logical_Key any step touches, sorted."""
        return sorted({key for step in self.steps for key in step.logical_keys})


class Conflict(ModelBase):
    key: str | None
    kind: str
    detail: str
    expected: Any = None
    actual: Any = None


class ReviewPackage(ModelBase):
    """What the Review phase shows: the plan, the Preflight result and conflicts."""

    change_set: ChangeSetView
    ready: bool
    plan: ExecutionPlan | None
    preflight: PreflightResult | None
    conflicts: list[Conflict] = Field(default_factory=list)


class ApplyConfirmation(ModelBase):
    """The confirmation of an Apply, bound to one Change_Set version, base revision and plan (Requirement 43.21)."""

    content_digest: str
    base_revision: int | None
    plan_id: str
    risk_acknowledged: bool = False


class WriteEffect(ModelBase):
    """What a failed start-settings write left on the volume per Logical_Key, as the adapter read it back."""

    state: str
    written: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    rolled_back: list[str] = Field(default_factory=list)
    residual: list[str] = Field(default_factory=list)
    unclear: list[str] = Field(default_factory=list)

    @property
    def affected_keys(self) -> list[str]:
        """The keys whose stored value may differ from before the run: still changed, or not provably restored."""
        return sorted({*self.residual, *self.unclear})


class StepOutcome(ModelBase):
    index: int
    operation: str
    status: str
    verification: Verification = Verification.NOT_RUN
    message: str = ""
    effect: WriteEffect | None = None


class ApplyOutcome(ModelBase):
    change_set_id: int
    status: str
    journal_id: str
    steps: list[StepOutcome]
    snapshot_revision: int | None = None
    reconciliation_offer: bool = False
    message: str = ""
    run_id: int | None = None
    deployment_export: DeploymentExport | None = None
    affected_keys: list[str] = Field(default_factory=list)


class ApplyHistory(ModelBase):
    """What the journal and the last run say about a Change_Set that was or is being applied (Requirement 49.4)."""

    change_set_id: int
    status: str
    result: str | None = None
    journal_id: str | None = None
    run_state: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    note: str | None = None
    plan: ExecutionPlan | None = None
    steps: list[StepOutcome] = Field(default_factory=list)


class VerificationReport(ModelBase):
    change_set_id: int
    steps: list[StepOutcome]
    all_verified: bool


class ApplyError(Exception):
    """An apply request is refused; ``code`` is stable."""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


class ApplyBusyError(ApplyError):
    """Another Apply runs against the same DMS instance (Requirement 43.8)."""

    def __init__(self) -> None:
        super().__init__("apply_busy", "another apply is running against this DMS instance")


class ConfirmationVoidError(ApplyError):
    """The confirmation no longer matches Change_Set, plan, adapter, capabilities or permissions (Requirement 43.21)."""

    def __init__(self, reason: str) -> None:
        super().__init__("confirmation_void", f"the approval is void, a new review is required: {reason}")
        self.reason = reason


class JournalWriteError(ApplyError):
    """A journal or audit write failed after a side effect; the Apply counts as interrupted (Requirement 43.22)."""

    def __init__(self, message: str, outcome: StepOutcome | None = None) -> None:
        super().__init__("journal_write_failed", message)
        self.outcome = outcome


class EnvironmentStatus(ModelBase):
    """One deployment setting in its three states (Requirement 45.5): declared, set in the container, adopted."""

    key: str
    variable: str
    exported_value: str
    in_container: str
    adopted_by_service: str
    active: bool


class AwaitingView(ModelBase):
    """The display of a Change_Set in AwaitingExternalApply; showing it never changes the status (Requirement 42.15)."""

    change_set_id: int
    status: str
    wait_until: str
    wait_exceeded: bool
    drift_outside_export: list[str]
    running_matches_export: bool | None


class RestoreResult(ModelBase):
    """The Change_Set staged from a Configuration_Snapshot and what could not be staged (Requirement 14.8)."""

    change_set: ChangeSetView
    not_restorable: list[str]
    rejected: dict[str, str]
    needs_password: list[str]
