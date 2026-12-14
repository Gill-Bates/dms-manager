#!/usr/bin/env python3
#
# app/services/onboarding_progress.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The progress of the automatic activation as an ordered checklist the setup page can poll.

Pure mapping from the stored activation record to items: an item passes only on passed measurements, a later item
stays pending until its prerequisites passed, and only a failure or the end of the start window carries a problem.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from app.services.onboarding_verification import Check, CheckName, CheckResult

if TYPE_CHECKING:
    from collections.abc import Mapping

DNS_ADVISORY = "The DNS check covers MX, SPF, DKIM, and DMARC; reverse DNS (PTR) is not checked."
LOGIN_PROMPT = (
    "The mail server is ready for its final authentication check. Enter the postmaster password once to continue."
)
_WRITE_CORRECTION = "Check that the configured staging directory exists and is writable by the manager, then try again."
_COMPOSE_LOGS = "docker compose logs mailserver"
_SECONDS_PER_MINUTE = 60


class ItemName(StrEnum):
    CONFIGURATION_WRITTEN = "configuration_written"
    MAIL_SERVER_REACHABLE = "mail_server_reachable"
    TLS_CONFIGURATION = "tls_configuration"
    POSTMASTER_AUTHENTICATION = "postmaster_authentication"


class ItemState(StrEnum):
    PENDING = "pending"
    WAITING = "waiting"
    CHECKING = "checking"
    PASSED = "passed"
    ACTION_REQUIRED = "action_required"
    FAILED = "failed"


class Phase(StrEnum):
    """The three states the setup page shows: checks run, setup succeeded, or the admin must act."""

    CHECKING = "checking"
    SUCCEEDED = "succeeded"
    ACTION_REQUIRED = "action_required"


class StageName(StrEnum):
    CONFIGURATION_WRITTEN = "configuration_written"
    MAIL_SERVER_STARTING = "mail_server_starting"
    SERVICES_CHECKED = "services_checked"


class StageState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class MailServerState(StrEnum):
    NOT_CONFIGURED = "not_configured"
    STARTING = "starting"
    RUNNING = "running"
    FAILED = "failed"


@dataclass(frozen=True)
class StageProblem:
    """One precise message; ``technical`` (ports, probe results, docker commands) belongs behind a details toggle."""

    cause: str
    value: str
    correction: str
    technical: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProgressItem:
    name: ItemName
    label: str
    state: ItemState
    detail: str
    problem: StageProblem | None = None


@dataclass(frozen=True)
class Stage:
    """Three-stage projection of the ordered activation checklist."""

    name: StageName
    label: str
    state: StageState
    detail: str
    problems: tuple[StageProblem, ...] = ()


@dataclass(frozen=True)
class ActivationProgress:
    """``mail_server_running`` (measured) and ``production_ready`` (running and publicly trusted) stay apart."""

    items: tuple[ProgressItem, ...]
    phase: Phase
    timed_out: bool
    mail_server: MailServerState
    finished: bool
    mail_server_running: bool
    production_ready: bool
    production_blockers: tuple[str, ...]
    advisories: tuple[str, ...]
    not_measured: tuple[str, ...]
    checks: tuple[Check, ...]
    message: str
    login_needed: bool = False
    window_remaining_seconds: int | None = None

    @property
    def error(self) -> ProgressItem | None:
        """The one item whose problem is the main message; at most one item carries a problem."""
        return next((item for item in self.items if item.problem is not None), None)

    @property
    def version(self) -> str:
        """A marker that changes only with what the admin sees; time-dependent values are left out."""
        error = self.error
        problem = None if error is None else error.problem
        state = {
            "phase": self.phase.value,
            "timed_out": self.timed_out,
            "login_needed": self.login_needed,
            "blockers": list(self.production_blockers),
            "items": [[item.name.value, item.state.value, item.detail] for item in self.items],
            "error": None if problem is None else [problem.cause, problem.value, problem.correction],
        }
        return hashlib.sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()[:16]

    @property
    def retryable(self) -> bool:
        return any(item.state is ItemState.FAILED for item in self.items)

    @property
    def stages(self) -> tuple[Stage, ...]:
        return _legacy_stages(self.items)

    @property
    def failed_stage(self) -> StageName | None:
        return next((stage.name for stage in self.stages if stage.state is StageState.FAILED), None)


