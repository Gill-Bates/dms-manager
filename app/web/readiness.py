#!/usr/bin/env python3
#
# app/web/readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Collects the observable facts for the readiness banner; judging them is app.services.readiness."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from app.provisioning.inputs import directories
from app.provisioning.legacy import detect_legacy_state
from app.services.dms_views import DmsUnavailableError, NotSupportedError
from app.services.drift import StateView
from app.services.onboarding_activation import ActivationError, ActivationState
from app.services.onboarding_verification import CheckResult
from app.services.ports import PermissionDeniedError
from app.services.provisioning_status import provisioning_status
from app.services.readiness import Readiness, ReadinessFacts, assess
from app.web.support import request_environment

if TYPE_CHECKING:
    from app.web.support import WebContext

_READY = "ready"
_PENDING = "pending"


def _setup_offered(ctx: WebContext) -> bool | None:
    service = ctx.services.onboarding
    return None if service is None else service.offer().offered


def _version_confirmed(ctx: WebContext) -> bool | None:
    if ctx.simulated:
        return False
    explain = getattr(ctx.services.adapter, "version_lock_reason", None)
    return None if explain is None else explain() is None


def _observe(ctx: WebContext) -> tuple[StateView | None, bool | None]:
    """The drift state view and whether DMS answered: False when it failed, None when nobody could look."""
    try:
        state = ctx.services.drift.state_view(ctx.actor, cached=True)
    except DmsUnavailableError:
        return None, False
    except NotSupportedError, PermissionDeniedError:
        return None, None
    return state, state.actual.complete and not state.actual.simulated


def collect_facts(ctx: WebContext) -> ReadinessFacts:
    """Only what was observed; everything else stays None. The Docker healthcheck is never consulted."""
    environment = request_environment(ctx.request)
    state, reachable = _observe(ctx)
    prepared = None
    if state is not None:
        marker = provisioning_status(
            directories(environment)[0], initialized=state.initialized, dms_reachable=bool(reachable)
        )[0]
        prepared = {_READY: True, _PENDING: False}.get(marker.status)
    facts = ReadinessFacts(
        setup_offered=_setup_offered(ctx),
        prepared=prepared,
        dms_reachable=reachable,
        version_confirmed=_version_confirmed(ctx),
        legacy=detect_legacy_state(environment),
    )
    return _with_activation(ctx, facts)


def _with_activation(ctx: WebContext, facts: ReadinessFacts) -> ReadinessFacts:
    """Fold in the activation outcome: a failed start is a failed fact, a verified one only what its checks observed."""
    service = ctx.services.activation
    if service is None:
        return facts
    try:
        status = service.status(ctx.principal)
    except PermissionDeniedError, ActivationError:
        return facts
    state = status.state
    if state is ActivationState.NOT_ACTIVATED:
        return facts
    facts = replace(facts, setup_offered=False, activation=state.value)
    if state is ActivationState.FAILED:
        return replace(facts, dms_reachable=False, prepared=False)
    if state is ActivationState.VERIFIED:
        passed = {check.name.value for check in status.checks if check.result is CheckResult.PASSED}
        return replace(
            facts,
            dms_reachable=True,
            version_confirmed=True if "version" in passed else facts.version_confirmed,
            postmaster_configured=True if "postmaster" in passed else None,
        )
    return facts


def readiness_view(ctx: WebContext) -> Readiness | None:
    return assess(collect_facts(ctx)) if ctx.access.view else None
