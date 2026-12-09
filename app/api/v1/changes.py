#!/usr/bin/env python3
#
# app/api/v1/changes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Change_Sets and Apply (Requirements 42.6, 43, 45).

Staging, editing and discarding change only the Staging_Area. The Apply runs only after an explicit
confirmation that is bound to the shown plan; against the simulated adapter it changes simulated state
only, and its answers carry the simulation mark.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.api.v1 import public
from app.api.v1.deps import ActorDep, MailServerDep, ServicesDep, mark_simulated
from app.api.v1.models import (
    ConfirmationBody,
    EditChange,
    ExternalApplyBody,
    SettingStatusView,
    StageChange,
    StagePassword,
)
from app.apply.model import ApplyConfirmation, AwaitingView, OperatorStep
from app.middleware.route_limit import RATE_LIMIT_DEFAULT, RATE_LIMIT_HEAVY, rate_limit
from app.services.staging import (
    PERMISSION_APPLY,
    STATUS_SUCCEEDED,
    ChangeItemView,
    ChangeSetView,
    ConflictView,
    DependencyView,
    DiffEntry,
    RecheckResult,
)
from app.services.start_adoption import SettingStatesView, parse_wire_value
from app.settings.registry import SettingsRegistry, UnknownSettingError

router = APIRouter(tags=["change-sets"])


def _typed(registry: SettingsRegistry, key: str, value: Any) -> Any:
    """Accept a decimal string for an integer start setting; an unknown key is left to the staging rules."""
    try:
        definition, _ = registry.lookup(key)
    except UnknownSettingError:
        return value
    return parse_wire_value(definition, value)


