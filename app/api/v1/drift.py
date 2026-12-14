#!/usr/bin/env python3
#
# app/api/v1/drift.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Drift detection and the manual reconciliation decisions (Requirement 44)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.v1.deps import ActorDep, ServicesDep, mark_simulated
from app.api.v1.models import DigestBody, KeepDriftBody, RestoreBody
from app.middleware.route_limit import RATE_LIMIT_HEAVY, rate_limit
from app.services.drift import (
    BaselinePreview,
    Deviation,
    DriftReport,
    RestoreResult,
    StateView,
    TakeoverResult,
)
from app.services.staging import PERMISSION_VIEW

router = APIRouter(prefix="/drift", tags=["drift"], dependencies=[Depends(mark_simulated)])


@router.get("/state", summary="Desired, actual and candidate state apart")
def state(services: ServicesDep, actor: ActorDep) -> StateView:
    """The three states side by side; values that cannot be observed are listed as unknown."""
    return services.drift.state_view(actor)


@router.get("/check", summary="The result of a drift check")
def check(services: ServicesDep, actor: ActorDep) -> DriftReport | None:
    """Runs a check when the last one is older than the minimum age; null while another check runs."""
    services.auth.require(actor, PERMISSION_VIEW)
    return services.drift.check_for_view()


@router.get("/baseline", summary="Preview of the initial takeover or of Adopt_Actual_State")
def baseline(services: ServicesDep, actor: ActorDep) -> BaselinePreview:
    """The validated Actual_State that a takeover would adopt; the digest binds the confirmation to it."""
    return services.drift.preview_baseline(actor)


@router.post("/initialize", summary="Confirm the initial takeover")
def initialize(body: DigestBody, services: ServicesDep, actor: ActorDep) -> TakeoverResult:
    """Writes the first Desired_State_Snapshot without any DMS change."""
    return services.drift.confirm_initialization(actor, body.digest)


@router.post("/adopt", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))], summary="Adopt_Actual_State")
def adopt(body: DigestBody, services: ServicesDep, actor: ActorDep) -> TakeoverResult:
    """Adopts the shown actual state as the new Desired_State without any DMS operation."""
    return services.drift.adopt_actual_state(actor, body.digest)


@router.post("/keep", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))], summary="Keep_Drift")
def keep(body: KeepDriftBody, services: ServicesDep, actor: ActorDep) -> Deviation:
    """Records the deviation as known, with reason and actor."""
    return services.drift.keep_drift(actor, body.key, body.reason)


@router.post("/restore", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))], summary="Restore_Desired_State")
def restore(body: RestoreBody, services: ServicesDep, actor: ActorDep) -> RestoreResult:
    """Stages a Change_Set that restores the Desired_State; the regular Apply executes it."""
    return services.drift.restore_desired_state(actor, body.keys)