_LABELS = {
    ItemName.CONFIGURATION_WRITTEN: "Configuration written",
    ItemName.MAIL_SERVER_REACHABLE: "Mail server reachable",
    ItemName.TLS_CONFIGURATION: "TLS and configuration verified",
    ItemName.POSTMASTER_AUTHENTICATION: "Postmaster authentication verified",
}
_STAGE_LABELS = {
    StageName.CONFIGURATION_WRITTEN: "Configuration written",
    StageName.MAIL_SERVER_STARTING: "Mail server starting",
    StageName.SERVICES_CHECKED: "Services checked",
}
_REACHABLE = (CheckName.SERVICE_AVAILABLE, CheckName.SMTP, CheckName.IMAP)
_AUTHENTICATION = (CheckName.POSTMASTER, CheckName.AUTH_ACCEPTED, CheckName.AUTH_REJECTED)
_TLS_REQUIRED = (
    CheckName.TLS_HOSTNAME,
    CheckName.TLS_CERTIFICATE,
    CheckName.START_PARAMETERS,
    CheckName.VERSION,
    CheckName.IMAGE_DIGEST,
    CheckName.TARGET_STATE,
)
_AUTHENTICATION_REQUIRED = _AUTHENTICATION
_TLS_PRIORITY = (
    CheckName.TLS_HOSTNAME,
    CheckName.TLS_CERTIFICATE,
    CheckName.START_PARAMETERS,
    CheckName.VERSION,
    CheckName.IMAGE_DIGEST,
    CheckName.TARGET_STATE,
)
_NOT_STARTED = {None, "not_activated"}
_REFUSED_FLAG = "login_refused"
_PENDING_TEXT = "Waiting for the summary to be confirmed. Until then the mail server restarts without configuration."


@dataclass(frozen=True)
class Display:
    """What the page shows beside the stored stages: the login prompt and the measured DNS verdict."""

    login_needed: bool = False
    dns_status: tuple[bool | None, str] | None = None


def build_progress(
    record: Mapping[str, Any] | None,
    *,
    endpoint: str,
    display: Display | None = None,
    window_seconds: float = 0.0,
    window_remaining: float | None = None,
) -> ActivationProgress:
    """The items for one stored activation record; ``endpoint`` is the host the measurements ran against."""
    display = display or Display()
    login_needed = display.login_needed
    state = (record or {}).get("state")
    if not record or state in _NOT_STARTED:
        return _assemble(
            record,
            display,
            (_item(ItemName.CONFIGURATION_WRITTEN, ItemState.PENDING, _PENDING_TEXT),),
        )
    if record.get("failed_stage") == StageName.CONFIGURATION_WRITTEN.value:
        declared = record.get("problem") or {}
        problem = StageProblem(
            str(declared.get("cause", "The start files could not be written")),
            str(record.get("target", "the managed directory")),
            str(declared.get("correction", _WRITE_CORRECTION)),
            (str(record.get("reason", "")),),
        )
        failed = (_item(ItemName.CONFIGURATION_WRITTEN, ItemState.FAILED, "", problem),)
        return _assemble(record, display, failed)
    checks = record_checks(record)
    timed_out = state == "failed"
    items = [_item(ItemName.CONFIGURATION_WRITTEN, ItemState.PASSED, "The start files are in place.")]
    context = _Context(checks, record, endpoint, timed_out, login_needed, window_seconds)
    for name, build in _BUILDERS:
        ready = all(item.state is ItemState.PASSED for item in items)
        items.append(build(context) if ready else _item(name, ItemState.PENDING, ""))
    progress = _assemble(record, display, tuple(items), checks, timed_out=timed_out)
    return replace(progress, window_remaining_seconds=_remaining(window_remaining, progress))


@dataclass(frozen=True)
class _Context:
    checks: tuple[Check, ...]
    record: Mapping[str, Any]
    endpoint: str
    timed_out: bool
    login_needed: bool
    window_seconds: float

    def group(self, names: tuple[CheckName, ...]) -> list[Check]:
        return [check for check in self.checks if check.name in names]

    def tls(self) -> list[Check]:
        return [check for check in self.checks if check.name not in _REACHABLE and check.name not in _AUTHENTICATION]


