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
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.v1.deps import ActorDep, ServicesDep, mark_simulated
from app.api.v1.models import (
    ConfirmationBody,
    EditChange,
    ExternalApplyBody,
    StageChange,
    StagePassword,
)
from app.apply.model import ApplyConfirmation, ApplyOutcome, AwaitingView, ReviewPackage
from app.services.setting_status import SettingStatus
from app.services.staging import (
    PERMISSION_APPLY,
    ChangeItemView,
    ChangeSetView,
    ConflictView,
    DependencyView,
    DiffEntry,
    SettingState,
)

router = APIRouter(tags=["change-sets"])


@router.post("/change-sets", status_code=HTTPStatus.CREATED, summary="Open a Change_Set")
def create(services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """An empty Change_Set on the latest Desired_State revision."""
    return services.staging.create_change_set(actor)


@router.get("/change-sets", summary="List the Change_Sets")
def list_change_sets(
    services: ServicesDep, actor: ActorDep, status: Annotated[list[str] | None, Query(max_length=9)] = None
) -> list[ChangeSetView]:
    """All Change_Sets, optionally limited to some statuses."""
    return services.staging.list_change_sets(actor, status)


@router.get("/change-sets/{change_set_id}", summary="One Change_Set")
def read(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """Content and status; a password change shows no value."""
    return services.staging.get_change_set(actor, change_set_id)


@router.post("/change-sets/{change_set_id}/changes", status_code=HTTPStatus.CREATED, summary="Stage a change")
def stage(change_set_id: int, body: StageChange, services: ServicesDep, actor: ActorDep) -> ChangeItemView:
    """Stage the change of one Logical_Key; DMS stays untouched."""
    return services.staging.stage_change(actor, change_set_id, body.key, body.value)


@router.post(
    "/change-sets/{change_set_id}/passwords", status_code=HTTPStatus.CREATED, summary="Stage a mailbox password"
)
def stage_password(change_set_id: int, body: StagePassword, services: ServicesDep, actor: ActorDep) -> ChangeItemView:
    """Only the target hash is stored; the password itself is neither stored nor shown."""
    return services.staging.stage_password(actor, change_set_id, body.address, body.password)


@router.put("/change-sets/{change_set_id}/changes/{item_id}", summary="Edit one staged change")
def edit(change_set_id: int, item_id: int, body: EditChange, services: ServicesDep, actor: ActorDep) -> ChangeItemView:
    """Replace the value of one staged change."""
    return services.staging.edit_change(actor, change_set_id, item_id, body.value)


@router.delete(
    "/change-sets/{change_set_id}/changes/{item_id}", status_code=HTTPStatus.NO_CONTENT, summary="Discard one change"
)
def discard_change(change_set_id: int, item_id: int, services: ServicesDep, actor: ActorDep) -> None:
    """Remove one staged change; only the Staging_Area changes."""
    services.staging.discard_change(actor, change_set_id, item_id)


@router.delete("/change-sets/{change_set_id}", summary="Discard a whole Change_Set")
def discard(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """The Change_Set becomes "discarded"; DMS and the Desired_State stay as they are."""
    return services.staging.discard_change_set(actor, change_set_id)


@router.get("/change-sets/{change_set_id}/diff", summary="The complete Configuration_Diff")
def diff(change_set_id: int, services: ServicesDep, actor: ActorDep) -> list[DiffEntry]:
    """Old and new value per Logical_Key; a password shows only that it changes."""
    return services.staging.diff(actor, change_set_id)


@router.get("/change-sets/{change_set_id}/dependencies", summary="Dependencies of the staged changes")
def dependencies(change_set_id: int, services: ServicesDep, actor: ActorDep) -> list[DependencyView]:
    return services.staging.dependencies(actor, change_set_id)


@router.get("/change-sets/{change_set_id}/conflicts", summary="Conflicts of the Change_Set")
def conflicts(change_set_id: int, services: ServicesDep, actor: ActorDep) -> list[ConflictView]:
    """A stale base revision, overlapping keys and shared dependencies with other open Change_Sets."""
    return services.staging.conflicts(actor, change_set_id)


@router.post("/change-sets/{change_set_id}/rebase", summary="Rebase onto the latest revision")
def rebase(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ChangeSetView:
    """Move the Change_Set to the latest Desired_State revision after the conflict was resolved."""
    return services.staging.rebase_change_set(actor, change_set_id)


@router.get("/settings/status", summary="Availability of every managed setting")
def settings_status(services: ServicesDep, actor: ActorDep) -> list[SettingStatus]:
    """Per setting: available, restricted, unsupported or unknown, with reason; the preflight stays binding."""
    return services.setting_statuses(actor)


@router.get("/settings/{key}/states", summary="States of one setting")
def setting_states(key: str, services: ServicesDep, actor: ActorDep) -> list[SettingState]:
    """Last approved and staged values of one Logical_Key."""
    return services.staging.setting_states(actor, key)


@router.post(
    "/change-sets/{change_set_id}/review",
    dependencies=[Depends(mark_simulated)],
    summary="Prepare the review of a Change_Set",
)
def review(change_set_id: int, services: ServicesDep, actor: ActorDep) -> ReviewPackage:
    """Refresh, conflict detection, Preflight and the execution plan; nothing is executed."""
    return services.engine.prepare(actor, change_set_id)


@router.post(
    "/change-sets/{change_set_id}/apply",
    dependencies=[Depends(mark_simulated)],
    summary="Confirm and apply a Change_Set",
)
def apply(change_set_id: int, body: ConfirmationBody, services: ServicesDep, actor: ActorDep) -> ApplyOutcome:
    """The confirmation names the content digest, base revision and plan of the review; a difference voids it."""
    confirmation = ApplyConfirmation(**body.model_dump())
    return services.engine.apply(actor, change_set_id, confirmation)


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
    dependencies=[Depends(mark_simulated)],
    summary="Verify an exported change against the running state",
)
def verify_external(
    change_set_id: int, body: ExternalApplyBody, services: ServicesDep, actor: ActorDep
) -> ApplyOutcome:
    """A match completes the Change_Set; a mismatch changes its status only when the export was reported as applied."""
    return services.engine.verify_external_apply(change_set_id, actor=actor, reported_applied=body.reported_applied)
