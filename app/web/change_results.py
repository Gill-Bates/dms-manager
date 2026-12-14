#!/usr/bin/env python3
#
# app/web/change_results.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""What an apply did, one result per business change, derived from the journal entries the engine already stores."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.apply.model import (
    STEP_DONE,
    STEP_FAILED,
    STEP_NOT_RUN,
    STEP_UNCONFIRMED,
    STEP_VERIFIED,
    ApplyHistory,
    ExecutionPlan,
    PlanStep,
    StepOutcome,
    Verification,
)
from app.services.staging import (
    STATUS_APPLYING,
    STATUS_CONFLICTED,
    STATUS_DISCARDED,
    STATUS_FAILED,
    STATUS_PARTIAL,
    STATUS_SUCCEEDED,
    ChangeSetView,
)
from app.web.change_text import format_value, group_changes, subject_title

FINISHED_STATUSES = (STATUS_SUCCEEDED, STATUS_PARTIAL, STATUS_FAILED, STATUS_CONFLICTED, STATUS_DISCARDED)
ATTENTION_STATUSES = frozenset({STATUS_PARTIAL, STATUS_FAILED, STATUS_CONFLICTED})
# The newest finished change sets that are read at all; older ones are history the view never shows.
FINISHED_WINDOW = 25
HISTORY_LIMIT = 10
ATTENTION_LIMIT = 3
APPLIED_STEPS = frozenset({STEP_DONE, STEP_VERIFIED})
RUNNING_STATES = {
    "unknown": "applying",
    "partial": "applying",
    "applied_unknown": "applying",
    "not_run": "pending",
}


@dataclass(frozen=True)
class OperationResult:
    """The outcome of one business change; `status` is a status badge key."""

    title: str
    status: str


@dataclass(frozen=True)
class SetResult:
    """One change set in the results part: its journal-based outcome per change and the step counts."""

    change_set: ChangeSetView
    history: ApplyHistory
    operations: tuple[OperationResult, ...]
    steps_done: int
    steps_total: int
    all_verified: bool


@dataclass(frozen=True)
class HistoryRow:
    """A finished change set in the compact history; it needs no journal read."""

    change_set: ChangeSetView
    titles: tuple[str, ...]
    history: ApplyHistory | None = None

    @property
    def summary(self) -> str:
        """The first change; the full list is in the row details."""
        return self.titles[0] if self.titles else "No changes"

    @property
    def more(self) -> int:
        return max(len(self.titles) - 1, 0)


@dataclass(frozen=True)
class PlanChange:
    """One setting a plan step changes, as `before` and `after` text."""

    subject: str
    before: str
    after: str


@dataclass(frozen=True)
class PlanRow:
    """One plan step in plain words; `check` is a status badge key, or None while no run reported."""

    number: int
    title: str
    changes: tuple[PlanChange, ...]
    effect: str
    components: tuple[str, ...]
    check: str | None
    operation: str
    keys: tuple[str, ...]
    parameters: tuple[tuple[str, Any], ...]
    expected: tuple[tuple[str, Any], ...]


EFFECT_TEXT = {
    "runtime_change": "Takes effect immediately",
    "service_reload": "Reloads the affected service",
    "mail_server_restart": "Restarts the affected mail server parts",
    "operational_action": "Runs an operation on the mail server",
    "unsupported": "Not supported",
}
MASKED_VALUE = "(secret)"


def _settled_state(statuses: set[str]) -> str:
    if STEP_FAILED in statuses:
        return "failed"
    if STEP_UNCONFIRMED in statuses:
        return "unknown"
    if statuses == {STEP_VERIFIED}:
        return "verified"
    if statuses <= APPLIED_STEPS:
        return "applied_unknown"
    if statuses == {STEP_NOT_RUN}:
        return "not_run"
    return "partial"


def _operation_state(steps: Sequence[StepOutcome], *, running: bool) -> str:
    """The outcome of the steps behind one change; while the apply runs, an open end reads as progress."""
    if not steps:
        return "unknown"
    state = _settled_state({step.status for step in steps})
    return RUNNING_STATES.get(state, state) if running else state


def describe_run(change_set: ChangeSetView, history: ApplyHistory) -> SetResult:
    """Map the journaled steps of the last run onto the business changes of the set."""
    running = change_set.status == STATUS_APPLYING
    steps = {step.index: step for step in history.steps}
    plan_steps = history.plan.steps if history.plan is not None else []
    operations = []
    for operation in group_changes(change_set.items):
        keys = {item.logical_key for item in operation.items}
        touching = [steps[step.index] for step in plan_steps if keys & set(step.logical_keys) and step.index in steps]
        status = _operation_state(touching, running=running)
        operations.append(OperationResult(operation.title, status))
    return SetResult(
        change_set=change_set,
        history=history,
        operations=tuple(operations),
        steps_done=sum(step.status in APPLIED_STEPS for step in history.steps),
        steps_total=len(history.steps),
        all_verified=bool(operations) and all(item.status == "verified" for item in operations),
    )


