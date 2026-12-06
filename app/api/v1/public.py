#!/usr/bin/env python3
#
# app/api/v1/public.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Public projections of Change_Set and Apply answers (Requirements 4.1, 5.6, 3.2).

A projection removes what only the adapter needs: the file base, stored raw text and the parameters of the
start-settings write operation. Integer start settings travel as decimal strings.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.adapters.contract import OPERATION_WRITE_START_SETTINGS
from app.apply.deployment_export import DeploymentExport
from app.apply.model import (
    ApplyOutcome,
    Conflict,
    ExecutionPlan,
    ModelBase,
    OperatorStep,
    PlanStep,
    PreflightResult,
    ReviewPackage,
    StepOutcome,
)
from app.services.staging import ChangeItemView, ChangeSetView, DiffEntry
from app.services.start_adoption import is_start_setting, wire_value
from app.settings.registry import SettingsRegistry, UnknownSettingError


class PublicPlanStep(ModelBase):
    """A plan step without internal operation parameters or compensation parameters."""

    index: int
    operation: str
    logical_keys: list[str]
    apply_class: str
    expected: dict[str, Any] = Field(default_factory=dict)
    before: dict[str, Any] = Field(default_factory=dict)
    components: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    secret_parameters: list[str] = Field(default_factory=list)
    credential_address: str | None = None
    compensable: bool = False


class PublicPlan(ModelBase):
    plan_id: str
    change_set_id: int
    content_digest: str
    base_revision: int | None
    steps: list[PublicPlanStep]
    apply_classes: list[str]
    affected_components: list[str]
    recreations: list[str]
    operator_steps: list[OperatorStep]
    interruption_expected: bool
    requires_management_backup: bool
    last_verified_dms_backup: str | None = None
    requires_risk_confirmation: bool
    risk_reasons: list[str]
    adapter_state: dict[str, Any]
    simulated: bool
    notes: list[str]


class PublicReview(ModelBase):
    change_set: ChangeSetView
    ready: bool
    plan: PublicPlan | None
    preflight: PreflightResult | None
    conflicts: list[Conflict]


class PublicApplyOutcome(ModelBase):
    """The Apply answer with the operator steps the manager only shows (Requirement 3.2)."""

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
    operator_steps: list[OperatorStep] = Field(default_factory=list)


def _wire(registry: SettingsRegistry, key: str, value: Any) -> Any:
    try:
        definition, _ = registry.lookup(key)
    except UnknownSettingError:
        return value
    return wire_value(definition, value) if is_start_setting(definition) else value


def item(registry: SettingsRegistry, view: ChangeItemView) -> ChangeItemView:
    return view.model_copy(
        update={
            "old_value": _wire(registry, view.logical_key, view.old_value),
            "new_value": _wire(registry, view.logical_key, view.new_value),
        }
    )


def change_set(registry: SettingsRegistry, view: ChangeSetView) -> ChangeSetView:
    return view.model_copy(update={"items": [item(registry, entry) for entry in view.items]})


def diff(registry: SettingsRegistry, entries: list[DiffEntry]) -> list[DiffEntry]:
    return [
        entry.model_copy(
            update={
                "old_value": _wire(registry, entry.logical_key, entry.old_value),
                "new_value": _wire(registry, entry.logical_key, entry.new_value),
            }
        )
        for entry in entries
    ]


def _expected(registry: SettingsRegistry, step: PlanStep) -> dict[str, Any]:
    if step.operation != OPERATION_WRITE_START_SETTINGS:
        return dict(step.expected)
    return {
        key: {**state, "value": _wire(registry, key, state["value"])} if "value" in state else state
        for key, state in step.expected.items()
    }


def _step(registry: SettingsRegistry, step: PlanStep) -> PublicPlanStep:
    start = step.operation == OPERATION_WRITE_START_SETTINGS
    return PublicPlanStep(
        index=step.index,
        operation=step.operation,
        logical_keys=step.logical_keys,
        apply_class=step.apply_class,
        expected=_expected(registry, step),
        before={key: _wire(registry, key, value) for key, value in step.before.items()},
        components=step.components,
        parameters={} if start else step.parameters,
        secret_parameters=step.secret_parameters,
        credential_address=step.credential_address,
        compensable=step.compensation is not None,
    )


def plan(registry: SettingsRegistry, source: ExecutionPlan) -> PublicPlan:
    data = source.model_dump(exclude={"steps"})
    return PublicPlan(**data, steps=[_step(registry, step) for step in source.steps])


def review(registry: SettingsRegistry, package: ReviewPackage) -> PublicReview:
    return PublicReview(
        change_set=change_set(registry, package.change_set),
        ready=package.ready,
        plan=None if package.plan is None else plan(registry, package.plan),
        preflight=package.preflight,
        conflicts=package.conflicts,
    )


def outcome(source: ApplyOutcome, operator_steps: list[OperatorStep]) -> PublicApplyOutcome:
    return PublicApplyOutcome(**source.model_dump(), operator_steps=operator_steps)
