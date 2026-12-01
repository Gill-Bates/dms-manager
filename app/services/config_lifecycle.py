#!/usr/bin/env python3
#
# app/services/config_lifecycle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The seven states of one configuration value on its way from the GUI into the running DMS.

Who owns what: SQLite holds the management state (Change_Sets, Desired_State_Snapshots); the versioned
adapter translates logical settings into DMS variables; the DMS-native configuration is the Actual_State;
Compose carries container infrastructure only; the wizard and the GUI are the regular way to change
anything. This module owns no setting and stores nothing: it only names the state that facts already held
by those owners add up to, so there is no second configuration model.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.apply.model import Verification


class ConfigState(StrEnum):
    STAGED = "staged"
    APPROVED = "approved"
    STORED_IN_DEPLOYMENT = "stored_in_deployment"
    RESTART_REQUIRED = "restart_required"
    EFFECTIVE_IN_RUNNING = "effective_in_running"
    CONFIRMED_BY_VERIFICATION = "confirmed_by_verification"
    DEVIATING_OR_UNKNOWN = "deviating_or_unknown"


class Observation(StrEnum):
    """What the running container showed for the value; NOT_CHECKED means nobody looked yet."""

    NOT_CHECKED = "not_checked"
    MATCHES = "matches"
    DIFFERS = "differs"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Evidence:
    staged: bool = False
    approved: bool = False
    stored_in_deployment: bool = False
    running: Observation = Observation.NOT_CHECKED
    verified: Verification | None = None
    deviates: bool = False


def derive_state(evidence: Evidence) -> ConfigState | None:
    """The strongest state the facts support; None when nothing is pending. Unknown never counts as fine."""
    if evidence.deviates or evidence.running is Observation.UNKNOWN or evidence.verified is Verification.MISMATCH:
        return ConfigState.DEVIATING_OR_UNKNOWN
    if evidence.verified is Verification.VERIFIED and evidence.running is not Observation.MATCHES:
        return ConfigState.DEVIATING_OR_UNKNOWN
    if evidence.stored_in_deployment:
        return _stored_state(evidence)
    if evidence.approved:
        return ConfigState.APPROVED
    return ConfigState.STAGED if evidence.staged else None


def _stored_state(evidence: Evidence) -> ConfigState:
    if evidence.running is Observation.DIFFERS:
        return ConfigState.RESTART_REQUIRED
    if evidence.running is Observation.MATCHES:
        if evidence.verified is Verification.VERIFIED:
            return ConfigState.CONFIRMED_BY_VERIFICATION
        return ConfigState.EFFECTIVE_IN_RUNNING
    return ConfigState.STORED_IN_DEPLOYMENT


def generated_artifact_state(running: Observation) -> ConfigState:
    """The state of a value the manager wrote into the start files: stored, never approved, never confirmed."""
    state = derive_state(Evidence(stored_in_deployment=True, running=running))
    if state is None:
        message = "a stored value always has a state"
        raise AssertionError(message)
    return state