def is_verified_success(run: SetResult) -> bool:
    """A finished apply whose every change was read back from the mail server; it needs no result box."""
    return run.change_set.status == STATUS_SUCCEEDED and run.all_verified


def shown_results(finished: Sequence[ChangeSetView]) -> list[ChangeSetView]:
    """The finished sets that get a result panel, newest first.

    That is every failed, partly applied or conflicted set until a later apply succeeded, and the newest apply
    whatever its result, so the outcome of the last confirmation stays in view until the next one replaces it.
    """
    ranked = sorted((item for item in finished if item.status in {STATUS_SUCCEEDED, *ATTENTION_STATUSES}), key=_newest)
    latest_success = max((item.id for item in ranked if item.status == STATUS_SUCCEEDED), default=0)
    unresolved = [item for item in ranked if item.status in ATTENTION_STATUSES and item.id > latest_success]
    chosen = {item.id: item for item in (*unresolved[:ATTENTION_LIMIT], *ranked[:1])}
    return sorted(chosen.values(), key=_newest)


def _newest(change_set: ChangeSetView) -> int:
    return -change_set.id


def compact_history(finished: Sequence[ChangeSetView], shown: Sequence[ChangeSetView]) -> list[HistoryRow]:
    """The newest finished sets that are not shown above; a discarded cart that never ran is not a finished change."""
    skip = {item.id for item in shown}
    rows = [
        HistoryRow(item, tuple(operation.title for operation in group_changes(item.items)))
        for item in sorted(finished, key=_newest)
        if item.id not in skip and (item.status != STATUS_DISCARDED or item.journal_id)
    ]
    return rows[:HISTORY_LIMIT]


def _plain(key: str, value: Any) -> str:
    """A plan value as text: the stored-file wrapper is unwrapped and a mapping prints as `name: value` pairs."""
    if isinstance(value, Mapping) and "present" in value:
        return _plain(key, value.get("value")) if value["present"] else "Not set"
    if isinstance(value, Mapping):
        return ", ".join(f"{name}: {_plain(name, item)}" for name, item in value.items()) or "None"
    return format_value(key, value)


def _check_status(outcome: StepOutcome | None) -> str:
    """The badge key for a step's check result; a step the run never reported on is Unknown, never invented."""
    if outcome is None or outcome.status == STEP_UNCONFIRMED:
        return "unknown"
    if outcome.status == STEP_FAILED:
        return "failed"
    if outcome.status == STEP_NOT_RUN:
        return "not_run"
    return {
        Verification.VERIFIED: "verified",
        Verification.MISMATCH: "mismatch",
        Verification.NOT_OBSERVABLE: "not_observable",
    }.get(outcome.verification, "applied")


def _plan_row(step: PlanStep, outcomes: Mapping[int, StepOutcome] | None) -> PlanRow:
    secret = set(step.secret_parameters)
    # A key without an expected value (a password) has no old and new value to show.
    changes = tuple(
        PlanChange(subject_title(key), _plain(key, step.before.get(key)), _plain(key, step.expected[key]))
        for key in step.logical_keys
        if key in step.expected
    )
    return PlanRow(
        number=step.index + 1,
        title="; ".join(dict.fromkeys(subject_title(key) for key in step.logical_keys)) or step.operation,
        changes=changes,
        effect=EFFECT_TEXT.get(step.apply_class, step.apply_class.replace("_", " ").capitalize()),
        components=tuple(step.components),
        check=None if outcomes is None else _check_status(outcomes.get(step.index)),
        operation=step.operation,
        keys=tuple(step.logical_keys),
        parameters=tuple(
            (name, MASKED_VALUE if name in secret else value) for name, value in sorted(step.parameters.items())
        ),
        expected=tuple(sorted(step.expected.items())),
    )


def plan_rows(plan: ExecutionPlan, steps: Sequence[StepOutcome] | None = None) -> list[PlanRow]:
    """The plan steps in plain words; `steps` are the journaled outcomes, None while the plan is only under review."""
    outcomes = None if steps is None else {step.index: step for step in steps}
    return [_plan_row(step, outcomes) for step in plan.steps]
