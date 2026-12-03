#!/usr/bin/env python3
#
# app/services/readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""What the GUI says about operational readiness (Requirements 8 and 12 of the first-start task).
Pure: it adds up facts that their owners observed. A fact nobody observed is None and counts as unknown,
and the container healthcheck is deliberately no input, so reachability alone never means production ready.
READY follows only from the freshly measured check facts. The activation state can block READY ("failed",
"awaiting_external_apply") but never grants it: "restored" and every other state add no reason and imply no success.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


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
_ACTIVATION_AWAITING_APPLY = "awaiting_external_apply"


def production_reasons(readiness: Readiness | None) -> tuple[Reason, ...]:
    """The open production readiness items; the one list behind the banner count and the setup page."""
    if readiness is None or readiness.level is Level.READY:
        return ()
    return tuple(reason for reason in readiness.reasons if reason.code in PRODUCTION_CODES)


def assess(facts: ReadinessFacts) -> Readiness:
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
    """The DNS reason names the records that were found missing or could not be looked up."""
    if code == "dns" and facts.dns_detail:
        return f"{text.rstrip('.')}: {facts.dns_detail}."
    return text


def _stage(facts: ReadinessFacts) -> Stage:
    if facts.dms_reachable and facts.version_confirmed:
        return Stage.OPERATIONAL
    if facts.prepared or facts.dms_reachable:
        return Stage.PREPARED
    if facts.prepared is False:
        return Stage.NOT_STARTED
    return Stage.UNKNOWN
