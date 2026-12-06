#!/usr/bin/env python3
#
# app/web/views/onboarding.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Setup wizard pages: presentation and orchestration over OnboardingService, whose rules stay in the service."""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError

from app.adapters.version_declaration import SHIPPED_RELEASE
from app.auth.service import AuthError
from app.services.onboarding import (
    IdentityInput,
    OnboardingError,
    OnboardingErrorCode,
    OnboardingService,
    OnboardingStep,
    Progress,
)
from app.services.onboarding_activation import ACTIVATION_EVENT, ActivationError, ActivationState, LoginOutcome
from app.services.onboarding_profile import assess_profile
from app.services.onboarding_progress import ItemState
from app.services.onboarding_tls import TlsInput, TlsMode
from app.services.ports import PermissionDeniedError
from app.web.support import TOAST_TRIGGER, Ctx, FormValues, Notice, first, page, raw_value, render
from app.web.text import error_text

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.services.onboarding_activation import ActivationService
    from app.services.onboarding_progress import ActivationProgress

router = APIRouter()
BODY = "web/onboarding_body.html"
STEP = "web/onboarding_step.html"
_STEPS = tuple(OnboardingStep)
_PAGE_STYLES = ["/static/css/onboarding.css"]
_PAGE_SCRIPTS = ["/static/js/onboarding.js"]


def _service(ctx: Ctx) -> OnboardingService | None:
    return ctx.services.onboarding


def _activation_state(ctx: Ctx) -> ActivationState | None:
    """The stored activation state; None when the service is not wired or the viewer may not read it."""
    service = ctx.services.activation
    if service is None:
        return None
    try:
        return service.status(ctx.principal).state
    except PermissionDeniedError, ActivationError:
        return None


def _login_needed(ctx: Ctx) -> bool:
    """Whether the lost postmaster password must be entered again; False when it cannot be told."""
    service = ctx.services.activation
    if service is None:
        return False
    try:
        return service.login_needed(ctx.principal)
    except PermissionDeniedError, ActivationError:
        return False


# The wording is the only place the outcomes are told apart for the user; only VERIFIED is a success.
_LOGIN_NOTICES = {
    LoginOutcome.VERIFIED: Notice("success", "Verified", "The postmaster login works. The mail server is verified."),
    LoginOutcome.LOGIN_ACCEPTED: Notice(
        "warning",
        "Login accepted, not verified yet",
        "The postmaster login works, but other checks of the mail server are still open. This page keeps measuring.",
    ),
    LoginOutcome.REFUSED: Notice(
        "error",
        "Authentication check failed",
        "The mail server refused this postmaster password. Enter the password you chose for the postmaster "
        "account in this setup. Trying again makes sense.",
    ),
    LoginOutcome.REJECTION_FAILED: Notice(
        "error",
        "Authentication check failed",
        "The mail server accepted a wrong password, so authentication is not safe. Do not expose ports 25 and 993; "
        "check the dovecot authentication settings, then enter the password again.",
    ),
    LoginOutcome.UNREACHABLE: Notice(
        "warning",
        "Mail server not reachable",
        "The mail server stopped answering on IMAPS 993, so the password was not checked. This page keeps "
        "checking; enter the password again once the mail server answers.",
    ),
    LoginOutcome.PROBE_ERROR: Notice(
        "warning",
        "Check could not run",
        "The login check failed inside the manager before it reached the mail server. Not verified; try again.",
    ),
    LoginOutcome.NOT_MEASURED: Notice(
        "warning",
        "Not verified",
        "The login check gave no clear result. Nothing is verified; try again once the mail server is up.",
    ),
}


def _context(ctx: Ctx, progress: Progress | None, **extra: Any) -> dict[str, Any]:
    """What every step template needs; secrets are never part of it."""
    context: dict[str, Any] = {
        "view": "unavailable" if progress is None else progress.step.value,
        "progress": progress,
        "step_number": None if progress is None else _STEPS.index(progress.step) + 1,
        "step_total": len(_STEPS),
        "steps": [step.value for step in _STEPS],
        "administrator": ctx.principal.name,
        "values": {},
        "errors": {},
        "reason": None,
        "owner": None,
        "login_needed": False,
        "hostname_suggested": False,
    }
    if progress is not None and progress.step is OnboardingStep.PROFILE:
        context["dms_version"] = SHIPPED_RELEASE.version
    if progress is not None and progress.step in {OnboardingStep.SUMMARY, OnboardingStep.CONFIRMED}:
        context |= _summary(ctx, progress)
    service = _service(ctx)
    # A posted form (even with an emptied field) and a saved identity win over the suggestion.
    if context["view"] == "identity" and service is not None and "values" not in extra and not progress.identity:
        suggestion = service.suggested_hostname()
        if suggestion:
            context["values"] = {"hostname": suggestion}
            context["hostname_suggested"] = True
    state = _activation_state(ctx)
    started = state not in (None, ActivationState.NOT_ACTIVATED)
    context["activation_started"] = started
    # Once the start files are written the guided progress replaces the wizard, also after a reload or a restart.
    confirmed = progress is not None and progress.step is OnboardingStep.CONFIRMED
    if confirmed or (progress is None and started and extra.get("reason", "unavailable") == "unavailable"):
        context["view"] = "activation"
        context["login_needed"] = _login_needed(ctx)
    return context | extra