def record_checks(record: Mapping[str, Any]) -> tuple[Check, ...]:
    """The measured checks stored in an activation record."""
    return tuple(
        Check(CheckName(item["name"]), CheckResult(item["result"]), item["detail"]) for item in record.get("checks", [])
    )


def _item(name: ItemName, state: ItemState, detail: str, problem: StageProblem | None = None) -> ProgressItem:
    return ProgressItem(name, _LABELS[name], state, detail, problem)


def _all_passed(group: list[Check]) -> bool:
    return all(check.result is CheckResult.PASSED for check in group)


def _window_text(seconds: float) -> str:
    if seconds >= _SECONDS_PER_MINUTE:
        minutes = round(seconds / _SECONDS_PER_MINUTE)
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{round(seconds)} seconds"


def _technical(checks: list[Check]) -> tuple[str, ...]:
    return tuple(f"{check.name.value}: {check.result.value} ({check.detail})" for check in checks)


def _reachable(context: _Context) -> ProgressItem:
    name = ItemName.MAIL_SERVER_REACHABLE
    group = context.group(_REACHABLE)
    if group and len(group) == len(_REACHABLE) and _all_passed(group):
        return _item(name, ItemState.PASSED, "SMTP 25 and IMAPS 993 answer.")
    if context.timed_out:
        open_checks = [check for check in group if check.result is not CheckResult.PASSED]
        ports = _ports(open_checks)
        problem = StageProblem(
            f"The mail server did not become reachable within {_window_text(context.window_seconds)}",
            f"{context.endpoint}:{ports}",
            "Check that the mail server container is running and not restarting, then press Try again.",
            (*_technical(open_checks), "Run `docker compose ps`.", f"Run `{_COMPOSE_LOGS}`."),
        )
        return _item(name, ItemState.FAILED, "", problem)
    if group:
        return _item(name, ItemState.WAITING, "Starting Mail Server! Please wait ...")
    return _item(name, ItemState.CHECKING, "Checking SMTP and IMAP.")


def _ports(checks: list[Check]) -> str:
    named = {check.name for check in checks}
    ports = [port for port, check in (("25", CheckName.SMTP), ("993", CheckName.IMAP)) if check in named]
    return " and ".join(ports) or "25 and 993"


def _tls_configuration(context: _Context) -> ProgressItem:
    name = ItemName.TLS_CONFIGURATION
    group = context.tls()
    not_measured = {CheckName(value) for value in context.record.get("not_measured", ())}
    required = set(_TLS_REQUIRED) - not_measured
    if {check.name for check in group} >= required and _all_passed(group):
        return _item(name, ItemState.PASSED, "The certificate, hostname and running configuration match.")
    open_checks = [check for check in group if check.result is not CheckResult.PASSED]
    if context.timed_out:
        return _item(name, ItemState.FAILED, "", _tls_problem(open_checks, context))
    mismatch = any(check.result is CheckResult.FAILED for check in open_checks)
    if mismatch:
        return _item(name, ItemState.WAITING, "The mail server is taking over the new configuration.")
    return _item(name, ItemState.CHECKING, "Verifying the certificate and configuration.")


def _tls_problem(open_checks: list[Check], context: _Context) -> StageProblem:
    expected = context.record.get("expected", {})
    hostname = str(expected.get("OVERRIDE_HOSTNAME", ""))
    lead = min(open_checks, key=lambda check: _TLS_PRIORITY.index(check.name), default=None)
    measured = "could not be measured" if lead is not None and lead.result is CheckResult.UNKNOWN else "failed"
    detail = "" if lead is None else lead.detail
    if lead is not None and lead.name in {CheckName.TLS_CERTIFICATE, CheckName.TLS_HOSTNAME}:
        return StageProblem(
            f"The certificate the mail server presents {measured}: {detail}",
            hostname,
            f"Remove the certificate files in ./mailserver/certs and run the wizard again, or provide a certificate "
            f"that covers {hostname or 'the mail hostname'}.",
            _technical(open_checks),
        )
    if lead is not None and lead.name is CheckName.START_PARAMETERS:
        return StageProblem(
            f"The running mail server does not use the wizard's values ({measured}: {detail})",
            hostname,
            "The hostname and mail domain come only from the wizard; press Try again to apply the staged values again.",
            _technical(open_checks),
        )
    label = "the configuration" if lead is None else lead.name.value
    return StageProblem(
        f"The mail server's {label} {measured}: {detail}",
        label,
        "Press Try again. If it keeps failing, the technical details name the check.",
        _technical(open_checks),
    )


