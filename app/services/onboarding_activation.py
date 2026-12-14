#!/usr/bin/env python3
#
# app/services/onboarding_activation.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Wizard activation on the existing apply path (design 9, decisions D3, D6).

The wizard writes no settings of its own and has no second apply engine. Initial provisioning (no desired-state
snapshot yet) writes the DMS start files through the start writer and then waits for the executor to start DMS; a
start-parameter change on an installation with a snapshot is staged as a Change_Set and runs through the
Apply_Engine. A written file is never a success: only observed running values mark the activation verified,
and nothing here starts a container.

STARTING means the start values are applied and the executor's observation is pending: the wizard checks run only
once ``read-state`` reports DMS running, a reported failure state is FAILED, and no answer keeps STARTING.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NoReturn

from app.adapters.registry import real_adapter_spec
from app.adapters.v17.start_set import SSL_TYPE_MANUAL, check_consistency, render_start_set, v17_start_settings
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent, DesiredStateRepository, SettingsRepository, utc_now
from app.services.dms_start_writer import DmsStartWriter, StartPlan, StartWriteError, WriterDirectories
from app.services.onboarding import OnboardingError, OnboardingStep
from app.services.onboarding_progress import ActivationProgress, Display, build_progress, ready_for_login, record_checks
from app.services.onboarding_tls import TlsMode
from app.services.onboarding_verification import (
    OBSERVABLE_VARIABLES,
    Check,
    CheckName,
    CheckResult,
    DeploymentObservation,
    ProbeError,
    ProbeTarget,
    VerificationExpectation,
    VerificationReport,
    verify_deployment,
)
from app.services.ports import Actor, PermissionDeniedError
from app.services.staging import PERMISSION_APPLY, ChangeSetView, StagingService

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from app.audit.service import AuditLog
    from app.auth.service import AuthService, Principal
    from app.db.sqlite.connection import Database
    from app.services.onboarding import OnboardingService
    from app.settings.registry import SettingScalar

SETTING_KEY = "onboarding.activation"
OPERATION = "start-dms"
# Audit actor of the activation monitor; it is no user, so it can never log in or hold a permission.
MONITOR_ACTOR = "system:activation-monitor"
# Invalidation hint on the event stream; browsers then read the stored progress again.
ACTIVATION_EVENT = "onboarding.activation"
ACTIVATION_MONITOR_SECONDS = 1.0
# Probe pacing follows the start window: first interval window/60 (min 2 s), backoff 1.5 up to window/10.
MIN_PROBE_INTERVAL = 2.0
_BACKOFF = 1.5
_INTERVAL_DIVISOR = 60
_CAP_DIVISOR = 10
_NOT_VERIFIABLE = ("not_activated",)
RETRYABLE_REFUSAL = "actual_incomplete"


class ActivationState(StrEnum):
    NOT_ACTIVATED = "not_activated"
    STARTING = "starting"
    VERIFIED = "verified"
    FAILED = "failed"


class ActivationErrorCode(StrEnum):
    SESSION_REQUIRED = "session_required"
    NOT_CONFIRMED = "not_confirmed"
    USE_CHANGE_SET = "use_change_set"
    VALIDATION_FAILED = "validation_failed"
    ARTIFACT_UNWRITABLE = "artifact_unwritable"
    VERSION_MISMATCH = "version_mismatch"
    NOT_GENERATED = "not_generated"
    ALREADY_VERIFIED = "already_verified"
    STAGING_UNAVAILABLE = "staging_unavailable"


_ERROR_TEXT = {
    ActivationErrorCode.SESSION_REQUIRED: (
        "Setup actions need a logged-in administrator session, not a token",
        "session",
        "Log in to the web interface as an administrator and run the setup there.",
    ),
    ActivationErrorCode.NOT_CONFIRMED: (
        "The wizard has not reached the confirmed summary",
        "setup summary",
        "Go back to the summary step of the setup and press 'Set up and start the mail server'.",
    ),
    ActivationErrorCode.USE_CHANGE_SET: (
        "A configuration already exists, so the wizard no longer writes the start files",
        "desired state",
        "Change start settings through the Changes page; they run through review and apply.",
    ),
    ActivationErrorCode.VALIDATION_FAILED: (
        "The wizard values do not form a valid mail server configuration",
        "wizard values",
        "Go back to the identity step and correct the hostname and mail domain.",
    ),
    ActivationErrorCode.ARTIFACT_UNWRITABLE: (
        "The start files could not be written",
        "managed directory",
        "Check that the configured staging directory exists and is writable by the manager, then retry.",
    ),
    ActivationErrorCode.VERSION_MISMATCH: (
        "The declared DMS release does not match this manager",
        "DMS version and image digest",
        "Deploy the DMS image this manager release ships with, then press 'Try again'.",
    ),
    ActivationErrorCode.ALREADY_VERIFIED: (
        "The activation is already verified",
        "activation",
        "Continue setup; starting another activation check is not needed.",
    ),
    ActivationErrorCode.NOT_GENERATED: (
        "The start files were not written yet",
        "activation",
        "Press 'Set up and start the mail server' first.",
    ),
    ActivationErrorCode.STAGING_UNAVAILABLE: (
        "Staging of start changes is not available in this deployment",
        "change staging",
        "Use the Changes page of a fully configured installation.",
    ),
}


