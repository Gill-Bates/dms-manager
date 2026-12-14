#!/usr/bin/env python3
#
# app/services/readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""What the GUI says about operational readiness (Requirements 8 and 12 of the first-start task).
Pure apart from the DMS abort text read from the executor: it adds up facts that their owners observed.
A fact nobody observed is None and counts as unknown, and the container healthcheck is deliberately no input,
so reachability alone never means production ready. READY follows only from the freshly measured check facts.
The activation state can block READY ("failed", "starting") but never grants it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from app.adapters.version_declaration import LockState
from app.executor_link import probe_failure
from app.services.read_state import BADGE_KEY_PENDING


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
    dns_detail: str = ""
    postmaster_configured: bool | None = None
    activation: str | None = None
    adapter_selected: bool | None = None
    adapter_detail: str = ""
    dms_pending: bool | None = None
    version_lock: str | None = None
    dms_partial: bool | None = None
    dms_failure: str = ""
    executor_busy: bool = False


@dataclass(frozen=True)
class Reason:
    code: str
    status: str
    text: str
    label: str = ""
    next_step: str = ""


@dataclass(frozen=True)
class Readiness:
    level: Level
    headline: str
    stage: Stage
    stage_label: str
    reasons: tuple[Reason, ...]
    activation: str | None = None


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


# Open reasons the dashboard banner and the setup page both count.
PRODUCTION_CODES = frozenset({"tls", "dns", "postmaster"})
_LABELS = {
    "dms": ("Mail server", "Check the service status page."),
    "version": ("DMS version", "Check the service status page."),
    "tls": ("TLS trust", "Install a certificate from a public authority and verify it."),
    "dns": (
        "DNS records",
        (
            "Publish the MX, SPF, DKIM and DMARC records at your DNS provider, then run the DNS check on the "
            "Domains page. The reverse DNS (PTR) record is not checked."
        ),
    ),
    "postmaster": ("Postmaster mailbox", "Create the postmaster mailbox and verify its login."),
}


_ACTIVATION_FAILED = "failed"
_ACTIVATION_AWAITING_APPLY = "starting"


def production_reasons(readiness: Readiness | None) -> tuple[Reason, ...]:
    """The open production readiness items; the one list behind the banner count and the setup page."""
    if readiness is None or readiness.level is Level.READY:
        return ()
    return tuple(reason for reason in readiness.reasons if reason.code in PRODUCTION_CODES)


def _with_executor_failure(facts: ReadinessFacts) -> ReadinessFacts:
    """The executor knows an abort at once; the cached snapshot may still show the DMS that was running before it."""
    known, failure = probe_failure()
    if not known:
        # An inconclusive probe cannot disprove a complete positive snapshot; it only finds fresh aborts.
        if facts.dms_reachable is False or (
            facts.dms_reachable is True and not facts.dms_partial and not facts.dms_pending
        ):
            return facts
        return replace(facts, dms_reachable=None, executor_busy=True)
    if not failure:
        return facts
    return replace(facts, dms_reachable=False, dms_partial=False, dms_pending=False, dms_failure=failure)


def assess(facts: ReadinessFacts) -> Readiness:
    facts = _with_executor_failure(facts)
    reasons = tuple(
        Reason(
            code,
            "failed" if value is False else "unknown",
            _text(code, failed if value is False else unknown, facts),
            *_LABELS[code],
        )
        for code, name, failed, unknown in _CHECKS
        if (value := getattr(facts, name)) is not True
    )
    if facts.activation == _ACTIVATION_FAILED:
        reasons += (
            Reason(
                "activation",
                "failed",
                "The automatic activation failed.",
                "Activation",
                "Open the setup page and retry the activation.",
            ),
        )
    elif facts.activation == _ACTIVATION_AWAITING_APPLY:
        reasons += (
            Reason(
                "activation",
                "unknown",
                "External apply pending; the written configuration is not confirmed active yet.",
                "Activation",
                "Wait for the mail server to apply the configuration, then check again.",
            ),
        )
    if facts.setup_offered:
        level = Level.SETUP_REQUIRED
    elif reasons:
        level = Level.NOT_PRODUCTION_READY
    else:
        level = Level.READY
    stage = _stage(facts)
    return Readiness(level, _HEADLINES[level], stage, _STAGE_LABELS[stage], reasons, facts.activation)


def _text(code: str, text: str, facts: ReadinessFacts) -> str:
    """The DNS reason names the records that were found missing or could not be looked up; the DMS reason the abort."""
    if code == "dns" and facts.dns_detail:
        return f"{text.rstrip('.')}: {facts.dns_detail}."
    if code == "dms" and facts.executor_busy:
        return EXECUTOR_BUSY_REASON
    if code == "dms" and facts.dms_failure:
        return f"{text.rstrip('.')}: {facts.dms_failure}."
    return text