def _summary(ctx: Ctx, progress: Progress) -> dict[str, Any]:
    profile = assess_profile(ctx.services.matrix)
    tls = progress.tls
    warnings: list[str] = []
    if tls is None or not tls.production_ready:
        warnings.append("TLS is not publicly trusted: mail clients and other servers will warn or refuse.")
    if tls is not None:
        warnings.extend(tls.warnings)
    warnings.append(
        "DNS records (MX, SPF, DKIM, DMARC) are not checked by this wizard; the dashboard looks them up after "
        "the setup. PTR is not checked."
    )
    checks = [
        ("Identity inputs validated", True),
        ("TLS input validated", tls is not None),
        ("Mail server baseline applied", not profile.conflicts),
        ("Recovery package exported and confirmed", progress.recovery_confirmed),
        ("Running DMS verified", False),
    ]
    return {
        "profile": profile,
        "summary_warnings": warnings,
        "summary_checks": checks,
        "production_ready": bool(tls and tls.production_ready and not profile.conflicts),
    }


def _answer(
    ctx: Ctx,
    progress: Progress | None,
    *,
    status: int = HTTPStatus.OK,
    notice: Notice | None = None,
    **extra: Any,
) -> HTMLResponse:
    """The step again; an action's one-time response travels only as a toast (DMS-TOAST-001), never inline."""
    headers = {"Cache-Control": "no-store"}
    if notice is not None:
        toast = {"kind": notice.kind, "title": notice.title, "text": notice.text}
        headers["HX-Trigger"] = json.dumps({TOAST_TRIGGER: toast})
    return render(ctx, STEP, _context(ctx, progress, **extra), status_code=status, headers=headers)


def _current(ctx: Ctx, service: OnboardingService) -> Progress:
    return service.progress(ctx.principal)


def _progress_or_none(ctx: Ctx, service: OnboardingService | None) -> Progress | None:
    if service is None:
        return None
    try:
        return _current(ctx, service)
    except OnboardingError, PermissionDeniedError:
        return None


def _refused(ctx: Ctx, service: OnboardingService | None, error: Exception, **extra: Any) -> HTMLResponse:
    """A refused action: the step again with a toast and the field errors, status 422, input kept."""
    problems: dict[str, str] = {}
    if isinstance(error, OnboardingError):
        problems = error.problems
        title, text = "Rejected", error.message
        if error.code is OnboardingErrorCode.NOT_OFFERED:
            return _answer(ctx, None, status=HTTPStatus.UNPROCESSABLE_ENTITY, notice=Notice("error", title, text))
    elif isinstance(error, PermissionDeniedError):
        title, text = "Not authorized", "You are not authorized to run the setup."
    else:
        title, text = "Rejected", error_text(error) if isinstance(error, AuthError) else str(error)
    progress = _progress_or_none(ctx, service)
    extra.setdefault("errors", problems)
    if progress is None:
        extra.setdefault("reason", "unavailable")
    return _answer(ctx, progress, status=HTTPStatus.UNPROCESSABLE_ENTITY, notice=Notice("error", title, text), **extra)


def _act(ctx: Ctx, work: Callable[[OnboardingService], Progress], *, resume: bool = True, **kept: Any) -> HTMLResponse:
    service = _service(ctx)
    if service is None:
        return _answer(ctx, None, status=HTTPStatus.UNPROCESSABLE_ENTITY, reason="unavailable")
    try:
        if resume:
            service.start(ctx.principal)  # resumes the own session; a POST after a lost session starts at step one
        progress = work(service)
    except (OnboardingError, AuthError, PermissionDeniedError) as error:
        return _refused(ctx, service, error, **kept)
    return _answer(ctx, progress)