class ActivationError(Exception):
    """A refused activation action; cause, affected value and correction are separate so a page can show each."""

    def __init__(self, code: ActivationErrorCode, message: str = "", value: str = "", correction: str = "") -> None:
        cause, default_value, default_correction = _ERROR_TEXT[code]
        self.code = code
        self.cause = message or cause
        self.value = value or default_value
        self.correction = correction or default_correction
        self.message = f"{self.cause} ({self.value}). {self.correction}"
        super().__init__(self.message)


@dataclass(frozen=True)
class RunningFacts:
    """What was observed in the running DMS: start variables by name, None for a value that cannot be read."""

    variables: Mapping[str, str | None]
    smtp: bool | None
    imap: bool | None


@dataclass(frozen=True)
class ActivationStatus:
    state: ActivationState
    restart_required: bool
    operation: str
    previous_saved: bool
    previous_sha256: str | None
    artifact_sha256: str | None
    mismatches: tuple[str, ...]
    unknown: tuple[str, ...]
    message: str
    checks: tuple[Check, ...] = ()
    hostname: str | None = None
    mail_domain: str | None = None
    tls_trusted: bool | None = None


class LoginOutcome(StrEnum):
    """The result of one fresh postmaster login check; only VERIFIED means the whole activation was confirmed."""

    VERIFIED = "verified"
    LOGIN_ACCEPTED = "login_accepted"
    REFUSED = "refused"
    REJECTION_FAILED = "rejection_failed"
    UNREACHABLE = "unreachable"
    PROBE_ERROR = "probe_error"
    NOT_MEASURED = "not_measured"


# The checks that need the postmaster password; without it they stay unknown and never pass.
_LOGIN_CHECKS = frozenset({CheckName.AUTH_ACCEPTED.value, CheckName.AUTH_REJECTED.value, CheckName.POSTMASTER.value})


@dataclass(frozen=True)
class _Evaluation:
    record: dict[str, Any]
    probe_failed: bool = False
    awaiting_dms: bool = False


type Probe = Callable[[], RunningFacts | None]
type DeploymentProbe = Callable[[ProbeTarget], DeploymentObservation | None]


def _aware_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class ActivationOptions:
    """The artifact directory plus optional staging (change-set path), a probe of the running DMS and a clock."""

    artifact_dir: Path
    staging: StagingService | None = None
    probe: Probe | None = None
    clock: Callable[[], Any] = utc_now
    deployment_probe: DeploymentProbe | None = None
    not_measured: frozenset[CheckName] = frozenset()
    grace_seconds: float = 300.0
    endpoint: str = "the mail server"
    declared_version: str | None = None
    declared_digest: str | None = None
    tls_dir: Path | None = None
    manager_secrets_dir: Path | None = None
    config_dir: Path | None = None
    verification_time: Callable[[], datetime] = _aware_now
    # Called once the activation is verified; returns None when the starting point exists, else the refusal code.
    on_verified: Callable[[Actor, str, str | None], str | None] | None = None
    # `read-state dms` of the executor; None means the executor cannot be asked (no executor on this host).
    dms_state: Callable[[], Mapping[str, Any] | None] | None = None