def _stage(facts: ReadinessFacts) -> Stage:
    if facts.dms_reachable and facts.version_confirmed:
        return Stage.OPERATIONAL
    if facts.prepared or facts.dms_reachable:
        return Stage.PREPARED
    if facts.prepared is False:
        return Stage.NOT_STARTED
    return Stage.UNKNOWN


class ConnectionState(StrEnum):
    CONNECTED = "connected"
    PENDING = "pending"
    VERSION_CHECKING = "version_checking"
    VERSION_NOT_CONFIRMED = "version_not_confirmed"
    NOT_CONNECTED = "not_connected"
    NO_ADAPTER = "no_adapter"


class NextStepTarget(StrEnum):
    SETUP = "setup"
    SERVICES = "services"


@dataclass(frozen=True)
class DmsConnection:
    """The one answer to "is the DMS connected"; ``badge`` is a key of the status vocabulary, empty when connected."""

    state: ConnectionState
    title: str = ""
    badge: str = ""
    reason: str = ""
    next_step: str = ""
    target: NextStepTarget | None = None

    @property
    def connected(self) -> bool:
        return self.state is ConnectionState.CONNECTED


TITLE_NOT_CONNECTED = "Mail server not connected"
TITLE_VERSION_NOT_CONFIRMED = "Mail server version not confirmed"
TITLE_PENDING = "Mail server is being read"
TITLE_NO_ADAPTER = "No adapter for this mail server"
PARTIAL_READ_REASON = "Part of the mail server state could not be read yet; it is read again in the background."
EXECUTOR_BUSY_REASON = "The executor is busy; the mail server state is checked again."
NO_ADAPTER_REASON = "No DMS adapter is active for this mail server version."
SETUP_NEXT_STEP = "Open the setup page to finish the mail server setup."
_REASONS = {code: (failed, unknown) for code, _name, failed, unknown in _CHECKS}


def connection(facts: ReadinessFacts) -> DmsConnection:
    """Derives the DMS connection from the facts alone: no adapter, unconfirmed version, first read, unreachable DMS.
    An unconfirmed version outranks reachability because its reads fail for that very reason."""
    facts = _with_executor_failure(facts)
    dms_failed, dms_unknown = _REASONS["dms"]
    version_failed, version_unknown = _REASONS["version"]
    if facts.adapter_selected is False:
        return _signal(
            facts, ConnectionState.NO_ADAPTER, TITLE_NO_ADAPTER, "failed", facts.adapter_detail or NO_ADAPTER_REASON
        )
    if facts.version_confirmed is False and facts.version_lock != LockState.UNREACHABLE.value:
        if facts.version_lock == LockState.CHECKING.value:
            return _signal(
                facts, ConnectionState.VERSION_CHECKING, TITLE_VERSION_NOT_CONFIRMED, BADGE_KEY_PENDING, version_unknown
            )
        return _signal(
            facts, ConnectionState.VERSION_NOT_CONFIRMED, TITLE_VERSION_NOT_CONFIRMED, "unknown", version_failed
        )
    if facts.version_confirmed is False or (facts.dms_reachable is False and not facts.dms_partial):
        failure = facts.dms_failure
        reason = f"{dms_failed.rstrip('.')}: {failure}." if failure else dms_failed
        return _signal(facts, ConnectionState.NOT_CONNECTED, TITLE_NOT_CONNECTED, "unavailable", reason)
    # Connected needs a positive observation of each fact; an unobserved one stays pending.
    observed = facts.adapter_selected is True and facts.version_confirmed is True and facts.dms_reachable is True
    if facts.dms_partial or facts.dms_pending or not observed:
        reason = (
            PARTIAL_READ_REASON if facts.dms_partial else EXECUTOR_BUSY_REASON if facts.executor_busy else dms_unknown
        )
        return _signal(facts, ConnectionState.PENDING, TITLE_PENDING, BADGE_KEY_PENDING, reason)
    return DmsConnection(ConnectionState.CONNECTED)


def _signal(facts: ReadinessFacts, state: ConnectionState, title: str, badge: str, reason: str) -> DmsConnection:
    if facts.setup_offered:
        return DmsConnection(state, title, badge, reason, SETUP_NEXT_STEP, NextStepTarget.SETUP)
    return DmsConnection(state, title, badge, reason, _LABELS["dms"][1], NextStepTarget.SERVICES)