@router.post("/change-sets", status_code=HTTPStatus.CREATED, summary="Open a Change_Set")
def create(services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """An empty Change_Set on the latest Desired_State revision."""
    return public.change_set(services.staging.registry, services.staging.create_change_set(actor))


@router.get("/change-sets", summary="List the Change_Sets")
def list_change_sets(
    services: ServicesDep, actor: ActorDep, status: Annotated[list[str] | None, Query(max_length=9)] = None
) -> list[ChangeSetView]:
    """All Change_Sets, optionally limited to some statuses."""
    registry = services.staging.registry
    return [public.change_set(registry, view) for view in services.staging.list_change_sets(actor, status)]


@router.get("/change-sets/{change_set_id}", summary="One Change_Set")
def read(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """Content and status; a password change shows no value."""
    return public.change_set(services.staging.registry, services.staging.get_change_set(actor, change_set_id))


@router.post("/change-sets/{change_set_id}/changes", status_code=HTTPStatus.CREATED, summary="Stage a change")
def stage(change_set_id: int, body: StageChange, services: ServicesDep, actor: ActorDep) -> ChangeItemView:
    """Stage the value or, with `reset_to_default`, the removal of the value of one Logical_Key; DMS stays untouched."""
    registry = services.staging.registry
    if body.reset_to_default:
        return public.item(registry, services.staging.stage_reset(actor, change_set_id, body.key))
    value = _typed(registry, body.key, body.value)
    return public.item(registry, services.staging.stage_change(actor, change_set_id, body.key, value))


@router.post(
    "/change-sets/{change_set_id}/passwords", status_code=HTTPStatus.CREATED, summary="Stage a mailbox password"
)
def stage_password(change_set_id: int, body: StagePassword, services: ServicesDep, actor: ActorDep) -> ChangeItemView:
    """Only the target hash is stored; the password itself is neither stored nor shown."""
    return services.staging.stage_password(actor, change_set_id, body.address, body.password)


@router.put("/change-sets/{change_set_id}/changes/{item_id}", summary="Edit one staged change")
def edit(change_set_id: int, item_id: int, body: EditChange, services: ServicesDep, actor: ActorDep) -> ChangeItemView:
    """Replace the value of one staged change."""
    registry = services.staging.registry
    key = next(
        (i.logical_key for i in services.staging.get_change_set(actor, change_set_id).items if i.id == item_id), ""
    )
    edited = services.staging.edit_change(actor, change_set_id, item_id, _typed(registry, key, body.value))
    return public.item(registry, edited)


@router.delete(
    "/change-sets/{change_set_id}/changes/{item_id}", status_code=HTTPStatus.NO_CONTENT, summary="Discard one change"
)
def discard_change(change_set_id: int, item_id: int, services: ServicesDep, actor: ActorDep) -> None:
    """Remove one staged change; only the Staging_Area changes."""
    services.staging.discard_change(actor, change_set_id, item_id)


@router.delete(
    "/change-sets/{change_set_id}",
    dependencies=[Depends(rate_limit(RATE_LIMIT_DEFAULT))],
    summary="Discard a whole Change_Set",
)
def discard(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """The Change_Set becomes "discarded"; DMS and the Desired_State stay as they are."""
    return public.change_set(services.staging.registry, services.staging.discard_change_set(actor, change_set_id))


@router.get("/change-sets/{change_set_id}/diff", summary="The complete Configuration_Diff")
def diff(change_set_id: int, services: ServicesDep, actor: ActorDep) -> list[DiffEntry]:
    """Old and new value per Logical_Key; a password shows only that it changes."""
    return public.diff(services.staging.registry, services.staging.diff(actor, change_set_id))


@router.get("/change-sets/{change_set_id}/dependencies", summary="Dependencies of the staged changes")
def dependencies(change_set_id: int, services: ServicesDep, actor: ActorDep) -> list[DependencyView]:
    return services.staging.dependencies(actor, change_set_id)


@router.get("/change-sets/{change_set_id}/conflicts", summary="Conflicts of the Change_Set")
def conflicts(change_set_id: int, services: ServicesDep, actor: ActorDep) -> list[ConflictView]:
    """A stale base revision, overlapping keys and shared dependencies with other open Change_Sets."""
    return services.staging.conflicts(actor, change_set_id)


@router.post(
    "/change-sets/{change_set_id}/rebase",
    dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Rebase onto the latest revision",
)
def rebase(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """Move the Change_Set to the latest Desired_State revision after the conflict was resolved."""
    return public.change_set(services.staging.registry, services.staging.rebase_change_set(actor, change_set_id))


@router.post(
    "/change-sets/{change_set_id}/recheck",
    dependencies=[Depends(mark_simulated), Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Check a Change_Set again",
)
def recheck(change_set_id: int, services: ServicesDep, actor: ActorDep) -> RecheckResult:
    """Re-validate an open Change_Set against the real state; it never applies and needs a connected DMS."""
    result = services.staging.recheck_change_set(actor, change_set_id)
    return result.model_copy(update={"change_set": public.change_set(services.staging.registry, result.change_set)})


@router.get("/settings/status", summary="Availability of every managed setting")
def settings_status(services: ServicesDep, mail_server: MailServerDep, actor: ActorDep) -> list[SettingStatusView]:
    """Per setting: available, restricted, unsupported or unknown, with reason; the preflight stays binding.

    A start setting adds its group, Value_Source and adoption state.
    """
    statuses = services.setting_statuses(actor)
    extras = mail_server.settings.extras(actor)
    return [
        SettingStatusView(
            **status.model_dump(),
            **({} if status.key not in extras else extras[status.key].model_dump()),
        )
        for status in statuses
    ]


@router.get("/settings/{key}/states", summary="States of one setting")
def setting_states(key: str, mail_server: MailServerDep, actor: ActorDep) -> SettingStatesView:
    """Desired, staged, written and running value, adoption state and Value_Source, each on its own."""
    return mail_server.settings.states(actor, key)


@router.post(
    "/change-sets/{change_set_id}/review",
    dependencies=[Depends(mark_simulated)],
    summary="Prepare the review of a Change_Set",
)
def review(change_set_id: int, services: ServicesDep, actor: ActorDep) -> public.PublicReview:
    """Refresh, conflict detection, Preflight and the execution plan; nothing is executed."""
    return public.review(services.staging.registry, services.engine.prepare(actor, change_set_id))


@router.post(
    "/change-sets/{change_set_id}/apply",
    dependencies=[Depends(mark_simulated), Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Confirm and apply a Change_Set",
)
def apply(
    change_set_id: int, body: ConfirmationBody, services: ServicesDep, actor: ActorDep
) -> public.PublicApplyOutcome:
    """The confirmation names the content digest, base revision and plan of the review; a difference voids it.

    After a verified apply the answer lists the operator steps; the manager shows them and never runs them.
    """
    confirmation = ApplyConfirmation(**body.model_dump())
    outcome = services.engine.apply(actor, change_set_id, confirmation)
    return public.outcome(outcome, _operator_steps(services, actor, outcome.status, change_set_id))


def _operator_steps(services: ServicesDep, actor: ActorDep, status: str, change_set_id: int) -> list[OperatorStep]:
    if status != STATUS_SUCCEEDED:
        return []
    plan = services.engine.history_of(actor, change_set_id).plan
    return [] if plan is None else list(plan.operator_steps)


@router.get(
    "/change-sets/{change_set_id}/awaiting",
    dependencies=[Depends(mark_simulated)],
    summary="State of a Change_Set that waits for an external apply",
)
def awaiting(change_set_id: int, services: ServicesDep, actor: ActorDep) -> AwaitingView:
    """Shows the wait, drift outside the export and whether the running state matches; the status stays."""
    services.auth.require(actor, PERMISSION_APPLY)
    return services.engine.awaiting_view(change_set_id)


@router.post(
    "/change-sets/{change_set_id}/external-apply/verify",
    dependencies=[Depends(mark_simulated), Depends(rate_limit(RATE_LIMIT_HEAVY))],
    summary="Verify an exported change against the running state",
)
def verify_external(
    change_set_id: int, body: ExternalApplyBody, services: ServicesDep, actor: ActorDep
) -> public.PublicApplyOutcome:
    """A match completes the Change_Set; a mismatch changes its status only when the export was reported as applied."""
    outcome = services.engine.verify_external_apply(change_set_id, actor=actor, reported_applied=body.reported_applied)
    return public.outcome(outcome, [])