def _authentication(context: _Context) -> ProgressItem:
    name = ItemName.POSTMASTER_AUTHENTICATION
    group = context.group(_AUTHENTICATION)
    address = str(context.record.get("expected", {}).get("POSTMASTER_ADDRESS", ""))
    if {check.name for check in group} >= set(_AUTHENTICATION_REQUIRED) and _all_passed(group):
        return _item(name, ItemState.PASSED, "The postmaster login works and a wrong password is refused.")
    if context.timed_out:
        return _item(name, ItemState.FAILED, "", _authentication_problem(group, address))
    if context.login_needed:
        problem = None
        if context.record.get(_REFUSED_FLAG):
            problem = StageProblem(
                "The mail server refused the postmaster password",
                address,
                "Enter the password you chose for the postmaster account in this setup.",
            )
        return _item(name, ItemState.ACTION_REQUIRED, LOGIN_PROMPT, problem)
    return _item(name, ItemState.CHECKING, "Verifying the postmaster login.")


def _authentication_problem(group: list[Check], address: str) -> StageProblem:
    open_checks = [check for check in group if check.result is not CheckResult.PASSED]
    rejected = next((check for check in open_checks if check.name is CheckName.AUTH_REJECTED), None)
    if rejected is not None and rejected.result is CheckResult.FAILED:
        return StageProblem(
            "The mail server accepted a wrong password",
            address,
            "Do not expose ports 25 and 993 until this is fixed; check the dovecot authentication settings.",
            (*_technical(open_checks), f"Run `{_COMPOSE_LOGS}`."),
        )
    failed = any(check.result is CheckResult.FAILED for check in open_checks)
    return StageProblem(
        f"The postmaster login with the wizard password {'was refused' if failed else 'could not be verified'}",
        address,
        "Press Try again once the mail server has loaded its accounts. If the manager was restarted meanwhile, "
        "enter the password again when asked.",
        (*_technical(open_checks), f"Run `{_COMPOSE_LOGS}`."),
    )


_BUILDERS = (
    (ItemName.MAIL_SERVER_REACHABLE, _reachable),
    (ItemName.TLS_CONFIGURATION, _tls_configuration),
    (ItemName.POSTMASTER_AUTHENTICATION, _authentication),
)


def ready_for_login(checks: tuple[Check, ...], record: Mapping[str, Any] | None = None) -> bool:
    """Whether every measured check before the postmaster login passed."""
    context = _Context(checks, record or {}, "", timed_out=False, login_needed=False, window_seconds=0.0)
    return _reachable(context).state is ItemState.PASSED and _tls_configuration(context).state is ItemState.PASSED


def _legacy_stages(items: tuple[ProgressItem, ...]) -> tuple[Stage, ...]:
    by_name = {item.name: item for item in items}
    written = by_name.get(ItemName.CONFIGURATION_WRITTEN, _pending_item(ItemName.CONFIGURATION_WRITTEN))
    reachable = by_name.get(ItemName.MAIL_SERVER_REACHABLE, _pending_item(ItemName.MAIL_SERVER_REACHABLE))
    later = [
        by_name.get(name, _pending_item(name))
        for name in (ItemName.TLS_CONFIGURATION, ItemName.POSTMASTER_AUTHENTICATION)
    ]
    stages = [
        Stage(
            StageName.CONFIGURATION_WRITTEN,
            _STAGE_LABELS[StageName.CONFIGURATION_WRITTEN],
            _stage_state(written, running=False),
            written.detail,
            _problems([written]),
        ),
        Stage(
            StageName.MAIL_SERVER_STARTING,
            _STAGE_LABELS[StageName.MAIL_SERVER_STARTING],
            _stage_state(reachable, running=True),
            reachable.detail,
            _problems([reachable]),
        ),
    ]
    if any(item.state is ItemState.FAILED for item in later):
        state = StageState.FAILED
    elif all(item.state is ItemState.PASSED for item in later):
        state = StageState.SUCCEEDED
    elif reachable.state is not ItemState.PASSED:
        state = StageState.PENDING
    else:
        state = StageState.RUNNING
    detail = next((item.detail for item in later if item.state is not ItemState.PASSED), "Every measured check passed.")
    stages.append(
        Stage(StageName.SERVICES_CHECKED, _STAGE_LABELS[StageName.SERVICES_CHECKED], state, detail, _problems(later))
    )
    return tuple(stages)