def _entry(ctx: Ctx) -> dict[str, Any]:
    """The setup page context: offer and permission rules exist once."""
    service = _service(ctx)
    extra: dict[str, Any] = {"page_styles": _PAGE_STYLES, "page_scripts": _PAGE_SCRIPTS}
    progress: Progress | None = None
    if service is None or not service.offer().offered:
        extra["reason"] = "unavailable"
    else:
        try:
            progress = service.start(ctx.principal)
        except OnboardingError as error:
            extra["reason"] = "busy" if error.code is OnboardingErrorCode.SESSION_ACTIVE else "unavailable"
        except PermissionDeniedError:
            extra["reason"] = "forbidden"
    return _context(ctx, progress, **extra)


@router.get("/setup")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Setup", active="setup", **_entry(ctx))


@router.get("/setup/step")
def step(ctx: Ctx) -> HTMLResponse:
    return _act(ctx, lambda service: _current(ctx, service))


@router.post("/setup/identity")
def identity(ctx: Ctx, values: FormValues) -> HTMLResponse:
    kept = {
        "values": {
            "hostname": first(values, "hostname"),
            "mail_domain": first(values, "mail_domain"),
            "postmaster_address": first(values, "postmaster_address"),
        }
    }

    def work(service: OnboardingService) -> Progress:
        data = IdentityInput(
            hostname=kept["values"]["hostname"],
            mail_domain=kept["values"]["mail_domain"],
            postmaster_address=kept["values"]["postmaster_address"],
            postmaster_password=raw_value(values, "postmaster_password"),
        )
        return service.submit_identity(ctx.principal, data)

    return _act(ctx, work, **kept)


@router.post("/setup/tls")
def tls(ctx: Ctx, values: FormValues) -> HTMLResponse:
    mode = first(values, "mode")
    kept = {"values": {"mode": mode}}

    def work(service: OnboardingService) -> Progress:
        try:
            data = TlsInput(
                mode=TlsMode(mode),
                certificate_pem=raw_value(values, "certificate_pem"),
                private_key_pem=raw_value(values, "private_key_pem"),
            )
        except (ValueError, ValidationError) as error:
            problems = {"mode": "choose one of the TLS modes"}
            raise OnboardingError(OnboardingErrorCode.INVALID_INPUT, "the input is invalid", problems) from error
        return service.submit_tls(ctx.principal, data)

    return _act(ctx, work, **kept)


@router.post("/setup/profile")
def profile(ctx: Ctx) -> HTMLResponse:
    return _act(ctx, lambda service: service.submit_profile(ctx.principal))


