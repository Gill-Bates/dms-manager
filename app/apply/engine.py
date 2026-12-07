#!/usr/bin/env python3
#
# app/apply/engine.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Apply_Engine: Load, Refresh, Conflict Detection, Preflight, Plan, Review, Execute, Verify, Journal, Finalize.

The engine changes DMS only through the DMS_Adapter, and only inside a confirmed Apply (Requirement 8.5,
43.1). The confirmation is bound to the Change_Set version, the base revision and the plan; before Execute
everything is checked again under the Apply lock and any relevant change voids the approval (43.21). Audit
and the planned operation are persisted before every side effect; if they cannot be, the side effect does
not happen (43.22). An Apply is not transactional and has no guaranteed rollback: after a failure the
engine determines the reached state, marks the Apply as partially applied or failed, leaves the last
Desired_State_Snapshot alone and never repeats on its own (43.14, 43.15).

Against the simulated adapter every phase runs for real; the simulated adapter changes only memory. A real
adapter additionally needs the Capability_Matrix to release writes; the gate for DMS 17.0.0 released them with a
restriction (see the matrix).
A timed-out operation may still write. The lock is never released while a writing handler may still run: after
the operation timeout the engine waits ``handler_end_wait`` once more; if the handler is still running, the Apply
stays "applying" and locked with a warning result, and is concluded (partial or failed, from the
re-read state) only after the handler has ended. There is no operator override and no automatic release.
After a restart ``recover_interrupted`` reconstructs such a run from the journal and the re-read state.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import takewhile
from typing import Any, NamedTuple, NoReturn

from app.adapters.base import (
    ApplyGrant,
    DmsAdapter,
    ExecutionNotPermittedError,
    OperationCall,
    ParameterError,
    sanitize_message,
)
from app.adapters.capability_detector import VERSION_UNKNOWN_TEXT, CapabilityDetector, DetectionResult
from app.adapters.contract import (
    OPERATION_EXPORT_DEPLOYMENT,
    OPERATION_WRITE_START_SETTINGS,
    OperationStatus,
    Role,
    StartWriteResult,
)
from app.apply.deployment_export import (
    DEFAULT_COMPOSE_SERVICE,
    SOURCE_STAGED,
    DeploymentExport,
    DeploymentExportError,
    build_export,
    build_variables,
    export_settings,
)
from app.apply.model import (
    CODE_EMPTY,
    STEP_DONE,
    STEP_FAILED,
    STEP_NOT_RUN,
    STEP_PLANNED,
    STEP_UNCONFIRMED,
    STEP_VERIFIED,
    ApplyBusyError,
    ApplyConfirmation,
    ApplyError,
    ApplyHistory,
    ApplyOutcome,
    AwaitingView,
    ConfirmationVoidError,
    Conflict,
    EnvironmentStatus,
    ExecutionPlan,
    Finding,
    JournalWriteError,
    PlanStep,
    PreflightResult,
    RestoreResult,
    ReviewPackage,
    StepOutcome,
    Verification,
    VerificationReport,
    WriteEffect,
)
from app.apply.plan import PlanInputs, build_plan
from app.apply.preflight import (
    PreflightContext,
    coupled_start_batches_proven,
    required_capabilities,
    run_preflight,
    start_preparer,
)
from app.apply.verify import CredentialCheck, LoginVerification, matches_expected, values_equal, verify_step
from app.config.volume import ABSENT_HASH
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    ApplyRunBusyError,
    ApplyRunRepository,
    AuditEvent,
    ChangeSetRepository,
    ConfigSnapshotRepository,
    DeploymentExportRepository,
    DesiredStateRepository,
    ExecutionJournalRepository,
    GenerationTarget,
    JournalEntry,
    Record,
    SettingsRepository,
    StartGenerationRepository,
    utc_now,
)
from app.services.actual_state import (
    SOURCE_STATE,
    SOURCE_WRITTEN,
    ActualState,
    ActualStateReader,
    overlay_applied,
    snapshot_unknown,
    snapshot_values,
)
from app.services.drift import TRIGGER_AFTER_APPLY, TRIGGER_BEFORE_APPLY
from app.services.mail_objects import MAIL_OBJECT_TEMPLATES, AdapterInventoryProvider, InventoryUnavailableError
from app.services.ports import Actor, AuditSink, AuditWriteError, PermissionChecker, PermissionDeniedError
from app.services.staging import (
    CONFLICT_DEPENDENCY,
    CONFLICT_OVERLAP,
    CONFLICT_STALE,
    PERMISSION_APPLY,
    STATUS_APPLYING,
    STATUS_AWAITING_EXTERNAL,
    STATUS_CONFLICTED,
    STATUS_FAILED,
    STATUS_IN_REVIEW,
    STATUS_PARTIAL,
    STATUS_STAGED,
    STATUS_SUCCEEDED,
    TRANSITIONS,
    StagingError,
    StagingService,
    content_digest,
)
from app.settings.registry import (
    KEY_MAILBOX_CREDENTIAL,
    MANAGER_INTERNAL_KEYS,
    ApplyClass,
    SettingsRegistry,
    UnknownSettingError,
    logical_key,
)

logger = logging.getLogger(__name__)

SYSTEM_ACTOR = Actor("system")
SNAPSHOT_FILE = "configuration-state.json"
SNAPSHOT_SCHEMA = 1
HOOK_BEFORE_APPLY = TRIGGER_BEFORE_APPLY
HOOK_AFTER_APPLY = TRIGGER_AFTER_APPLY
KIND_APPLY = "apply"
KIND_COMPENSATION = "compensation"
RUN_FINISHED = "finished"
RUN_INTERRUPTED = "interrupted"
CONFLICT_EXTERNAL = "external_change"
CONFLICT_UNKNOWN_ACTUAL = "unknown_actual_state"
DEFAULT_EXTERNAL_WAIT = timedelta(hours=24)
DEFAULT_HANDLER_END_WAIT = 60.0
MAX_HANDLER_END_WAIT = 3600.0
START_WRITE_RECOVERY = (
    "the stored values of {keys} may differ from before; stage them again, set a value or reset it, and apply "
    "again, and do not recreate the mail server before that apply is verified"
)
_STORE_ERRORS = (AuditWriteError, sqlite3.Error)
_RUNNING_STATES = {STATUS_APPLYING}
_REVERIFIABLE = {STATUS_PARTIAL, STATUS_FAILED, STATUS_SUCCEEDED}


def _new_journal_id(change_set_id: int) -> str:
    return f"journal-{change_set_id}-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class ApplyDependencies:
    """The collaborators of the engine; the Auth_Module and Audit_Log bind ``permissions`` and ``audit``."""

    database: Database
    registry: SettingsRegistry
    adapter: DmsAdapter
    detector: CapabilityDetector
    staging: StagingService
    permissions: PermissionChecker
    audit: AuditSink


@dataclass(frozen=True)
class ApplyOptions:
    """Settings of the engine; the defaults are the conservative ones."""

    instance: str = "default"
    clock: Callable[[], datetime] = utc_now
    external_apply_wait: timedelta = DEFAULT_EXTERNAL_WAIT
    # Extra wait after an operation timeout, in seconds; it is not the operation timeout (the contract sets that).
    handler_end_wait: float = DEFAULT_HANDLER_END_WAIT
    management_backup: Callable[[], Any] | None = None
    last_verified_dms_backup: Callable[[], datetime | None] = field(default=lambda: None)
    credential_check: CredentialCheck | None = None
    login_verification: LoginVerification | None = None
    drift_hook: Callable[[str], None] | None = None
    compose_service: str = DEFAULT_COMPOSE_SERVICE
    progress: Callable[[], None] = lambda: None

    def __post_init__(self) -> None:
        wait = self.handler_end_wait
        if isinstance(wait, bool) or not isinstance(wait, int | float) or not 0 < wait <= MAX_HANDLER_END_WAIT:
            message = f"handler_end_wait must be a number of seconds above 0 and at most {MAX_HANDLER_END_WAIT:g}"
            raise ValueError(message)


class _Ref(NamedTuple):
    """The Execution_Journal a log entry belongs to."""

    journal_id: str
    change_set_id: int


@dataclass
class _Assessment:
    record: Record
    items: list[Record]
    digest: str
    actual: ActualState
    detection: DetectionResult
    preflight: PreflightResult
    conflicts: list[Conflict]
    plan: ExecutionPlan | None
    latest: Record | None


@dataclass
class _Run:
    """One locked run: what was done so far."""

    run_id: int
    journal_id: str
    plan: ExecutionPlan
    outcomes: list[StepOutcome] = field(default_factory=list)
    interrupted: str | None = None
    export_reference: str | None = None
    in_doubt: str | None = None
    # When the start-settings write was verified; it is the completion time of the generation, never its start.
    written_at: datetime | None = None