def _pending_item(name: ItemName) -> ProgressItem:
    return _item(name, ItemState.PENDING, "")


def _stage_state(item: ProgressItem, *, running: bool) -> StageState:
    if item.state is ItemState.PASSED:
        return StageState.SUCCEEDED
    if item.state is ItemState.FAILED:
        return StageState.FAILED
    if item.state is ItemState.PENDING:
        return StageState.PENDING
    return StageState.RUNNING if running else StageState.PENDING


def _problems(items: list[ProgressItem]) -> tuple[StageProblem, ...]:
    return tuple(item.problem for item in items if item.problem is not None)


def _assemble(
    record: Mapping[str, Any] | None,
    display: Display,
    items: tuple[ProgressItem, ...],
    checks: tuple[Check, ...] = (),
    *,
    timed_out: bool = False,
) -> ActivationProgress:
    login_needed = display.login_needed
    full = tuple(_pending_item(name) for name in ItemName)[len(items) :]
    items = (*items, *full)
    failed = any(item.state is ItemState.FAILED for item in items)
    finished = all(item.state is ItemState.PASSED for item in items)
    passed = {check.name for check in checks if check.result is CheckResult.PASSED}
    running = finished and set(_REACHABLE) <= passed
    blockers: list[str] = []
    if not finished:
        blockers.append("The services are not verified yet.")
    if not (record or {}).get("tls_trusted", False):
        blockers.append(
            "The TLS certificate is not publicly trusted: mail clients and other servers will warn or refuse."
        )
    unmeasured = tuple((record or {}).get("not_measured", ()))
    if unmeasured:
        blockers.append("Production readiness is unverified because required deployment checks were not measured.")
    refused = (record or {}).get("starting_point_refused")
    if refused:
        blockers.append(
            f"No starting point was saved after the setup ({refused}); review the changes page before applying changes."
        )
    dns_configured, dns_detail = display.dns_status or (None, "")
    if running and dns_configured is not True:
        if dns_configured is False:
            detail = f" {dns_detail}." if dns_detail else ""
            blockers.append(f"The DNS records do not match the mail server.{detail} Check DNS on the Domains page.")
        else:
            blockers.append("DNS records have not been verified. Check DNS on the Domains page.")
    if finished:
        phase, mail_server = Phase.SUCCEEDED, MailServerState.RUNNING
    elif failed or any(item.state is ItemState.ACTION_REQUIRED for item in items):
        phase = Phase.ACTION_REQUIRED
        mail_server = MailServerState.FAILED if failed else MailServerState.STARTING
    else:
        phase = Phase.CHECKING
        pending = items[0].state is ItemState.PENDING
        mail_server = MailServerState.NOT_CONFIGURED if pending else MailServerState.STARTING
    return ActivationProgress(
        items=items,
        phase=phase,
        timed_out=timed_out,
        mail_server=mail_server,
        finished=finished,
        mail_server_running=running,
        production_ready=running and not blockers,
        production_blockers=tuple(blockers),
        advisories=(DNS_ADVISORY,),
        not_measured=tuple(str(name) for name in unmeasured),
        checks=checks,
        message=LOGIN_PROMPT if login_needed else "",
        login_needed=login_needed,
    )


def _remaining(seconds: float | None, progress: ActivationProgress) -> int | None:
    """The start window left; only while checks run, because a failed or finished flow has no running window."""
    if seconds is None or progress.phase is not Phase.CHECKING or progress.items[0].state is ItemState.PENDING:
        return None
    return max(0, math.ceil(seconds))
