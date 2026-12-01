#!/usr/bin/env python3
#
# app/services/readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""What the GUI says about operational readiness (Requirements 8 and 12 of the first-start task).
Pure: it adds up facts that their owners observed. A fact nobody observed is None and counts as unknown,
and the container healthcheck is deliberately no input, so reachability alone never means production ready.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.provisioning.legacy import LegacyFinding
from app.services.config_lifecycle import ConfigState
from app.services.staging import (
    STATUS_APPLYING,
    STATUS_AWAITING_EXTERNAL,
    STATUS_IN_REVIEW,
    STATUS_STAGED,
)

STATE_LABELS: dict[ConfigState, str] = {
    ConfigState.STAGED: "Staged",
    ConfigState.APPROVED: "Approved",
    ConfigState.STORED_IN_DEPLOYMENT: "Stored in deployment",
    ConfigState.RESTART_REQUIRED: "Restart required",
    ConfigState.EFFECTIVE_IN_RUNNING: "Effective in running container",
    ConfigState.CONFIRMED_BY_VERIFICATION: "Confirmed by verification",
    ConfigState.DEVIATING_OR_UNKNOWN: "Deviating or unknown",
}

_STATUS_STATES = {
    STATUS_STAGED: ConfigState.STAGED,
    STATUS_IN_REVIEW: ConfigState.STAGED,
    STATUS_APPLYING: ConfigState.APPROVED,
    STATUS_AWAITING_EXTERNAL: ConfigState.STORED_IN_DEPLOYMENT,
}


def change_set_state(status: str) -> ConfigState:
    """The state a Change_Set status proves; no running-container observation is implied, so never beyond stored."""
    return _STATUS_STATES.get(status, ConfigState.DEVIATING_OR_UNKNOWN)


class Level(StrEnum):
    SETUP_REQUIRED = "setup_required"
    NOT_PRODUCTION_READY = "not_production_ready"
    READY = "ready"


class Stage(StrEnum):
    NOT_STARTED = "not_started"
    PREPARED = "prepared"
    OPERATIONAL = "operational"
    UNKNOWN = "unknown"


_HEADLINES = {
    Level.SETUP_REQUIRED: "Setup required",
    Level.NOT_PRODUCTION_READY: "Not yet production ready",
    Level.READY: "Production ready",
}
_STAGE_LABELS = {
    Stage.NOT_STARTED: "DMS not started",
    Stage.PREPARED: "DMS prepared only, not confirmed operational",
    Stage.OPERATIONAL: "DMS operational",
    Stage.UNKNOWN: "DMS state unknown",
}


@dataclass(frozen=True)
class ReadinessFacts:
    """None means not observed. There is intentionally no healthcheck field."""

    setup_offered: bool | None = None
    prepared: bool | None = None
    dms_reachable: bool | None = None
    version_confirmed: bool | None = None
    tls_trusted: bool | None = None
    dns_configured: bool | None = None
    postmaster_configured: bool | None = None
    activation: str | None = None
    legacy: tuple[LegacyFinding, ...] = ()


@dataclass(frozen=True)
class Reason:
    code: str
    status: str
    text: str


@dataclass(frozen=True)
class Readiness:
    level: Level
    headline: str
    stage: Stage
    stage_label: str
    reasons: tuple[Reason, ...]
    activation: str | None = None
    legacy: tuple[LegacyFinding, ...] = ()


# code, fact name, text when failed, text when not observed
_CHECKS = (
    (
        "dms",
        "dms_reachable",
        "DMS could not be read; the mail server is down or unreachable.",
        "DMS has not been read yet.",
    ),
    ("version", "version_confirmed", "The DMS version is not confirmed.", "The DMS version has not been checked."),
    ("tls", "tls_trusted", "The TLS certificate is not trusted by mail clients.", "TLS trust has not been verified."),
    (
        "dns",
        "dns_configured",
        "The DNS records for the mail domain are missing.",
        "The DNS records have not been verified.",
    ),
    (
        "postmaster",
        "postmaster_configured",
        "The postmaster mailbox is not configured.",
        "The postmaster mailbox has not been verified.",
    ),
)


def assess(facts: ReadinessFacts) -> Readiness:
    reasons = tuple(
        Reason(code, "failed" if value is False else "unknown", failed if value is False else unknown)
        for code, name, failed, unknown in _CHECKS
        if (value := getattr(facts, name)) is not True
    )
    if facts.setup_offered:
        level = Level.SETUP_REQUIRED
    elif reasons:
        level = Level.NOT_PRODUCTION_READY
    else:
        level = Level.READY
    stage = _stage(facts)
    return Readiness(level, _HEADLINES[level], stage, _STAGE_LABELS[stage], reasons, facts.activation, facts.legacy)


def _stage(facts: ReadinessFacts) -> Stage:
    if facts.dms_reachable and facts.version_confirmed:
        return Stage.OPERATIONAL
    if facts.prepared or facts.dms_reachable:
        return Stage.PREPARED
    if facts.prepared is False:
        return Stage.NOT_STARTED
    return Stage.UNKNOWN