@router.post("/setup/recovery/export", response_model=None)
def export_recovery(ctx: Ctx) -> Response:
    service = _service(ctx)
    if service is None:
        return _answer(ctx, None, status=HTTPStatus.UNPROCESSABLE_ENTITY, reason="unavailable")
    try:
        package = service.export_recovery(ctx.principal)
    except (OnboardingError, AuthError, PermissionDeniedError) as error:
        return _refused(ctx, service, error)
    return Response(
        package.content,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{package.filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/setup/recovery/confirm")
def confirm_recovery(ctx: Ctx) -> HTMLResponse:
    return _act(ctx, lambda service: service.confirm_recovery(ctx.principal))


def _problem_payload(cause: str, value: str, correction: str) -> dict[str, str]:
    return {"cause": cause, "value": value, "correction": correction}


def _progress_payload(progress: ActivationProgress) -> dict[str, Any]:
    """The activation progress the page reloads on a hint: one contract, never a second verification."""
    failing = progress.error
    problem = None if failing is None else failing.problem
    return {
        "version": progress.version,
        "phase": progress.phase.value,
        "timed_out": progress.timed_out,
        "finished": progress.finished,
        "retryable": progress.retryable,
        "login_needed": progress.login_needed,
        "message": progress.message,
        "window_remaining_seconds": progress.window_remaining_seconds,
        "items": [
            {"name": item.name.value, "label": item.label, "state": item.state.value, "detail": item.detail}
            for item in progress.items
        ],
        "error": None
        if failing is None or problem is None
        else {
            "item": failing.name.value,
            "label": failing.label,
            "cause": problem.cause,
            "value": problem.value,
            "correction": problem.correction,
            "retry_sensible": failing.state is ItemState.FAILED,
        },
        "technical": None if problem is None or not problem.technical else {"lines": list(problem.technical)},
        "mail_server": progress.mail_server.value,
        "mail_server_running": progress.mail_server_running,
        "production_ready": progress.production_ready,
        "production_blockers": list(progress.production_blockers),
        "advisories": list(progress.advisories),
        "not_measured": list(progress.not_measured),
        "checks": [
            {"name": check.name.value, "result": check.result.value, "detail": check.detail}
            for check in progress.checks
        ],
    }


def _json_error(error: Exception) -> JSONResponse:
    """A refused activation request as JSON with cause, affected value and correction."""
    status = HTTPStatus.UNPROCESSABLE_ENTITY
    if isinstance(error, ActivationError):
        problem = _problem_payload(error.cause, error.value, error.correction)
    elif isinstance(error, OnboardingError):
        problem = _problem_payload(
            error.message, ", ".join(error.problems) or "setup input", "Correct the named fields in the wizard."
        )
    elif isinstance(error, PermissionDeniedError):
        status = HTTPStatus.FORBIDDEN
        problem = _problem_payload(
            "Your account may not run the setup", "permissions", "Log in as an administrator and try again."
        )
    else:
        problem = _problem_payload(
            error_text(error) if isinstance(error, AuthError) else str(error), "login", "Log in again."
        )
    return JSONResponse({"error": problem}, status_code=status, headers={"Cache-Control": "no-store"})


def _progress_answer(ctx: Ctx, work: Callable[[ActivationService], ActivationProgress]) -> JSONResponse:
    service = ctx.services.activation
    if service is None:
        problem = _problem_payload(
            "Automatic activation is not configured",
            "DMS_MANAGER_DMS_MANAGED_DIR",
            "Check that the manager container mounts the managed directory, then restart it.",
        )
        return JSONResponse({"error": problem}, status_code=HTTPStatus.UNPROCESSABLE_ENTITY)
    try:
        progress = work(service)
    except (ActivationError, OnboardingError, AuthError, PermissionDeniedError) as error:
        return _json_error(error)
    return JSONResponse(_progress_payload(progress), headers={"Cache-Control": "no-store"})


def _version(ctx: Ctx) -> str | None:
    """The visible progress version for a session that may follow it; None when it cannot be read."""
    service = ctx.services.activation
    if service is None or not service.may_follow(ctx.principal.actor):
        return None
    try:
        return service.progress(ctx.principal).version
    except ActivationError, PermissionDeniedError:
        return None


def _hint_if_changed(ctx: Ctx, before: str | None) -> None:
    """Tell the other tabs only when the action changed what the administrator sees; the hint carries no data."""
    after = _version(ctx)
    if after is not None and after != before:
        ctx.services.notifications.emit(ACTIVATION_EVENT)


@router.post("/setup/activate")
def activate(ctx: Ctx) -> JSONResponse:
    """The summary's primary action: confirm, write the start files and report the first progress."""
    before = _version(ctx)
    answer = _progress_answer(ctx, lambda service: service.activate(ctx.principal))
    if answer.status_code < HTTPStatus.BAD_REQUEST:
        _hint_if_changed(ctx, before)
    return answer


@router.get("/setup/activation/progress")
def activation_progress(ctx: Ctx) -> JSONResponse:
    return _progress_answer(ctx, lambda service: service.progress(ctx.principal))


@router.post("/setup/activation/retry")
def activation_retry(ctx: Ctx) -> JSONResponse:
    before = _version(ctx)
    answer = _progress_answer(ctx, lambda service: service.retry(ctx.principal))
    if answer.status_code < HTTPStatus.BAD_REQUEST:
        _hint_if_changed(ctx, before)
    return answer


@router.post("/setup/activation/postmaster-login")
def postmaster_login(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """A fresh login check with the postmaster password typed again; the password goes nowhere else."""
    service = ctx.services.activation
    if service is None:
        return _answer(ctx, None, status=HTTPStatus.UNPROCESSABLE_ENTITY, reason="unavailable")
    before = _version(ctx)
    try:
        outcome = service.check_postmaster_login(ctx.principal, raw_value(values, "postmaster_password"))
    except (ActivationError, OnboardingError, AuthError, PermissionDeniedError) as error:
        return _refused(ctx, _service(ctx), error)
    notice = _LOGIN_NOTICES[outcome]
    progress = _progress_or_none(ctx, _service(ctx))
    _hint_if_changed(ctx, before)
    return _answer(ctx, progress, status=notice.status, notice=notice)


@router.post("/setup/cancel")
def cancel(ctx: Ctx) -> HTMLResponse:
    def work(service: OnboardingService) -> Progress:
        service.cancel(ctx.principal)
        return service.start(ctx.principal)

    return _act(ctx, work)


@router.post("/setup/take-over")
def take_over(ctx: Ctx) -> HTMLResponse:
    return _act(
        ctx,
        lambda service: service.take_over(ctx.principal),
        resume=False,
        reason="busy",
    )