class ActivationService:
    def __init__(
        self,
        database: Database,
        auth: AuthService,
        audit: AuditLog,
        onboarding: OnboardingService,
        options: ActivationOptions,
    ) -> None:
        self._db = database
        self._auth = auth
        self._audit = audit
        self._onboarding = onboarding
        self._snapshots = DesiredStateRepository(database, options.clock)
        self._writer = DmsStartWriter(
            WriterDirectories(options.artifact_dir, options.tls_dir, options.manager_secrets_dir, options.config_dir),
            setup_completed=lambda: self._snapshots.latest() is not None,
        )
        self._staging = options.staging
        self._probe = options.probe
        self._options = options
        self._settings = SettingsRepository(database, options.clock)
        self._login: tuple[str, str | None] | None = None
        self._measuring = threading.Lock()

    def generate(self, principal: Principal) -> ActivationStatus:
        """Validate the confirmed input, write the DMS start files and wait for DMS to pick them up."""
        action = "onboarding.activation.generate"
        self._gate(principal, action, apply=True)
        if self._snapshots.latest() is not None:
            self._deny(principal, action, ActivationErrorCode.USE_CHANGE_SET)
        self._require_onboarding_owner(principal, action)
        variables = self._validated(principal, action)
        self._require_declared_release(principal, action)
        record = self._load() or {}
        text = render_start_set(variables)
        plan = self._plan(principal, variables)
        try:
            self._writer.write(plan)
        except StartWriteError as error:
            target = str(self._options.artifact_dir)
            failure = {
                "state": ActivationState.FAILED.value,
                "reason": str(error),
                "failed_stage": "configuration_written",
            }
            self._store({**record, **failure, "target": target})
            self._record(principal, action, "failed: artifact not written")
            raise ActivationError(ActivationErrorCode.ARTIFACT_UNWRITABLE, str(error), target) from error
        progress = self._onboarding.progress(principal)
        self._login = self._onboarding.postmaster_login(principal)
        self._store(
            {
                "state": ActivationState.STARTING.value,
                "expected": dict(variables),
                "artifact_sha256": _sha(text),
                "previous_text": None,
                "reason": "",
                "mismatches": [],
                "unknown": [],
                "written_at": self._options.verification_time().isoformat(),
                "window_started_at": self._options.verification_time().isoformat(),
                "retries": 0,
                "probe": {},
                "login_refused": False,
                "self_signed": plan.self_signed,
                "tls_trusted": bool(progress.tls and progress.tls.production_ready),
                "hostname": None if progress.identity is None else progress.identity.hostname,
                "mail_domain": None if progress.identity is None else progress.identity.mail_domain,
                "not_measured": sorted(name.value for name in self._options.not_measured),
                "authorized_by": _authorization(principal),
            }
        )
        self._record(principal, action, ActivationState.STARTING.value)
        return self._status(self._load())

    def status(self, principal: Principal) -> ActivationStatus:
        self._gate(principal, "onboarding.activation.status", apply=False)
        return self._status(self._load())

    def setup_finished(self) -> bool:
        """Whether the stored activation is verified; reads the record only and takes no principal."""
        record = self._load()
        return record is not None and record.get("state") == ActivationState.VERIFIED.value

    def starting_point_refusal(self, principal: Principal) -> str | None:
        """The code that kept the starting point back after the verified setup, else None."""
        self._gate(principal, "onboarding.activation.starting_point", apply=False)
        record = self._load()
        return None if record is None else record.get("starting_point_refused")

    def _settle(self, actor: Actor, before: str | None, *, recorder: str | None = None) -> None:
        """The transition to verified creates the starting point once; a refusal is stored, never hidden."""
        hook = self._options.on_verified
        record = self._load()
        if hook is None or record is None or record.get("state") != ActivationState.VERIFIED.value:
            return
        previous = record.get("starting_point_refused")
        # An incomplete reading is no verdict on the setup: every later settle tries the starting point again.
        if (before == ActivationState.VERIFIED.value or previous) and previous != RETRYABLE_REFUSAL:
            return
        address = str(record.get("expected", {}).get("POSTMASTER_ADDRESS", ""))
        refused = hook(actor, address, recorder)
        if not refused:
            if previous:
                self._store({**record, "starting_point_refused": None})
            return
        if refused != previous:
            self._store({**record, "starting_point_refused": refused})
            action = "onboarding.activation.starting_point"
            if recorder is None:
                event = AuditEvent(actor.name, action, f"refused: {refused}", "onboarding", actor.source_ip)
            else:
                result = f"refused: {refused}; authorized by {actor.name}"
                event = AuditEvent(recorder, action, result, "onboarding", None)
            self._audit.record(event)

    def previous_artifact(self, principal: Principal) -> str | None:
        """The artifact text that was replaced, for the rollback instruction; None when there was none."""
        self._gate(principal, "onboarding.activation.previous", apply=False)
        self._require_onboarding_owner(principal, "onboarding.activation.previous", refresh=False)
        record = self._load()
        return None if record is None else record.get("previous_text")

    def activate(self, principal: Principal) -> ActivationProgress:
        """The wizard's one primary action: confirm the reviewed summary and write the start files."""
        action = "onboarding.activation.activate"
        self._gate(principal, action, apply=True)
        self._require_onboarding_owner(principal, action)
        record = self._load()
        if record is not None and record.get("state") in (
            ActivationState.STARTING.value,
            ActivationState.VERIFIED.value,
        ):
            return self.progress(principal)
        try:
            current = self._onboarding.progress(principal)
        except OnboardingError:
            self._deny(principal, action, ActivationErrorCode.NOT_CONFIRMED)
        if current.step is OnboardingStep.SUMMARY:
            self._onboarding.confirm(principal)
        self.generate(principal)
        return self.progress(principal)

    def progress(self, principal: Principal) -> ActivationProgress:
        """The stored stages; reads only, the activation monitor (``advance``) runs the measurements."""
        self._gate(principal, "onboarding.activation.progress", apply=True)
        self._require_onboarding_owner(principal, "onboarding.activation.progress", refresh=False)
        return self._progress_of(self._load())

    def _progress_of(self, record: dict[str, Any] | None) -> ActivationProgress:
        return build_progress(
            record,
            endpoint=self._options.endpoint,
            display=Display(login_needed=self._login_needed(record)),
            window_seconds=self._options.grace_seconds,
            window_remaining=self._window_remaining(record),
        )

    def advance(self) -> bool:
        """Run one due measurement; return whether the visible progress changed.

        The step runs under the authorizing user's current permissions and is audited as ``MONITOR_ACTOR``.
        """
        if not self._measuring.acquire(blocking=False):
            return False
        try:
            claimed = self._claim()
            if claimed is None:
                return False
            record, actor = claimed
            before = record.get("state")
            previous_version = self._progress_of(record).version
            stored, committed = self._measure(record)
            state_changed = committed and stored["state"] != before
            if state_changed:
                result = f"{stored['state']}; authorized by {actor.name}"
                event = AuditEvent(MONITOR_ACTOR, "onboarding.activation.measure", result, "onboarding", None)
                self._audit.record(event)
            if committed:
                self._settle(actor, before, recorder=MONITOR_ACTOR)
            return self._progress_of(self._load() or stored).version != previous_version
        finally:
            self._measuring.release()

    def _claim(self) -> tuple[dict[str, Any], Actor] | None:
        """Take the due measurement for this process; the lease keeps other server workers off it."""
        with self._db.transaction():
            record = self._load()
            if record is None or not self._due(record):
                return None
            actor = self._authorizer(record)
            if actor is None:
                return None
            lease = self._options.verification_time() + timedelta(seconds=self._options.grace_seconds / _CAP_DIVISOR)
            record = {**record, "probe": {**(record.get("probe") or {}), "next_at": lease.isoformat()}}
            self._store(record)
        return record, actor

    def _authorizer(self, record: dict[str, Any]) -> Actor | None:
        """The user who started this activation, while that user still holds both permissions; never a stand-in."""
        authorized = record.get("authorized_by") or {}
        name = authorized.get("name")
        if not isinstance(name, str) or not name:
            return None
        actor = Actor(name, None)
        return actor if self.may_follow(actor) else None

    def may_follow(self, actor: Actor) -> bool:
        """Whether the session can read activation progress and may receive its invalidation hint."""
        try:
            self._auth.require(actor, PERMISSION_SETTINGS)
            self._auth.require(actor, PERMISSION_APPLY)
        except PermissionDeniedError:
            return False
        return True

    def login_needed(self, principal: Principal) -> bool:
        """Whether the postmaster password must be entered again; reads the stored record, measures nothing."""
        self._gate(principal, "onboarding.activation.login_needed", apply=False)
        self._require_onboarding_owner(principal, "onboarding.activation.login_needed", refresh=False)
        return self._login_needed(self._load())

    def check_postmaster_login(self, principal: Principal, password: str) -> LoginOutcome:
        """One fresh login check with a password the user just typed; it is used for this call only and never kept."""
        action = "onboarding.activation.postmaster_login"
        self._gate(principal, action, apply=True)
        self._require_onboarding_owner(principal, action)
        record = self._load()
        if not self._measurable(record) or record is None:
            self._deny(principal, action, ActivationErrorCode.NOT_GENERATED)
        with self._measuring:
            record = self._load() or record
            if not self._measurable(record):
                self._deny(principal, action, ActivationErrorCode.NOT_GENERATED)
            address = str(record.get("expected", {}).get("POSTMASTER_ADDRESS", ""))
            started = record.get("state")
            evaluation = self._evaluate(record, (address, password))
            outcome = _login_outcome(evaluation)
            candidate = None
            if outcome is LoginOutcome.VERIFIED:
                candidate = {**evaluation.record, "login_refused": False}
            elif outcome is LoginOutcome.REFUSED:
                candidate = _refused(record, evaluation.record)
            elif evaluation.record["login_proven"]:
                candidate = {**record, "login_proven": True, "login_refused": False}
            committed = self._compare_and_store(record, candidate)
            if committed:
                if outcome is LoginOutcome.VERIFIED:
                    self._login = None
                self._settle(principal.actor, started)
            else:
                outcome = LoginOutcome.NOT_MEASURED
        self._record(principal, action, outcome.value)
        return outcome

    def retry(self, principal: Principal) -> ActivationProgress:
        """Run the failed stage again and re-prove every check; only a failed activation gets a new, counted window."""
        action = "onboarding.activation.retry"
        self._gate(principal, action, apply=True)
        self._require_onboarding_owner(principal, action)
        record = self._load()
        if record is None or record.get("state") in (None, *_NOT_VERIFIABLE):
            self._deny(principal, action, ActivationErrorCode.NOT_GENERATED)
        if record.get("state") == ActivationState.VERIFIED.value:
            self._deny(principal, action, ActivationErrorCode.ALREADY_VERIFIED)
        if record.get("failed_stage") == "configuration_written":
            self._store({**record, "failed_stage": None})
            self.generate(principal)
        else:
            was_failed = record.get("state") == ActivationState.FAILED.value
            now = self._options.verification_time().isoformat()
            fresh = {
                **record,
                "state": ActivationState.STARTING.value,
                "mismatches": [],
                "unknown": [],
                "checks": [],
                "probe": {},
                "login_proven": False,
                "login_refused": False,
                "starting_point_refused": None,
                "authorized_by": _authorization(principal),
            }
            if was_failed:
                fresh |= {"window_started_at": now, "retries": int(record.get("retries", 0)) + 1}
            self._store(fresh)
            self._record(principal, action, ActivationState.STARTING.value)
        return self.progress(principal)

    def verify(self, principal: Principal) -> ActivationStatus:
        """Measure now and compare with the generated start values; only a full match is VERIFIED."""
        action = "onboarding.activation.verify"
        self._gate(principal, action, apply=True)
        self._require_onboarding_owner(principal, action)
        record = self._load()
        if record is None or record.get("state") in (None, *_NOT_VERIFIABLE) or record.get("failed_stage"):
            self._deny(principal, action, ActivationErrorCode.NOT_GENERATED)
        with self._measuring:
            record = self._load() or record
            if not self._measurable(record) or record.get("failed_stage"):
                self._deny(principal, action, ActivationErrorCode.NOT_GENERATED)
            started = record.get("state")
            stored, committed = self._measure(record)
            if committed:
                self._settle(principal.actor, started)
        self._record(principal, action, str(stored["state"]))
        return self._status(self._load())

    @staticmethod
    def _measurable(record: dict[str, Any] | None) -> bool:
        return (
            record is not None
            and record.get("state") not in (None, *_NOT_VERIFIABLE)
            and not record.get("failed_stage")
        )

    def _due(self, record: dict[str, Any] | None) -> bool:
        """Whether the next paced measurement may run; a failed activation stays as it is until a manual retry."""
        if not self._measurable(record) or record is None:
            return False
        if record.get("state") != ActivationState.STARTING.value:
            return False
        probe = record.get("probe") or {}
        if probe.get("final"):
            return False
        due = probe.get("next_at")
        return not due or self._options.verification_time() >= datetime.fromisoformat(due)

    def _paced(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        """Schedule the next measurement; a newly passed check lets the next one start at once."""
        previous = before.get("probe") or {}
        passed = sum(1 for check in after.get("checks", []) if check["result"] == CheckResult.PASSED.value)
        now = self._options.verification_time()
        window_end = self._window_end(after) or now
        final = now >= window_end
        if "passed" in previous and passed > previous["passed"]:
            attempts, scheduled = 0, now
        else:
            attempts = int(previous.get("attempts", 0)) + 1
            scheduled = now + timedelta(seconds=_probe_interval(self._options.grace_seconds, attempts - 1))
        next_at = min(scheduled, window_end)
        return {
            **after,
            "probe": {"attempts": attempts, "passed": passed, "next_at": next_at.isoformat(), "final": final},
        }

    def _window_end(self, record: dict[str, Any] | None) -> datetime | None:
        started = (record or {}).get("window_started_at") or (record or {}).get("written_at")
        if not started:
            return None
        return datetime.fromisoformat(started) + timedelta(seconds=self._options.grace_seconds)

    def _expired(self, record: dict[str, Any]) -> bool:
        limit = self._window_end(record)
        return limit is None or self._options.verification_time() >= limit

    def _window_remaining(self, record: dict[str, Any] | None) -> float | None:
        limit = self._window_end(record)
        return None if limit is None else (limit - self._options.verification_time()).total_seconds()

    def _login_needed(self, record: dict[str, Any] | None) -> bool:
        in_memory = self._login is not None and self._login[1] is not None
        return (
            self._options.deployment_probe is not None
            and self._measurable(record)
            and record is not None
            and record.get("state") != ActivationState.VERIFIED.value
            and not record.get("login_proven")
            and not in_memory
            and ready_for_login(record_checks(record), record)
        )

    def _measure(self, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        stored = self._paced(record, self._evaluate(record).record)
        committed = self._compare_and_store(record, stored)
        if committed and stored["state"] == ActivationState.VERIFIED.value and stored["login_proven"]:
            self._login = None
        return (stored if committed else self._load() or record), committed

    def _compare_and_store(self, expected: dict[str, Any], candidate: dict[str, Any] | None) -> bool:
        """Commit a probe result only while the activation still matches the snapshot it measured."""
        with self._db.transaction():
            if self._load() != expected:
                return False
            if candidate is not None:
                self._store(candidate)
        return True

    def _evaluate(self, record: dict[str, Any], login: tuple[str, str | None] | None = None) -> _Evaluation:
        """Measure once and judge; nothing is stored here. ``login`` overrides the password held in memory."""
        gate = self._dms_gate(record)
        if gate is not None:
            return gate
        checks: list[dict[str, str]] = []
        probe_failed = False
        effective = login or self._login
        has_password = effective is not None and effective[1] is not None
        proven = bool(record.get("login_proven"))
        waiting = False
        if self._options.deployment_probe is not None:
            report, probe_failed = self._deep_report(record, effective)
            mismatches = [name.value for name in report.failed]
            unknown = [name.value for name in report.unknown]
            checks = [
                {"name": check.name.value, "result": check.result.value, "detail": check.detail}
                for check in report.checks
            ]
            if has_password:
                passed = {check.name.value for check in report.checks if check.result is CheckResult.PASSED}
                proven = passed >= _LOGIN_CHECKS
            # Without the password the login checks stay unknown; that is waiting for input, not a failed start.
            waiting = not has_password and not proven and not mismatches and set(unknown) <= _LOGIN_CHECKS
        else:
            facts = None if self._probe is None else self._probe()
            mismatches, unknown = self._compare(record["expected"], facts)
        was_verified = record.get("state") == ActivationState.VERIFIED.value
        if not mismatches and not unknown:
            state = ActivationState.VERIFIED
        elif not waiting and (self._expired(record) or (was_verified and mismatches)):
            state = ActivationState.FAILED
        else:
            state = ActivationState.STARTING
        stored = {
            **record,
            "state": state.value,
            "mismatches": mismatches,
            "unknown": unknown,
            "checks": checks,
            "login_proven": proven,
        }
        return _Evaluation(stored, probe_failed)

    def _dms_gate(self, record: dict[str, Any]) -> _Evaluation | None:
        """The executor's verdict before any wizard check: None when DMS runs (or no executor is asked)."""
        read = self._options.dms_state
        if read is None:
            return None
        state = read()
        if state is not None and state.get("dms_running"):
            return None
        failure = None if state is None else state.get("failure_state")
        if isinstance(failure, dict) and failure.get("message"):
            when = failure.get("time")
            reason = f"DMS aborted at {when}: {failure['message']}" if when else f"DMS aborted: {failure['message']}"
            failed = {**record, "state": ActivationState.FAILED.value, "reason": reason, "checks": []}
            return _Evaluation({**failed, "login_proven": bool(record.get("login_proven"))})
        # The start window counts from the moment DMS runs, so a slow start does not use it up.
        now = self._options.verification_time().isoformat()
        waiting = {**record, "state": ActivationState.STARTING.value, "window_started_at": now}
        stored = {**waiting, "mismatches": [], "unknown": ["dms_state"], "checks": []}
        return _Evaluation({**stored, "login_proven": bool(record.get("login_proven"))}, awaiting_dms=True)

    def stage_start_change(self, principal: Principal, values: Mapping[str, SettingScalar]) -> ChangeSetView:
        """Stage a start-parameter change as a Change_Set; review, apply and verification stay with the engine."""
        action = "onboarding.activation.stage"
        self._gate(principal, action, apply=True)
        if self._staging is None:
            self._deny(principal, action, ActivationErrorCode.STAGING_UNAVAILABLE)
        view = self._staging.create_change_set(principal.actor)
        for key, value in values.items():
            self._staging.stage_change(principal.actor, view.id, key, value)
        self._record(principal, action, "success")
        return self._staging.get_change_set(principal.actor, view.id)

    def _require_declared_release(self, principal: Principal, action: str) -> None:
        """Stop before any start file is written when the declared release is not the one this manager ships."""
        options = self._options
        version, digest = options.declared_version, options.declared_digest
        if version is None and digest is None:
            version, digest = SHIPPED_RELEASE.version, SHIPPED_RELEASE.digest
        version, digest = version or "none", (digest or "none").lower()
        problem = None
        if (version, digest) != (SHIPPED_RELEASE.version, SHIPPED_RELEASE.digest):
            problem = (
                f"this manager expects DMS {SHIPPED_RELEASE.version} with image digest {SHIPPED_RELEASE.digest}, "
                f"but DMS {version} with image digest {digest} is declared"
            )
        elif real_adapter_spec(version) is None:
            problem = f"this manager has no adapter for the declared DMS version {version}"
        if problem is None:
            return
        error = ActivationError(ActivationErrorCode.VERSION_MISMATCH, problem[0].upper() + problem[1:])
        failure = {
            "state": ActivationState.FAILED.value,
            "reason": problem,
            "failed_stage": "configuration_written",
            "problem": {"cause": error.cause, "correction": error.correction},
        }
        self._store({**(self._load() or {}), **failure, "target": error.value})
        self._record(principal, action, "failed: declared release mismatch")
        raise error

    def _validated(self, principal: Principal, action: str) -> dict[str, str]:
        try:
            progress = self._onboarding.progress(principal)
        except OnboardingError:
            self._deny(principal, action, ActivationErrorCode.NOT_CONFIRMED)
        if progress.step is not OnboardingStep.CONFIRMED or progress.identity is None or progress.tls is None:
            self._deny(principal, action, ActivationErrorCode.NOT_CONFIRMED)
        identity = progress.identity
        variables = v17_start_settings(
            ssl_type=SSL_TYPE_MANUAL, postmaster=identity.postmaster_address, hostname=identity.hostname
        )
        try:
            render_start_set(variables)
        except ValueError as error:
            self._deny(
                principal, action, ActivationErrorCode.VALIDATION_FAILED, cause=str(error), value=identity.hostname
            )
        problems = check_consistency(variables, hostname=identity.hostname, domain=identity.mail_domain)
        if problems:
            self._deny(
                principal,
                action,
                ActivationErrorCode.VALIDATION_FAILED,
                cause="; ".join(problems),
                value=f"{identity.hostname}, {identity.postmaster_address}",
            )
        return variables

    def _deep_report(
        self, record: dict[str, Any], login: tuple[str, str | None] | None
    ) -> tuple[VerificationReport, bool]:
        probe = self._options.deployment_probe
        expected = record["expected"]
        login = login or (expected.get("POSTMASTER_ADDRESS", ""), None)
        target = ProbeTarget(
            hostname=expected.get("OVERRIDE_HOSTNAME", ""),
            postmaster_address=login[0],
            postmaster_password=login[1],
            self_signed=bool(record.get("self_signed", False)),
        )
        probe_failed = False
        try:
            observed = None if probe is None else probe(target)
        except ProbeError:
            observed, probe_failed = None, True
        if observed is not None and observed.imap is not True:
            # A login result without proven IMAPS reachability is no evidence; the check starts only after it.
            observed = replace(observed, postmaster_exists=None, login_accepted=None, wrong_login_rejected=None)
        if observed is not None and observed.imap is True and login[1] is None and record.get("login_proven"):
            # The password was proven by an earlier login check; it carries over only while IMAPS is reachable now.
            observed = replace(observed, postmaster_exists=True, login_accepted=True, wrong_login_rejected=True)
        report = verify_deployment(
            VerificationExpectation(
                version=self._options.declared_version,
                image_digest=self._options.declared_digest,
                hostname=target.hostname,
                variables={name: value for name, value in expected.items() if name in OBSERVABLE_VARIABLES},
                target_approved=True,
            ),
            observed,
            now=self._options.verification_time(),
            not_measured=self._options.not_measured,
        )
        return report, probe_failed

    def _plan(self, principal: Principal, variables: Mapping[str, str]) -> StartPlan:
        progress = self._onboarding.progress(principal)
        identity, tls = progress.identity, progress.tls
        if identity is None or tls is None:
            self._deny(principal, "onboarding.activation.generate", ActivationErrorCode.NOT_CONFIRMED)
        return StartPlan(
            variables=variables,
            hostname=identity.hostname,
            postmaster_address=identity.postmaster_address,
            postmaster_hash=self._onboarding.postmaster_hash(principal),
            self_signed=tls.mode == TlsMode.SELF_SIGNED.value,
            certificate_required=tls.mode == TlsMode.EXISTING.value,
        )

    @staticmethod
    def _compare(expected: Mapping[str, str], facts: RunningFacts | None) -> tuple[list[str], list[str]]:
        if facts is None:
            return [], ["running configuration"]
        mismatches: list[str] = []
        unknown: list[str] = []
        for name, value in sorted(expected.items()):
            observed = facts.variables.get(name)
            if observed is None:
                unknown.append(name)
            elif observed != value:
                mismatches.append(name)
        for label, answer in (("smtp", facts.smtp), ("imap", facts.imap)):
            if answer is None:
                unknown.append(label)
            elif not answer:
                mismatches.append(label)
        return mismatches, unknown

    @staticmethod
    def _status(record: dict[str, Any] | None) -> ActivationStatus:
        if record is None or not record.get("state"):
            return ActivationStatus(ActivationState.NOT_ACTIVATED, False, OPERATION, False, None, None, (), (), "")
        state = ActivationState(record["state"])
        previous = record.get("previous_text")
        return ActivationStatus(
            state=state,
            restart_required=state is not ActivationState.VERIFIED,
            operation=OPERATION,
            previous_saved=previous is not None,
            previous_sha256=None if previous is None else _sha(previous),
            artifact_sha256=record.get("artifact_sha256"),
            mismatches=tuple(record.get("mismatches", [])),
            unknown=tuple(record.get("unknown", [])),
            message=record.get("reason", ""),
            checks=record_checks(record),
            hostname=record.get("hostname"),
            mail_domain=record.get("mail_domain"),
            tls_trusted=record.get("tls_trusted"),
        )

    def _gate(self, principal: Principal, action: str, *, apply: bool) -> None:
        if principal.kind != "session" or principal.user_id is None:
            self._deny(principal, action, ActivationErrorCode.SESSION_REQUIRED)
        try:
            self._auth.require(principal.actor, PERMISSION_SETTINGS)
            if apply:
                self._auth.require(principal.actor, PERMISSION_APPLY)
        except PermissionDeniedError:
            self._record(principal, action, "denied: permission")
            raise

    def _require_onboarding_owner(self, principal: Principal, action: str, *, refresh: bool = True) -> None:
        self._onboarding.require_owner(principal, action, refresh=refresh)

    def _load(self) -> dict[str, Any] | None:
        value = self._settings.get(SETTING_KEY)
        return value if isinstance(value, dict) else None

    def _store(self, record: dict[str, Any]) -> None:
        self._settings.set(SETTING_KEY, record)

    def _record(self, principal: Principal, action: str, result: str) -> None:
        self._audit.record(AuditEvent(principal.name, action, result, "onboarding", principal.source_ip))

    def _deny(
        self, principal: Principal, action: str, code: ActivationErrorCode, *, cause: str = "", value: str = ""
    ) -> NoReturn:
        self._record(principal, action, f"rejected: {code.value}")
        raise ActivationError(code, cause, value)


def _login_outcome(evaluation: _Evaluation) -> LoginOutcome:
    """Distinct, honest outcome of one login check; unknown never maps to VERIFIED."""
    record = evaluation.record
    if evaluation.probe_failed:
        return LoginOutcome.PROBE_ERROR
    if record["state"] == ActivationState.VERIFIED.value:
        return LoginOutcome.VERIFIED
    results = {item["name"]: item["result"] for item in record["checks"]}
    passed = CheckResult.PASSED.value
    if any(results.get(name.value) != passed for name in (CheckName.SERVICE_AVAILABLE, CheckName.IMAP)):
        return LoginOutcome.UNREACHABLE
    failed = {name for name, result in results.items() if result == CheckResult.FAILED.value}
    if CheckName.AUTH_ACCEPTED.value in failed:
        return LoginOutcome.REFUSED
    if CheckName.AUTH_REJECTED.value in failed:
        return LoginOutcome.REJECTION_FAILED
    return LoginOutcome.LOGIN_ACCEPTED if record["login_proven"] else LoginOutcome.NOT_MEASURED


def _probe_interval(window: float, attempt: int) -> float:
    """Seconds until the next measurement: derived from the start window, growing with each failed attempt."""
    base = max(MIN_PROBE_INTERVAL, window / _INTERVAL_DIVISOR)
    return min(max(base, window / _CAP_DIVISOR), base * _BACKOFF**attempt)


def _refused(record: dict[str, Any], measured: dict[str, Any]) -> dict[str, Any]:
    """Keep what the attempt measured about the server, but never the typed password's login checks."""
    checks = [
        {**item, "result": CheckResult.UNKNOWN.value, "detail": "not observed"}
        if item["name"] in _LOGIN_CHECKS
        else item
        for item in measured["checks"]
    ]
    return {**record, "checks": checks, "login_proven": False, "login_refused": True}


def _authorization(principal: Principal) -> dict[str, Any]:
    """Who explicitly started the activation; the monitor continues only this activation, under this user."""
    return {"name": principal.name, "user_id": principal.user_id, "at": utc_now().isoformat()}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