class ApplyEngine:
    """Runs Applies against one DMS instance, at most one at a time."""

    def __init__(self, dependencies: ApplyDependencies, options: ApplyOptions | None = None) -> None:
        self._options = options or ApplyOptions()
        self._db = dependencies.database
        self._registry = dependencies.registry
        self._adapter = dependencies.adapter
        self._detector = dependencies.detector
        self._staging = dependencies.staging
        self._permissions = dependencies.permissions
        self._audit = dependencies.audit
        clock = self._options.clock
        self._clock = clock
        self._reader = ActualStateReader(dependencies.adapter, dependencies.registry, clock)
        self._change_sets = ChangeSetRepository(dependencies.database, clock)
        self._desired = DesiredStateRepository(dependencies.database, clock)
        self._journal = ExecutionJournalRepository(dependencies.database, clock)
        self._snapshots = ConfigSnapshotRepository(dependencies.database, clock)
        self._runs = ApplyRunRepository(dependencies.database, clock)
        self._generations = StartGenerationRepository(dependencies.database, clock)
        self._exports = DeploymentExportRepository(dependencies.database, clock)
        self._stop = threading.Event()
        self._active = 0
        self._active_lock = threading.Condition()

    # Load to Review

    def prepare(self, actor: Actor, change_set_id: int) -> ReviewPackage:
        """Load, Refresh, Conflict Detection, Preflight and Plan; a clean result moves the set to "in review"."""
        self._require(actor, PERMISSION_APPLY, "apply.prepare", change_set_id)
        record = self._load(change_set_id)
        if record["status"] not in {STATUS_STAGED, STATUS_IN_REVIEW}:
            raise self._refused(actor, "apply.prepare", change_set_id, "status_conflict", record["status"])
        self._require_not_blocked(actor, "apply.prepare", change_set_id)
        if not self._change_sets.items(change_set_id):
            self._audit.record(self._event(actor, "apply.prepare", "rejected", change_set_id))
            return ReviewPackage(
                change_set=self._staging.get_change_set(actor, change_set_id),
                ready=False,
                plan=None,
                preflight=PreflightResult(
                    ok=False,
                    findings=[Finding(code=CODE_EMPTY, message="the change set contains no change")],
                    apply_classes=[],
                ),
            )
        assessment = self._assess(change_set_id, actor)
        ready = assessment.plan is not None
        moved = (ready and record["status"] == STATUS_STAGED) or (not ready and record["status"] == STATUS_IN_REVIEW)
        with self._db.transaction():
            if moved:
                self._set_status(change_set_id, STATUS_IN_REVIEW if ready else STATUS_STAGED)
            self._audit.record(self._event(actor, "apply.prepare", "ready" if ready else "rejected", change_set_id))
        if moved:
            self._options.progress()
        return ReviewPackage(
            change_set=self._staging.get_change_set(actor, change_set_id),
            ready=ready,
            plan=assessment.plan,
            preflight=assessment.preflight,
            conflicts=assessment.conflicts,
        )

    # Execute to Finalize

    def apply(self, actor: Actor, change_set_id: int, confirmation: ApplyConfirmation) -> ApplyOutcome:
        """Execute a reviewed Change_Set after the explicit confirmation (Requirement 42.2, 43.21)."""
        self._require(actor, PERMISSION_APPLY, "apply.confirm", change_set_id)
        record = self._load(change_set_id)
        if record["status"] != STATUS_IN_REVIEW:
            raise self._refused(actor, "apply.confirm", change_set_id, "status_conflict", record["status"])
        self._require_not_blocked(actor, "apply.confirm", change_set_id)
        try:
            # A stale base revision stays with the assessment, which marks the set conflicted.
            self._staging.require_no_conflicts(
                actor, change_set_id, kinds=frozenset({CONFLICT_OVERLAP, CONFLICT_DEPENDENCY})
            )
        except StagingError as error:
            self._audit.record(self._event(actor, "apply.confirm", f"rejected: {error.code}", change_set_id))
            raise
        with self._counted():
            run_id = self._acquire(actor, change_set_id, confirmation.plan_id, KIND_APPLY)
            try:
                record = self._recheck(actor, "apply.confirm", change_set_id, {STATUS_IN_REVIEW})
                return self._apply_locked(actor, record, confirmation, run_id)
            except ApplyError, PermissionDeniedError:
                self._release(run_id, RUN_FINISHED, "rejected")
                raise
            except BaseException:
                self._release_after_writers(run_id, RUN_INTERRUPTED, "unexpected error")
                raise

    def reverify(self, actor: Actor, change_set_id: int) -> VerificationReport:
        """Repeat only the Verify phase of a finished Apply; nothing is executed again (Requirement 43.19)."""
        self._require(actor, PERMISSION_APPLY, "apply.reverify", change_set_id)
        self._require_not_blocked(actor, "apply.reverify", change_set_id, connected_only=True)
        record = self._load(change_set_id)
        run = self._runs.latest_for(change_set_id)
        if record["status"] not in _REVERIFIABLE or run is None:
            raise self._refused(actor, "apply.reverify", change_set_id, "status_conflict", record["status"])
        plan = ExecutionPlan.model_validate(run["plan"])
        items = {item["logical_key"]: item for item in self._change_sets.items(change_set_id)}
        outcomes = []
        for step in plan.steps:
            verification, message = self._verify(step, items)
            outcomes.append(
                StepOutcome(
                    index=step.index,
                    operation=step.operation,
                    status=STEP_VERIFIED if verification is Verification.VERIFIED else STEP_UNCONFIRMED,
                    verification=verification,
                    message=message,
                )
            )
        report = VerificationReport(
            change_set_id=change_set_id,
            steps=outcomes,
            all_verified=all(step.verification is Verification.VERIFIED for step in outcomes),
        )
        with self._db.transaction():
            for step_outcome in outcomes:
                self._log(record["journal_id"], change_set_id, "reverify", plan.steps[step_outcome.index], step_outcome)
            self._audit.record(
                self._event(actor, "apply.reverify", "verified" if report.all_verified else "mismatch", change_set_id)
            )
        return report

    def history_of(self, actor: Actor, change_set_id: int) -> ApplyHistory:
        """Plan, state of the last run and the result per operation as the journal recorded them; reads only."""
        view = self._staging.get_change_set(actor, change_set_id)
        run = self._runs.latest_for(change_set_id)
        history = ApplyHistory(
            change_set_id=change_set_id, status=view.status, result=view.result, journal_id=view.journal_id
        )
        if run is None or not run.get("plan"):
            return history
        plan = ExecutionPlan.model_validate(run["plan"])
        entries = self._run_entries(change_set_id, view.journal_id) if view.journal_id else []
        return history.model_copy(
            update={
                "run_state": run["state"],
                "started_at": run["started_at"],
                "finished_at": run.get("finished_at"),
                "note": run.get("note"),
                "plan": plan,
                "steps": [self._journaled_outcome(step, entries) for step in plan.steps],
            }
        )

    def compensate(self, actor: Actor, change_set_id: int, step_index: int, *, confirmed: bool) -> StepOutcome:
        """Run the compensating action of one step; only a safe one, and only after confirmation (Requirement 43.18)."""
        self._require(actor, PERMISSION_APPLY, "apply.compensate", change_set_id)
        record = self._load(change_set_id)
        run = self._runs.latest_for(change_set_id)
        if record["status"] not in {STATUS_PARTIAL, STATUS_FAILED} or run is None:
            raise self._refused(actor, "apply.compensate", change_set_id, "status_conflict", record["status"])
        plan = ExecutionPlan.model_validate(run["plan"])
        step = next((candidate for candidate in plan.steps if candidate.index == step_index), None)
        if (
            step is None
            or step.compensation is None
            or not self._compensation_condition_holds(step)
            or not self._step_was_executed(record, step)
        ):
            raise self._refused(actor, "apply.compensate", change_set_id, "compensation_not_safe", str(step_index))
        if not confirmed:
            raise self._refused(actor, "apply.compensate", change_set_id, "confirmation_required", str(step_index))
        with self._counted():
            run_id = self._acquire(actor, change_set_id, plan.plan_id, KIND_COMPENSATION)
            try:
                record = self._recheck(actor, "apply.compensate", change_set_id, {STATUS_PARTIAL, STATUS_FAILED})
                unchanged = self._compensation_target_unchanged(step)
                outcome, deferred = self._compensate_locked(actor, record, plan, step) if unchanged else (None, None)
            except BaseException:
                self._release_after_writers(run_id, RUN_INTERRUPTED, "unexpected error")
                raise
            reverified = self._release_after_writers(run_id, RUN_FINISHED, None, before_release=deferred)
            if reverified is not None:
                outcome = reverified
            if outcome is None:
                raise self._refused(actor, "apply.compensate", change_set_id, "compensation_conflict", str(step_index))
            return outcome

    # interruption and shutdown

    def recover_interrupted(self) -> list[int]:
        """Conclude Applies a restart left running from the journal and the re-read state; repeats nothing (43.9).

        Handlers run inside this process, so the restart ended them; a run that was held in doubt is noted as such.
        """
        recovered = []
        for run in self._runs.running():
            change_set_id = int(run["change_set_id"])
            self._conclude_interrupted(run, "the management app was stopped during the apply")
            recovered.append(change_set_id)
        if recovered:
            logger.info("interrupted applies concluded count=%d", len(recovered))
        return recovered

    def request_stop(self) -> None:
        """SIGTERM: a running Apply stops after the current operation and is recorded as interrupted."""
        self._stop.set()

    def shutdown(self, *, timeout: float | None = 30.0, close_database: bool = False) -> bool:
        """Stop, wait for a running Apply and optionally close SQLite; True when nothing was still running."""
        self._stop.set()
        with self._active_lock:
            idle = self._active_lock.wait_for(lambda: self._active == 0, timeout)
        if close_database and idle:
            self._db.close()
        return idle

    # Deployment_Export lifecycle (42.13 to 42.16)

    def export_of(self, change_set_id: int) -> DeploymentExport | None:
        """The export of a Change_Set rebuilt from its stored manifest."""
        stored = self._exports.get(change_set_id)
        if stored is None:
            return None
        variables = build_variables(
            self._adapter,
            stored["manifest"]["settings"],
            stored["manifest"]["sources"],
            self._registry,
        )
        return build_export(stored["reference"], variables, compose_service=self._options.compose_service)

    def awaiting_view(self, change_set_id: int) -> AwaitingView:
        """Show the wait, drift outside the export and the running state; the status stays (Requirement 42.15)."""
        record, stored = self._awaiting(change_set_id)
        exported = stored["manifest"]["settings"]
        running = self._reader.read_running(exported)
        matches = self._running_matches(running, exported)
        wait_until = datetime.fromisoformat(stored["wait_until"])
        return AwaitingView(
            change_set_id=change_set_id,
            status=record["status"],
            wait_until=stored["wait_until"],
            wait_exceeded=self._clock() > wait_until,
            drift_outside_export=self._drift_outside(set(exported)),
            running_matches_export=matches,
        )

    def environment_status(self, change_set_id: int) -> list[EnvironmentStatus]:
        """Per variable: declared, set in the container, adopted by the service; active once confirmed (45.4, 45.5)."""
        _, stored = self._awaiting(change_set_id)
        settings = stored["manifest"]["settings"]
        running = self._reader.read_running(settings)
        services = self._service_states()
        statuses = []
        for variable in stored["manifest"]["variables"]:
            key = variable["key"]
            observed = running.values[key]
            confirmed = observed.known and values_equal(settings[key], observed.value)
            statuses.append(
                EnvironmentStatus(
                    key=key,
                    variable=variable["name"],
                    exported_value=variable["value"],
                    in_container=self._container_text(observed.known, confirmed),
                    adopted_by_service=self._adopted_text(key, settings[key], services),
                    active=confirmed,
                )
            )
        return statuses

    def verify_external_apply(
        self, change_set_id: int, *, actor: Actor, reported_applied: bool = False
    ) -> ApplyOutcome:
        """Check the Running_Configuration against the export (Requirement 45.11).

        A match completes the Change_Set. A mismatch changes the status only when the operator reported the
        export as applied; without that report the Change_Set keeps waiting.
        """
        if actor is not SYSTEM_ACTOR:
            self._require(actor, PERMISSION_APPLY, "apply.verify_external", change_set_id)
            self._require_not_blocked(actor, "apply.verify_external", change_set_id, connected_only=True)
        record, stored = self._awaiting(change_set_id)
        latest = self._desired.latest()
        if record["base_revision"] != self._revision(latest):
            return self._external_result(actor, record, STATUS_CONFLICTED, "the base revision has changed", [])
        settings = stored["manifest"]["settings"]
        running = self._reader.read_running(settings)
        known_mismatch = [key for key in settings if self._differs(running, key, settings[key])]
        if not known_mismatch and self._running_matches(running, settings):
            return self._finalize_external(actor, record, settings)
        if not reported_applied or not known_mismatch:
            message = "the running configuration does not match the export yet; the change set keeps waiting"
            if not known_mismatch and not self._running_observable(running, settings):
                message = "the running configuration is not observable; the change set stays in AwaitingExternalApply"
            return ApplyOutcome(
                change_set_id=change_set_id,
                status=STATUS_AWAITING_EXTERNAL,
                journal_id=record["journal_id"] or "",
                steps=[],
                message=message,
            )
        staged = [key for key, source in stored["manifest"]["sources"].items() if source == SOURCE_STAGED]
        matched = [key for key in staged if key not in known_mismatch and running.values[key].known]
        status = STATUS_PARTIAL if matched else STATUS_FAILED
        return self._external_result(
            actor, record, status, "verification of the running configuration found a mismatch", sorted(known_mismatch)
        )

    # restore from a configuration snapshot (14.8)

    def restore_snapshot(self, actor: Actor, snapshot_id: int) -> RestoreResult:
        """Stage the restoration of a snapshot as a Change_Set; it runs through the regular Apply (Requirement 14.8)."""
        snapshot = self._snapshots.get(snapshot_id)
        if snapshot is None:
            raise ApplyError("snapshot_not_found", f"configuration snapshot {snapshot_id} does not exist")
        if snapshot["content_sha256"] == ABSENT_HASH:
            raise ApplyError("snapshot_not_restorable", f"{snapshot['file']} did not exist before this change")
        content = bytes(snapshot["content_before"])
        if snapshot["encrypted"]:
            raise ApplyError("snapshot_encrypted", "an encrypted snapshot cannot be read here")
        if hashlib.sha256(content).hexdigest() != snapshot["content_sha256"]:
            raise ApplyError("snapshot_damaged", "the checksum of the configuration snapshot does not match")
        if snapshot["file"] != SNAPSHOT_FILE:
            raise ApplyError("snapshot_not_restorable", f"{snapshot['file']} cannot be restored here")
        try:
            payload = json.loads(content)
            values: dict[str, Any] = payload["values"]
            unknown: list[str] = payload["unknown"]
        except (ValueError, KeyError, TypeError) as error:
            raise ApplyError("snapshot_damaged", "the configuration snapshot has no readable schema") from error
        listed = isinstance(unknown, list) and all(isinstance(key, str) for key in unknown)
        well_formed = isinstance(values, dict) and listed
        if payload.get("schema") != SNAPSHOT_SCHEMA or not well_formed:
            raise ApplyError("snapshot_damaged", "the configuration snapshot has no readable schema")
        change_set = self._staging.create_change_set(actor)
        current = self._reader.read(values)
        rejected: dict[str, str] = {}
        needs_password: list[str] = []
        for key, value in sorted(values.items()):
            observed = current.values[key]
            if observed.known and values_equal(observed.value, value):
                continue
            try:
                self._staging.stage_change(actor, change_set.id, key, value)
            except StagingError as error:
                rejected[key] = error.code
                continue
            if key.endswith(".exists") and key.startswith("mailbox.") and value is True:
                needs_password.append(self._registry.lookup(key)[1]["address"])
        return RestoreResult(
            change_set=self._staging.get_change_set(actor, change_set.id),
            not_restorable=sorted(unknown),
            rejected=rejected,
            needs_password=needs_password,
        )

    # assessment (Load to Plan)

    def _assess(self, change_set_id: int, actor: Actor) -> _Assessment:
        record = self._load(change_set_id)
        items = self._change_sets.items(change_set_id)
        digest = content_digest(record["base_revision"], items)
        latest = self._desired.latest()
        actual = self._reader.read(item["logical_key"] for item in items)
        conflicts = self._conflicts(record, items, actual, latest)
        detection = self._detector.detect()
        observed = self._observed_requirements(items, latest)
        context = self._context(actor, detection, latest, actual, observed)
        preflight = self._with_structure(items, run_preflight(items, context))
        plan = None
        if preflight.ok and not conflicts:
            plan = build_plan(
                PlanInputs(
                    change_set_id=change_set_id,
                    base_revision=record["base_revision"],
                    content_digest=digest,
                    items=items,
                    registry=self._registry,
                    actual=actual,
                    desired_values=snapshot_values(latest),
                    adapter_state=self._adapter_state(detection, items),
                    simulated=self._adapter.simulated,
                    last_verified_dms_backup=self._last_dms_backup(),
                    prepare_start_write=start_preparer(self._adapter),
                )
            )
        return _Assessment(record, items, digest, actual, detection, preflight, conflicts, plan, latest)

    def _with_structure(self, items: list[Record], preflight: PreflightResult) -> PreflightResult:
        """Check the staged mail objects against a fresh inventory; staging only saw the background snapshot."""
        if not any(self._registry.lookup(item["logical_key"])[0].key in MAIL_OBJECT_TEMPLATES for item in items):
            return preflight
        try:
            issues = self._staging.structural_issues(items, AdapterInventoryProvider(self._adapter)())
        except InventoryUnavailableError:
            finding = Finding(
                code="inventory_unavailable", message="the actual state of mailboxes and aliases is not readable"
            )
            return preflight.model_copy(update={"ok": False, "findings": [*preflight.findings, finding]})
        if not issues:
            return preflight
        found = [Finding(code=issue.code.value, message=issue.message, keys=list(issue.keys)) for issue in issues]
        return preflight.model_copy(update={"ok": False, "findings": [*preflight.findings, *found]})

    def _observed_requirements(self, items: list[Record], latest: Record | None) -> dict[str, Any]:
        """Known written values of the keys staged settings depend on and the Desired_State does not hold."""
        held = snapshot_values(latest).keys()
        required: set[str] = set()
        for item in items:
            try:
                definition, _ = self._registry.lookup(item["logical_key"])
            except UnknownSettingError:
                continue
            required.update(dependency.requires.key for dependency in definition.dependencies)
        required -= held
        return self._reader.read(required).known() if required else {}

    def _context(
        self,
        actor: Actor,
        detection: DetectionResult,
        latest: Record | None,
        actual: ActualState,
        observed: Mapping[str, Any],
    ) -> PreflightContext:
        def holds(permission: str) -> bool:
            try:
                self._permissions.require(actor, permission)
            except PermissionDeniedError:
                return False
            return True

        return PreflightContext(
            registry=self._registry,
            adapter=self._adapter,
            detection=detection,
            desired_values=snapshot_values(latest),
            desired_unknown=snapshot_unknown(latest),
            initialized=latest is not None,
            holds=holds,
            management_backup_available=self._options.management_backup is not None,
            actual_complete=actual.complete,
            coupled_start_batches_proven=coupled_start_batches_proven(detection.version),
            observed_values=observed,
        )

    def _adapter_state(self, detection: DetectionResult, items: list[Record]) -> dict[str, Any]:
        needed = sorted(required_capabilities(items, self._registry), key=lambda capability: capability.value)
        return {
            "simulated": self._adapter.simulated,
            "version": detection.version or VERSION_UNKNOWN_TEXT,
            "version_confirmed": detection.version_confirmed,
            "writes_allowed": detection.writes_enabled or self._adapter.simulated,
            "capabilities": {
                capability.value: {
                    "state": detection.capabilities[capability].state.value,
                    "support": detection.capabilities[capability].support.value,
                }
                for capability in needed
            },
        }

    def _last_dms_backup(self) -> str | None:
        moment = self._options.last_verified_dms_backup()
        return None if moment is None else moment.isoformat()

    def _conflicts(
        self, record: Record, items: list[Record], actual: ActualState, latest: Record | None
    ) -> list[Conflict]:
        """The relevant configuration changed since the base revision (Requirement 43.2)."""
        found = []
        revision = self._revision(latest)
        if record["base_revision"] != revision:
            detail = f"base revision {record['base_revision']} is outdated; current is {revision}"
            found.append(Conflict(key=None, kind=CONFLICT_STALE, detail=detail))
        for item in items:
            key = item["logical_key"]
            observed = actual.values.get(key)
            definition, _ = self._registry.lookup(key)
            if definition.sensitive or observed is None or item["old_value"] is None:
                continue
            if observed.source in {SOURCE_STATE, SOURCE_WRITTEN} and not observed.known:
                detail = f"{key} is currently unknown in the actual state; a previously known value is not overwritten"
                found.append(Conflict(key=key, kind=CONFLICT_UNKNOWN_ACTUAL, detail=detail, expected=item["old_value"]))
                continue
            if not observed.known:
                continue
            if not values_equal(item["old_value"], observed.value):
                detail = f"{key} was changed outside the management app since it was staged"
                found.append(
                    Conflict(
                        key=key,
                        kind=CONFLICT_EXTERNAL,
                        detail=detail,
                        expected=item["old_value"],
                        actual=observed.value,
                    )
                )
        return found

    # the locked run

    def _apply_locked(self, actor: Actor, record: Record, confirmation: ApplyConfirmation, run_id: int) -> ApplyOutcome:
        change_set_id = int(record["id"])
        self._hook(HOOK_BEFORE_APPLY)
        assessment = self._assess(change_set_id, actor)
        if assessment.digest != confirmation.content_digest or record["base_revision"] != confirmation.base_revision:
            self._void(actor, change_set_id, "the change set was changed after approval")
        if assessment.conflicts:
            return self._conflicted(actor, assessment, run_id)
        try:
            self._permissions.require(actor, PERMISSION_APPLY)
        except PermissionDeniedError:
            self._void(actor, change_set_id, "the permission has changed")
        plan = assessment.plan
        if plan is None:
            codes = ", ".join(sorted(assessment.preflight.codes()))
            self._void(actor, change_set_id, f"the preflight validation no longer passes ({codes})")
        if plan.plan_id != confirmation.plan_id:
            self._void(actor, change_set_id, "state, adapter or capabilities have changed (different plan)")
        if plan.requires_risk_confirmation and not confirmation.risk_acknowledged:
            raise self._refused(
                actor, "apply.confirm", change_set_id, "risk_confirmation_required", ", ".join(plan.risk_reasons)
            )
        backup_name = self._management_backup(actor, change_set_id, plan)
        run = self._begin(actor, assessment, plan, run_id, backup_name)
        return self._execute(actor, assessment, run)

    def _begin(
        self, actor: Actor, assessment: _Assessment, plan: ExecutionPlan, run_id: int, backup_name: str | None
    ) -> _Run:
        """Configuration snapshot, status "applying" and first journal entries, before any side effect (43.10)."""
        change_set_id = int(assessment.record["id"])
        before = self._reader.read(plan.logical_keys())
        journal_id = _new_journal_id(change_set_id)
        with self._db.transaction():
            self._store_snapshot(change_set_id, before)
            self._set_status(change_set_id, STATUS_APPLYING, journal_id=journal_id)
            self._runs.set_plan(run_id, plan.plan_id, plan.model_dump(mode="json"))
            self._log_raw(_Ref(journal_id, change_set_id), "begin", "configuration_snapshot", "created")
            if backup_name is not None:
                self._log_raw(_Ref(journal_id, change_set_id), "backup", "management_backup", backup_name)
            self._audit.record(
                self._event(
                    actor,
                    "apply.execute",
                    f"plan {plan.plan_id}",
                    change_set_id,
                    target=self._creator_target(assessment.record),
                )
            )
        return _Run(run_id, journal_id, plan)

    def _execute(self, actor: Actor, assessment: _Assessment, run: _Run) -> ApplyOutcome:
        change_set_id = int(assessment.record["id"])
        items = {item["logical_key"]: item for item in assessment.items}
        try:
            self._run_steps(actor, change_set_id, run, items)
        except JournalWriteError as error:
            if error.outcome is not None:
                run.outcomes.append(error.outcome)
            if run.in_doubt is None:
                return self._emergency(change_set_id, run, str(error))
        except Exception:
            logger.exception("the apply failed unexpectedly")
            if run.in_doubt is None:
                # Reconcile before propagating: recovery only scans runs still "running" (43.9, 43.14).
                self._emergency(change_set_id, run, "unexpected error")
                raise
        if run.in_doubt is not None:
            return self._hold_in_doubt(actor, assessment.record, run)
        complete = len(run.outcomes) == len(run.plan.steps) and all(
            self._step_ok(step, outcome) for step, outcome in zip(run.plan.steps, run.outcomes, strict=True)
        )
        if complete and run.interrupted is None:
            if any(step.operation == OPERATION_EXPORT_DEPLOYMENT for step in run.plan.steps):
                return self._await_external(actor, assessment, run)
            return self._finalize_success(actor, assessment, run)
        return self._conclude_failure(actor, assessment.record, run)

    @staticmethod
    def _step_ok(step: PlanStep, outcome: StepOutcome) -> bool:
        if step.operation == OPERATION_EXPORT_DEPLOYMENT:
            return outcome.status == STEP_DONE
        return outcome.status == STEP_VERIFIED

    def _run_steps(self, actor: Actor, change_set_id: int, run: _Run, items: dict[str, Record]) -> None:
        for step in run.plan.steps:
            if self._stop.is_set():
                run.interrupted = "SIGTERM: the management app is shutting down"
                return
            outcome = self._run_step(actor, change_set_id, run, step, items)
            run.outcomes.append(outcome)
            if not self._step_ok(step, outcome):
                return

    def _run_step(
        self, actor: Actor, change_set_id: int, run: _Run, step: PlanStep, items: dict[str, Record]
    ) -> StepOutcome:
        try:
            with self._db.transaction():
                self._audit.record(
                    self._event(actor, "apply.operation", step.operation, change_set_id, target=f"step {step.index}")
                )
                self._log_raw(_Ref(run.journal_id, change_set_id), "execute", self._label(step), STEP_PLANNED)
        except _STORE_ERRORS:
            logger.warning("the planned entry of step %s could not be written", step.index, exc_info=True)
            message = "audit or journal not writable; the side effect was not performed"
            return StepOutcome(index=step.index, operation=step.operation, status=STEP_FAILED, message=message)
        executed, detail, data, timed_out = self._call(step, change_set_id, run.plan.plan_id, items)
        if timed_out and not self._adapter.wait_for_writers(self._options.handler_end_wait):
            run.in_doubt = f"step {step.index} ({step.operation})"
        try:
            self._log_raw(
                _Ref(run.journal_id, change_set_id),
                "execute",
                self._label(step),
                STEP_DONE if executed else STEP_FAILED,
                None if executed else detail,
            )
        except _STORE_ERRORS as error:
            message = "the result of the operation could not be recorded"
            done = StepOutcome(
                index=step.index,
                operation=step.operation,
                status=STEP_DONE if executed else STEP_FAILED,
                effect=None if executed else self._write_effect(data),
            )
            raise JournalWriteError(message, done) from error
        if not executed:
            return StepOutcome(
                index=step.index,
                operation=step.operation,
                status=STEP_FAILED,
                message=detail,
                effect=self._write_effect(data),
            )
        if step.operation == OPERATION_EXPORT_DEPLOYMENT:
            run.export_reference = data.reference
            return StepOutcome(index=step.index, operation=step.operation, status=STEP_DONE)
        verification, text = self._verify(step, items)
        if verification is Verification.VERIFIED and step.operation == OPERATION_WRITE_START_SETTINGS:
            run.written_at = self._clock()
        outcome = StepOutcome(
            index=step.index,
            operation=step.operation,
            status=STEP_VERIFIED if verification is Verification.VERIFIED else STEP_DONE,
            verification=verification,
            message=text,
        )
        try:
            self._log(run.journal_id, change_set_id, "verify", step, outcome)
        except _STORE_ERRORS as error:
            message = "the result of the verification could not be recorded"
            raise JournalWriteError(message, outcome) from error
        return outcome

    def _call(
        self, step: PlanStep, change_set_id: int, plan_id: str, items: dict[str, Record]
    ) -> tuple[bool, str, Any, bool]:
        """Run one operation inside the Apply; returns (executed, sanitized detail, result data, timed out)."""
        parameters = dict(step.parameters)
        secrets: tuple[str, ...] = ()
        if "password_hash" in step.secret_parameters:
            secret = self._secret_for(items, step.credential_address or "")
            parameters["password_hash"] = secret
            secrets = (secret or "",)
        call = OperationCall(
            operation=step.operation,
            parameters=parameters,
            role=Role.ADMINISTRATOR,
            grant=ApplyGrant(change_set_id=change_set_id, plan_id=plan_id),
        )
        try:
            result = self._adapter.run_operation(call)
        except (ParameterError, ExecutionNotPermittedError) as error:
            return False, sanitize_message(str(error), secrets), None, False
        if result.status is OperationStatus.SUCCEEDED:
            return True, "", result.data, False
        code = result.functional_error or result.technical_error or result.status.value
        detail = sanitize_message(f"{code}: {result.message}", secrets)
        return False, detail, result.data, result.status is OperationStatus.TIMED_OUT

    @staticmethod
    def _write_effect(data: Any) -> WriteEffect | None:
        """The typed state a failed start-settings write carried; nothing else is taken from a failed result."""
        if not isinstance(data, StartWriteResult):
            return None
        return WriteEffect(**data.model_dump(mode="json"))

    @staticmethod
    def _secret_for(items: dict[str, Record], address: str) -> str | None:
        item = items.get(logical_key(KEY_MAILBOX_CREDENTIAL, address))
        return None if item is None else item["new_value"]

    def _verify(self, step: PlanStep, items: dict[str, Record]) -> tuple[Verification, str]:
        return verify_step(
            step,
            self._reader,
            credential_check=self._options.credential_check,
            secret_for=lambda address: self._secret_for(items, address),
            login=self._options.login_verification,
        )

    # ends of a run

    def _finalize_success(self, actor: Actor, assessment: _Assessment, run: _Run) -> ApplyOutcome:
        """All steps verified: exactly one new Desired_State_Snapshot and "succeeded" (Requirement 43.13)."""
        record = assessment.record
        change_set_id = int(record["id"])
        generations = self._generations_of(run)
        if generations is None:
            return self._emergency(change_set_id, run, "the time of the verified write is missing")
        try:
            with self._db.transaction():
                latest = self._desired.latest()
                revision = self._desired.append(
                    "apply",
                    actor.name,
                    self._payload_after(latest, assessment.items),
                    base_revision=record["base_revision"],
                    change_set_id=change_set_id,
                )
                for key, written_at, target in generations:
                    self._generations.add(change_set_id, key, written_at, target)
                settings = SettingsRepository(self._db)
                for item in assessment.items:
                    if item["logical_key"] in MANAGER_INTERNAL_KEYS:
                        settings.set(item["logical_key"], item["new_value"])
                self._log_raw(
                    _Ref(run.journal_id, change_set_id), "finalize", "desired_state_snapshot", f"revision {revision}"
                )
                self._set_status(change_set_id, STATUS_SUCCEEDED, result="successfully verified")
                self._audit.record(
                    self._event(
                        actor, "apply.finalize", STATUS_SUCCEEDED, change_set_id, target=self._creator_target(record)
                    )
                )
                self._runs.finish(run.run_id, RUN_FINISHED)
        except _STORE_ERRORS:
            logger.warning("finalizing the apply failed", exc_info=True)
            return self._emergency(change_set_id, run, "the completion could not be recorded")
        self._hook(HOOK_AFTER_APPLY)
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=STATUS_SUCCEEDED,
            journal_id=run.journal_id,
            steps=run.outcomes,
            snapshot_revision=revision,
            message="all changes verified",
            run_id=run.run_id,
        )

    def _generations_of(self, run: _Run) -> list[tuple[str, datetime, GenerationTarget]] | None:
        """The generations T5 stores: the verified Written_State per start setting; None without a verified time."""
        steps = [step for step in run.plan.steps if step.operation == OPERATION_WRITE_START_SETTINGS]
        if not steps:
            return []
        if run.written_at is None:
            return None
        return [
            (key, run.written_at, self._generation_target(key, step.expected[key]))
            for step in steps
            for key in step.logical_keys
        ]

    def _generation_target(self, key: str, expected: dict[str, Any]) -> GenerationTarget:
        if not expected["present"]:
            return GenerationTarget(present=False, value=None, value_source="never_set")
        default = self._registry.lookup(key)[0].default
        source = "explicit_default" if values_equal(default, expected["value"]) else "user_override"
        return GenerationTarget(present=True, value=expected["value"], value_source=source)

    def start_write_running(self) -> bool:
        """Whether an Apply of this instance holds the lock and its plan writes start settings.

        It stays true from the begin of the run until the run is concluded, also for a handler held in doubt.
        """
        for run in self._runs.running():
            if run["instance"] != self._options.instance or run["kind"] != KIND_APPLY:
                continue
            plan = run["plan"]
            steps = plan.get("steps", []) if isinstance(plan, dict) else []
            if any(step.get("operation") == OPERATION_WRITE_START_SETTINGS for step in steps):
                return True
        return False

    def _payload_after(self, latest: Record | None, items: list[Record]) -> dict[str, Any]:
        applied = {item["logical_key"] for item in items}
        values = overlay_applied(snapshot_values(latest), items, self._registry)
        return {"values": values, "unknown": sorted(snapshot_unknown(latest) - applied)}

    def _await_external(self, actor: Actor, assessment: _Assessment, run: _Run) -> ApplyOutcome:
        """Container_Recreate in v1: the export is the result; no snapshot, AwaitingExternalApply (42.13, 42.16)."""
        record = assessment.record
        change_set_id = int(record["id"])
        recreate = [
            item
            for item in assessment.items
            if self._registry.lookup(item["logical_key"])[0].apply_class is ApplyClass.CONTAINER_RECREATE
        ]
        try:
            settings, sources = export_settings(recreate, snapshot_values(assessment.latest), self._registry)
            variables = build_variables(self._adapter, settings, sources, self._registry)
            export = build_export(run.export_reference or "", variables, compose_service=self._options.compose_service)
        except DeploymentExportError as error:
            run.outcomes[-1] = StepOutcome(
                index=run.outcomes[-1].index,
                operation=OPERATION_EXPORT_DEPLOYMENT,
                status=STEP_FAILED,
                message=str(error),
            )
            return self._conclude_failure(actor, record, run)
        manifest = {
            "settings": settings,
            "sources": sources,
            "variables": [variable.model_dump() for variable in variables],
        }
        try:
            with self._db.transaction():
                self._exports.save(
                    change_set_id,
                    reference=export.reference,
                    base_revision=record["base_revision"],
                    wait_until=self._clock() + self._options.external_apply_wait,
                    manifest=manifest,
                )
                self._log_raw(_Ref(run.journal_id, change_set_id), "export", "deployment_export", export.reference)
                self._set_status(change_set_id, STATUS_AWAITING_EXTERNAL, result="awaiting external apply")
                self._audit.record(
                    self._event(
                        actor,
                        "apply.export",
                        "AwaitingExternalApply",
                        change_set_id,
                        target=self._creator_target(record),
                    )
                )
                self._runs.finish(run.run_id, RUN_FINISHED)
        except _STORE_ERRORS:
            logger.warning("recording the deployment export failed", exc_info=True)
            return self._emergency(change_set_id, run, "the export could not be recorded")
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=STATUS_AWAITING_EXTERNAL,
            journal_id=run.journal_id,
            steps=run.outcomes,
            message="deployment export created; the change counts only after the verified external apply",
            run_id=run.run_id,
            deployment_export=export,
        )

    def _hold_in_doubt(self, actor: Actor, record: Record, run: _Run) -> ApplyOutcome:
        """A timed-out handler may still write: keep lock and running state until it ends or the app restarts."""
        change_set_id = int(record["id"])
        message = (
            f"WARNING, outcome undetermined: {run.in_doubt} exceeded its operation timeout and the handler is "
            "still running; the Apply is not concluded and stays locked until the handler has ended"
        )
        try:
            with self._db.transaction():
                self._log_raw(_Ref(run.journal_id, change_set_id), "hold", "apply_lock", "operation_still_running")
                self._change_sets.set_status(change_set_id, STATUS_APPLYING, result=message)
                self._audit.record(self._event(actor, "apply.in_doubt", str(run.in_doubt), change_set_id))
        except _STORE_ERRORS:
            logger.warning("the in-doubt state of the apply could not be recorded", exc_info=True)
        threading.Thread(
            target=self._settle, args=(actor, record, run), name=f"apply-settle-{run.run_id}", daemon=True
        ).start()
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=STATUS_APPLYING,
            journal_id=run.journal_id,
            steps=self._padded(run),
            message=message,
            run_id=run.run_id,
        )

    def _settle(self, actor: Actor, record: Record, run: _Run) -> None:
        """Conclude the Apply once the handler really ended; on shutdown the next start recovers the run (43.9)."""
        while not self._adapter.wait_for_writers(1.0):
            if self._stop.is_set():
                return
        run.in_doubt = None
        try:
            with self._counted():
                self._conclude_failure(actor, record, run)
        except Exception:
            logger.exception("concluding the Apply after its handler ended failed; the lock stays until restart")

    def _conclude_failure(self, actor: Actor, record: Record, run: _Run) -> ApplyOutcome:
        """Re-read the state, detect partial execution, mark the Apply and offer reconciliation (Requirement 43.14)."""
        change_set_id = int(record["id"])
        after = self._reader.read(run.plan.logical_keys())
        outcomes = self._padded(run)
        applied = [
            step.index
            for step, outcome in zip(run.plan.steps, outcomes, strict=True)
            if self._applied(step, outcome, after)
        ]
        status = STATUS_PARTIAL if applied else STATUS_FAILED
        affected = sorted({key for outcome in outcomes if outcome.effect for key in outcome.effect.affected_keys})
        reason = run.interrupted or next((o.message for o in outcomes if o.status == STEP_FAILED or o.message), "")
        message = f"{status}: {len(applied)} of {len(run.plan.steps)} steps applied; {reason}".strip("; ")
        if affected:
            message = f"{message}; {START_WRITE_RECOVERY.format(keys=', '.join(affected))}"
        try:
            with self._db.transaction():
                self._log_raw(
                    _Ref(run.journal_id, change_set_id),
                    "refresh",
                    "actual_state",
                    f"re-determined, applied: {applied}",
                )
                for step, outcome in zip(run.plan.steps, outcomes, strict=True):
                    if outcome.status in {STEP_NOT_RUN, STEP_UNCONFIRMED}:
                        self._log_raw(_Ref(run.journal_id, change_set_id), "journal", self._label(step), outcome.status)
                self._set_status(change_set_id, status, result=message)
                self._audit.record(
                    self._event(actor, "apply.finalize", status, change_set_id, target=self._creator_target(record))
                )
                self._runs.finish(run.run_id, RUN_INTERRUPTED if run.interrupted else RUN_FINISHED, reason or None)
        except _STORE_ERRORS:
            logger.warning("concluding the failed apply failed", exc_info=True)
            return self._emergency(change_set_id, run, "the completion could not be recorded")
        self._hook(HOOK_AFTER_APPLY)
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=status,
            journal_id=run.journal_id,
            steps=outcomes,
            reconciliation_offer=True,
            message=message,
            run_id=run.run_id,
            affected_keys=affected,
        )

    def _padded(self, run: _Run) -> list[StepOutcome]:
        outcomes = list(run.outcomes)
        outcomes.extend(
            StepOutcome(
                index=step.index, operation=step.operation, status=STEP_NOT_RUN, verification=Verification.NOT_RUN
            )
            for step in run.plan.steps[len(outcomes) :]
        )
        return outcomes

    @staticmethod
    def _applied(step: PlanStep, outcome: StepOutcome, after: ActualState) -> bool:
        if outcome.status in {STEP_DONE, STEP_VERIFIED}:
            return True
        if outcome.effect is not None and outcome.effect.affected_keys:
            return True
        if not step.expected:
            return False
        if (
            step.operation == OPERATION_WRITE_START_SETTINGS
            and outcome.status == STEP_UNCONFIRMED
            and ApplyEngine._start_prefix_written(step, after)
        ):
            return True
        return all(
            after.values[key].known and matches_expected(expected, after.values[key])
            for key, expected in step.expected.items()
        )

    @staticmethod
    def _start_prefix_written(step: PlanStep, after: ActualState) -> bool:
        """A restart lost the write result: any start key that now differs from its baseline is a partial write."""
        for key in step.logical_keys:
            observed = after.values[key]
            if not observed.known:
                continue
            if key in step.before:
                changed = not observed.present or not values_equal(step.before[key], observed.value)
            else:
                changed = observed.present
            if changed:
                return True
        return False

    def _emergency(self, change_set_id: int, run: _Run, message: str) -> ApplyOutcome:
        """A protocol write failed after a side effect: record the Apply as interrupted without audit (43.22)."""
        # The re-read needs only the adapter, so it works while the database refuses writes (43.14).
        after = self._reader.read(run.plan.logical_keys())
        outcomes = self._padded(run)
        executed = any(
            self._applied(step, outcome, after) for step, outcome in zip(run.plan.steps, outcomes, strict=True)
        )
        status = STATUS_PARTIAL if executed else STATUS_FAILED
        try:
            self._change_sets.set_status(change_set_id, status, result=f"interrupted: {message}")
            self._runs.finish(run.run_id, RUN_INTERRUPTED, message)
        except sqlite3.Error:
            logger.exception("the interrupted apply could not be recorded; the next start will recover it")
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=status,
            journal_id=run.journal_id,
            steps=outcomes,
            reconciliation_offer=True,
            message=f"interrupted, reconciliation needed: {message}",
            run_id=run.run_id,
        )

    def _conclude_interrupted(self, run: Record, reason: str) -> None:
        """Recovery of one run found "running" at start: mark, release, re-read; operations are not repeated."""
        change_set_id = int(run["change_set_id"])
        record = self._load(change_set_id)
        plan = ExecutionPlan.model_validate(run["plan"]) if run["plan"] else None
        if run["kind"] != KIND_APPLY or plan is None or record["status"] not in _RUNNING_STATES:
            journal = self._run_entries(change_set_id, record["journal_id"] or "")
            if run["kind"] == KIND_COMPENSATION and self._compensation_outcome_open(journal):
                reason = f"{reason}; a compensation timed out and its outcome was never re-read"
            with self._db.transaction():
                self._runs.finish(int(run["id"]), RUN_INTERRUPTED, reason)
                self._audit.record(self._event(SYSTEM_ACTOR, "apply.recovery", f"interrupted: {reason}", change_set_id))
            return
        journal_id = record["journal_id"] or ""
        entries = self._run_entries(change_set_id, journal_id)
        outcomes = list(
            takewhile(
                lambda outcome: outcome.status != STEP_NOT_RUN,
                (self._journaled_outcome(step, entries) for step in plan.steps),
            )
        )
        if any(entry["step"] == "hold" and entry["result"] == "operation_still_running" for entry in entries):
            reason = f"{reason}; an operation was still running after its timeout and may have written"
        self._conclude_failure(SYSTEM_ACTOR, record, _Run(int(run["id"]), journal_id, plan, outcomes, reason))

    @staticmethod
    def _compensation_outcome_open(entries: list[Record]) -> bool:
        """Whether the latest compensation of the journal timed out and no later re-verification closed it."""
        start = max(
            (i for i, e in enumerate(entries) if e["step"] == "compensate" and e["result"] == STEP_PLANNED), default=-1
        )
        latest = entries[start + 1 :]
        opened = [e for e in latest if e["step"] == "hold" and e["result"] == "compensation_outcome_open"]
        return bool(opened) and not any(
            e["step"] == "reverify" and e["operation"] == opened[-1]["operation"] for e in latest
        )

    def _run_entries(self, change_set_id: int, journal_id: str) -> list[Record]:
        return [entry for entry in self._journal.entries(change_set_id) if entry["journal_id"] == journal_id]

    def _journaled_outcome(self, step: PlanStep, entries: list[Record]) -> StepOutcome:
        results = [
            entry["result"]
            for entry in entries
            if entry["step"] == "execute" and entry["operation"] == self._label(step)
        ]
        verified = any(
            entry["step"] == "verify"
            and entry["operation"] == self._label(step)
            and entry["result"] == Verification.VERIFIED.value
            for entry in entries
        )
        if STEP_DONE in results:
            status, verification = (
                (STEP_VERIFIED, Verification.VERIFIED) if verified else (STEP_DONE, Verification.NOT_OBSERVABLE)
            )
        elif STEP_FAILED in results:
            status, verification = STEP_FAILED, Verification.NOT_RUN
        elif STEP_PLANNED in results:
            status, verification = STEP_UNCONFIRMED, Verification.NOT_RUN
        else:
            status, verification = STEP_NOT_RUN, Verification.NOT_RUN
        return StepOutcome(index=step.index, operation=step.operation, status=status, verification=verification)

    # compensation

    @staticmethod
    def _compensation_condition_holds(step: PlanStep) -> bool:
        """The contract's safe condition: the alias did not exist before, and that was observed."""
        return bool(step.logical_keys) and all(step.before.get(key) == [] for key in step.logical_keys)

    def _compensation_target_unchanged(self, step: PlanStep) -> bool:
        """Read under the Apply lock: a target no longer holding what the step wrote now belongs to another writer."""
        current = self._reader.read(step.logical_keys)
        return all(
            current.values[key].known and matches_expected(step.expected.get(key), current.values[key])
            for key in step.logical_keys
        )

    def _step_was_executed(self, record: Record, step: PlanStep) -> bool:
        """Only a step the journal records as executed is compensated; a planned-only or unrun step may be foreign."""
        journal_id = record["journal_id"] or ""
        entries = self._run_entries(int(record["id"]), journal_id)
        return self._journaled_outcome(step, entries).status in {STEP_DONE, STEP_VERIFIED}

    def _compensate_locked(
        self, actor: Actor, record: Record, plan: ExecutionPlan, step: PlanStep
    ) -> tuple[StepOutcome, Callable[[], None] | None]:
        """Run the compensation once; after a timeout the affected state is re-read once the handler has ended.

        After a timeout the second value is a re-verification, run once the handler has ended and before the lock is
        released; the returned outcome is not final until then.
        """
        change_set_id = int(record["id"])
        journal_id = record["journal_id"] or ""
        compensation = step.compensation or {}
        label = f"{step.index:02d}:{compensation['operation']}"
        try:
            with self._db.transaction():
                self._audit.record(self._event(actor, "apply.compensate", compensation["operation"], change_set_id))
                self._log_raw(_Ref(journal_id, change_set_id), "compensate", label, STEP_PLANNED)
        except _STORE_ERRORS as error:
            message = "audit or journal not writable; the compensation was not performed"
            raise ApplyError("journal_write_failed", message) from error
        call = OperationCall(
            operation=compensation["operation"],
            parameters=compensation["parameters"],
            role=Role.ADMINISTRATOR,
            grant=ApplyGrant(change_set_id=change_set_id, plan_id=plan.plan_id),
        )
        result = self._adapter.run_operation(call)
        done = result.status is OperationStatus.SUCCEEDED
        text = (
            "" if done else sanitize_message(f"{result.functional_error or result.technical_error}: {result.message}")
        )
        if result.status is OperationStatus.TIMED_OUT:
            text = f"{text}; the compensation handler may still write, the Apply lock stays held until it ends"
        outcome = StepOutcome(
            index=step.index,
            operation=compensation["operation"],
            status=STEP_DONE if done else STEP_FAILED,
            message=text,
        )
        try:
            self._log_raw(_Ref(journal_id, change_set_id), "compensate", label, outcome.status, text or None)
        except _STORE_ERRORS as error:
            message = "the result of the compensation could not be recorded"
            raise JournalWriteError(message) from error
        if result.status is not OperationStatus.TIMED_OUT:
            return outcome, None
        ref = _Ref(journal_id, change_set_id)
        try:
            self._log_raw(ref, "hold", label, "compensation_outcome_open")
        except _STORE_ERRORS:
            logger.warning("the open compensation outcome could not be journaled", exc_info=True)
        outcome = outcome.model_copy(
            update={"message": f"{outcome.message}; the outcome stays undetermined until the state was re-read"}
        )

        def deferred() -> StepOutcome:
            try:
                return self._reverified_compensation(ref, label, step, outcome)
            except Exception:
                try:
                    self._log_raw(ref, "reverify", label, Verification.NOT_OBSERVABLE.value, "re-verification failed")
                except _STORE_ERRORS:
                    logger.warning("the failed re-verification could not be journaled", exc_info=True)
                raise

        return outcome, deferred

    def _reverified_compensation(self, ref: _Ref, label: str, step: PlanStep, outcome: StepOutcome) -> StepOutcome:
        """Re-read the compensated keys after a timed-out handler ended and journal the result separately."""
        verification, text = Verification.NOT_OBSERVABLE, "the state could not be re-read after the timeout"
        try:
            current = self._reader.read(step.logical_keys)
            observed = {key: current.values[key] for key in step.logical_keys}
            if all(value.known for value in observed.values()):
                restored = all(matches_expected(step.before.get(key), value) for key, value in observed.items())
                verification = Verification.VERIFIED if restored else Verification.MISMATCH
                text = (
                    "the compensation took effect after the timeout"
                    if restored
                    else "the compensation did not take effect after the timeout"
                )
        except Exception:
            logger.warning("re-reading the state after the compensation timeout failed", exc_info=True)
        try:
            error = None if verification is Verification.VERIFIED else text
            self._log_raw(ref, "reverify", label, verification.value, error)
        except _STORE_ERRORS:
            logger.warning("the compensation re-verification could not be journaled", exc_info=True)
        status = STEP_DONE if verification is Verification.VERIFIED else STEP_FAILED
        return outcome.model_copy(update={"status": status, "verification": verification, "message": text})

    # AwaitingExternalApply

    def _awaiting(self, change_set_id: int) -> tuple[Record, Record]:
        record = self._load(change_set_id)
        stored = self._exports.get(change_set_id)
        if record["status"] != STATUS_AWAITING_EXTERNAL or stored is None:
            raise ApplyError("status_conflict", f"change set {change_set_id} is not waiting for an external apply")
        return record, stored

    @staticmethod
    def _differs(running: ActualState, key: str, expected: Any) -> bool:
        observed = running.values[key]
        return observed.known and not values_equal(expected, observed.value)

    @staticmethod
    def _running_observable(running: ActualState, settings: dict[str, Any]) -> bool:
        return all(running.values[key].known for key in settings)

    @staticmethod
    def _running_matches(running: ActualState, settings: dict[str, Any]) -> bool | None:
        verdicts = []
        for key, expected in settings.items():
            observed = running.values[key]
            verdicts.append(None if not observed.known else values_equal(expected, observed.value))
        if any(verdict is False for verdict in verdicts):
            return False
        return None if any(verdict is None for verdict in verdicts) else True

    def _drift_outside(self, exported: set[str]) -> list[str]:
        """Settings that differ from the last approved state and are not part of the export (Requirement 42.15)."""
        desired = {key: value for key, value in snapshot_values(self._desired.latest()).items() if key not in exported}
        actual = self._reader.read(desired)
        return sorted(
            key
            for key, value in desired.items()
            if actual.values[key].known and not values_equal(value, actual.values[key].value)
        )

    def _service_states(self) -> dict[str, str]:
        result = self._adapter.run_operation(OperationCall(operation="read-service-status", role=Role.READ_ONLY))
        if result.status is not OperationStatus.SUCCEEDED:
            return {}
        return {entry.service: entry.state for entry in result.data}

    @staticmethod
    def _container_text(known: bool, confirmed: bool) -> str:
        if confirmed:
            return "confirmed"
        return "mismatch" if known else "unknown"

    @staticmethod
    def _adopted_text(key: str, expected: Any, services: dict[str, str]) -> str:
        if not key.startswith("services."):
            return "not observable"
        state = services.get(key.split(".")[1], "unknown")
        if state == "unknown":
            return "unknown"
        return "adopted" if (state == "active") == bool(expected) else "not adopted"

    def _finalize_external(self, actor: Actor, record: Record, settings: dict[str, Any]) -> ApplyOutcome:
        change_set_id = int(record["id"])
        items = self._change_sets.items(change_set_id)
        journal_id = record["journal_id"] or ""
        with self._db.transaction():
            # BEGIN IMMEDIATE serializes concurrent finalizers; the loser sees the new status here.
            current = self._load(change_set_id)
            latest = self._desired.latest()
            if current["status"] != STATUS_AWAITING_EXTERNAL or current["base_revision"] != self._revision(latest):
                raise ApplyError("status_conflict", f"change set {change_set_id} has already been completed")
            revision = self._desired.append(
                "apply",
                actor.name,
                self._payload_after(latest, items),
                base_revision=record["base_revision"],
                change_set_id=change_set_id,
            )
            for key in sorted(settings):
                self._log_raw(_Ref(journal_id, change_set_id), "verify", f"running:{key}", Verification.VERIFIED.value)
            self._log_raw(_Ref(journal_id, change_set_id), "finalize", "desired_state_snapshot", f"revision {revision}")
            self._set_status(change_set_id, STATUS_SUCCEEDED, result="external apply verified")
            self._audit.record(
                self._event(
                    actor, "apply.finalize", STATUS_SUCCEEDED, change_set_id, target=self._creator_target(record)
                )
            )
        self._hook(HOOK_AFTER_APPLY)
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=STATUS_SUCCEEDED,
            journal_id=journal_id,
            steps=[],
            snapshot_revision=revision,
            message="the running configuration confirms the export",
        )

    def _external_result(self, actor: Actor, record: Record, status: str, reason: str, keys: list[str]) -> ApplyOutcome:
        change_set_id = int(record["id"])
        journal_id = record["journal_id"] or ""
        message = f"{status}: {reason}" + (f" ({', '.join(keys)})" if keys else "")
        with self._db.transaction():
            # Same guard as in `_finalize_external`: a stale failure must not overwrite a completed Change_Set.
            current = self._load(change_set_id)
            if current["status"] != STATUS_AWAITING_EXTERNAL or current["base_revision"] != record["base_revision"]:
                raise ApplyError("status_conflict", f"change set {change_set_id} has already been completed")
            self._log_raw(_Ref(journal_id, change_set_id), "verify", "running_configuration", status, reason)
            self._set_status(change_set_id, status, result=message)
            self._audit.record(
                self._event(actor, "apply.finalize", status, change_set_id, target=self._creator_target(record))
            )
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=status,
            journal_id=journal_id,
            steps=[],
            reconciliation_offer=status in {STATUS_PARTIAL, STATUS_FAILED},
            message=message,
        )

    # bookkeeping

    def _load(self, change_set_id: int) -> Record:
        record = self._change_sets.get(change_set_id)
        if record is None:
            raise ApplyError("change_set_not_found", f"change set {change_set_id} does not exist")
        return record

    def _set_status(
        self, change_set_id: int, new_status: str, *, result: str | None = None, journal_id: str | None = None
    ) -> None:
        current = self._load(change_set_id)["status"]
        if new_status not in TRANSITIONS.get(current, frozenset()):
            raise ApplyError("invalid_transition", f"transition from {current} to {new_status} is not allowed")
        self._change_sets.set_status(change_set_id, new_status, result=result, journal_id=journal_id)
        logger.info("change set status change_set_id=%d from=%s to=%s", change_set_id, current, new_status)

    def _require(self, actor: Actor, permission: str, action: str, change_set_id: int | None = None) -> None:
        try:
            self._permissions.require(actor, permission)
        except PermissionDeniedError:
            known = change_set_id is not None and self._change_sets.get(change_set_id) is not None
            self._audit.record(self._event(actor, action, "denied", change_set_id if known else None))
            raise

    def _require_not_blocked(
        self, actor: Actor, action: str, change_set_id: int, *, connected_only: bool = False
    ) -> None:
        try:
            if connected_only:
                self._staging.require_connected()
            else:
                self._staging.require_not_blocked(change_set_id)
        except StagingError as error:
            self._audit.record(self._event(actor, action, f"rejected: {error.code}", change_set_id))
            raise

    def _refused(self, actor: Actor, action: str, change_set_id: int, code: str, detail: str) -> ApplyError:
        self._audit.record(self._event(actor, action, f"rejected: {code}", change_set_id))
        return ApplyError(code, f"{code}: {detail}")

    @staticmethod
    def _event(
        actor: Actor, action: str, result: str, change_set_id: int | None, *, target: str | None = None
    ) -> AuditEvent:
        """The confirmer is the actor; the creator of the Change_Set is named in the target (Requirement 26.2)."""
        return AuditEvent(
            actor=actor.name,
            action=action,
            result=result,
            target=target or (f"change_set:{change_set_id}" if change_set_id is not None else None),
            source_ip=actor.source_ip,
            change_set_id=change_set_id,
        )

    @staticmethod
    def _revision(latest: Record | None) -> int | None:
        return None if latest is None else int(latest["revision"])

    @staticmethod
    def _creator_target(record: Record) -> str:
        return f"change_set:{record['id']};creator:{record['creator']}"

    def _void(self, actor: Actor, change_set_id: int, reason: str) -> NoReturn:
        with self._db.transaction():
            self._set_status(change_set_id, STATUS_STAGED)
            self._audit.record(self._event(actor, "apply.void", reason, change_set_id))
        raise ConfirmationVoidError(reason)

    def _conflicted(self, actor: Actor, assessment: _Assessment, run_id: int) -> ApplyOutcome:
        record = assessment.record
        change_set_id = int(record["id"])
        journal_id = _new_journal_id(change_set_id)
        message = "; ".join(conflict.detail for conflict in assessment.conflicts)
        with self._db.transaction():
            self._set_status(change_set_id, STATUS_APPLYING, journal_id=journal_id)
            for conflict in assessment.conflicts:
                self._log_raw(
                    _Ref(journal_id, change_set_id),
                    "conflict_detection",
                    conflict.key or "base_revision",
                    conflict.kind,
                    conflict.detail,
                )
            self._set_status(change_set_id, STATUS_CONFLICTED, result=message)
            self._audit.record(
                self._event(actor, "apply.conflict", message, change_set_id, target=self._creator_target(record))
            )
            self._runs.finish(run_id, RUN_FINISHED, "conflicted")
        return ApplyOutcome(
            change_set_id=change_set_id,
            status=STATUS_CONFLICTED,
            journal_id=journal_id,
            steps=[],
            message=message,
            run_id=run_id,
        )

    def _management_backup(self, actor: Actor, change_set_id: int, plan: ExecutionPlan) -> str | None:
        """The Management_Backup before Execute of a Container_Recreate Apply (Requirement 46.8)."""
        if not plan.requires_management_backup:
            return None
        backup = self._options.management_backup
        if backup is None:
            raise self._refused(
                actor, "apply.confirm", change_set_id, "management_backup_unavailable", "no backup service"
            )
        try:
            result = backup()
        except Exception as error:
            logger.warning("the Management_Backup before the apply failed", exc_info=True)
            raise self._refused(
                actor, "apply.confirm", change_set_id, "management_backup_failed", type(error).__name__
            ) from error
        path = getattr(result, "path", None)
        return getattr(path, "name", "created")

    def _store_snapshot(self, change_set_id: int, state: ActualState) -> None:
        """The configuration snapshot of the affected configuration; secrets are not part of it (Requirement 43.10)."""
        values = {key: value for key, value in state.known().items() if not self._sensitive(key)}
        unknown = [key for key in state.unknown_keys() if not self._sensitive(key)]
        payload = {
            "schema": SNAPSHOT_SCHEMA,
            "captured_at": state.read_at.isoformat(),
            "source": "simulated" if state.simulated else "adapter",
            "values": values,
            "unknown": unknown,
        }
        content = json.dumps(payload, sort_keys=True).encode()
        self._snapshots.add(change_set_id, SNAPSHOT_FILE, content, hashlib.sha256(content).hexdigest(), encrypted=False)

    def _sensitive(self, key: str) -> bool:
        return self._registry.lookup(key)[0].sensitive

    def _log_raw(self, ref: _Ref, kind: str, operation: str, result: str, error: str | None = None) -> None:
        self._journal.append(JournalEntry(ref.journal_id, ref.change_set_id, kind, operation, result, error))
        self._options.progress()

    def _log(self, journal_id: str, change_set_id: int, kind: str, step: PlanStep, outcome: StepOutcome) -> None:
        error = None if outcome.verification is Verification.VERIFIED else (outcome.message or None)
        result = outcome.verification.value if kind in {"verify", "reverify"} else outcome.status
        self._log_raw(_Ref(journal_id, change_set_id), kind, self._label(step), result, error)

    @staticmethod
    def _label(step: PlanStep) -> str:
        return f"{step.index:02d}:{step.operation}"

    def _recheck(self, actor: Actor, action: str, change_set_id: int, allowed: set[str]) -> Record:
        """Read the Change_Set again once the lock is held; a status changed meanwhile refuses the run."""
        record = self._load(change_set_id)
        if record["status"] not in allowed:
            raise self._refused(actor, action, change_set_id, "status_conflict", record["status"])
        return record

    def _acquire(self, actor: Actor, change_set_id: int, plan_id: str, kind: str) -> int:
        if self._stop.is_set():
            raise ApplyError("shutting_down", "the management app is shutting down")
        try:
            with self._db.transaction():
                run_id = self._runs.start(
                    self._options.instance, change_set_id, kind=kind, plan_id=plan_id, confirmer=actor.name
                )
                self._audit.record(self._event(actor, "apply.lock", "acquired", change_set_id))
        except ApplyRunBusyError:
            self._audit.record(self._event(actor, "apply.lock", "rejected: apply_busy", change_set_id))
            raise ApplyBusyError from None
        logger.info("apply lock acquired change_set_id=%d kind=%s run_id=%d", change_set_id, kind, run_id)
        return run_id

    def _release(self, run_id: int, state: str, note: str | None) -> None:
        """Release the Apply lock if the run still holds it; never raises."""
        try:
            run = self._runs.get(run_id)
            if run is not None and run["state"] == "running":
                self._runs.finish(run_id, state, note)
        except sqlite3.Error:
            logger.exception("releasing the apply lock failed")

    def _release_after_writers(
        self, run_id: int, state: str, note: str | None, before_release: Callable[[], StepOutcome] | None = None
    ) -> StepOutcome | None:
        """Release the lock now if no writing handler runs, otherwise as soon as the last one has ended.

        Returns the result of ``before_release`` when it ran synchronously.
        """
        if self._adapter.wait_for_writers(0):
            result = None
            try:
                if before_release is not None:
                    result = before_release()
            except Exception:
                logger.exception("the deferred re-verification failed; the lock is released")
            finally:
                self._release(run_id, state, note)
            return result
        threading.Thread(
            target=self._release_when_idle,
            args=(run_id, state, note, before_release),
            name=f"apply-release-{run_id}",
            daemon=True,
        ).start()
        return None

    def _release_when_idle(
        self, run_id: int, state: str, note: str | None, before_release: Callable[[], StepOutcome] | None = None
    ) -> None:
        while not self._adapter.wait_for_writers(1.0):
            if self._stop.is_set():
                return
        with self._counted():
            try:
                if before_release is not None:
                    before_release()
            except Exception:
                logger.exception("the deferred re-verification failed; the lock is released")
            finally:
                self._release(run_id, state, note)

    @contextmanager
    def _counted(self) -> Iterator[None]:
        with self._active_lock:
            self._active += 1
        try:
            yield
        finally:
            with self._active_lock:
                self._active -= 1
                self._active_lock.notify_all()

    def _hook(self, trigger: str) -> None:
        """Ask the drift detection for a check before and after an Apply (Requirement 44.10); failures are logged."""
        if self._options.drift_hook is None:
            return
        try:
            self._options.drift_hook(trigger)
        except Exception:
            logger.warning("the drift check %s failed", trigger, exc_info=True)


__all__ = ["SYSTEM_ACTOR", "ApplyDependencies", "ApplyEngine", "ApplyOptions"]
