#!/usr/bin/env python3
#
# app/web/views/changes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Configuration Review, Apply Status and Configuration Drift (Requirement 49, 42 to 44).
Every action calls the Service_Layer function the Management_API calls. The confirmation of an Apply is
part of the answer that shows the complete plan and of no other answer (Requirement 49.7).
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from app.api.events import LiveEvent
from app.apply.model import (
    CODE_NOT_INITIALIZED,
    CODE_NOT_TRANSLATABLE,
    ApplyConfirmation,
    ApplyError,
    ReviewPackage,
)
from app.provisioning.inputs import directories
from app.services.drift import TRIGGER_VIEW, DriftError
from app.services.provisioning_status import provisioning_status
from app.services.staging import STATUS_AWAITING_EXTERNAL, ChangeSetView
from app.settings.registry import KEY_DOMAIN_EXISTS, KEY_MAILBOX_EXISTS, KEY_MAILBOX_QUOTA, template_value
from app.web.change_text import describe_change, format_quota
from app.web.forms import confirmation as confirmed_flag
from app.web.support import (
    CHANGES_URL,
    OPEN_STATUSES,
    PENDING_TRIGGER,
    TEMPLATES,
    Ctx,
    FormValues,
    Notice,
    attempt,
    first,
    fragment,
    page,
)
from app.web.text import display_text, error_text

router = APIRouter()
LOGGER = logging.getLogger(__name__)
SLOW_PREPARE_SECONDS = 10.0
# Browser limit: above the summed adapter read timeouts of one prepare (10+30+30+3*15 s, contract.py).
PREPARE_TIMEOUT_MS = 120_000


def _show(value: Any) -> str:
    """A value as text; a missing value is Unknown and never shown as empty or zero."""
    if value is None:
        return "Unknown"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(_show(item) for item in value) or "(empty)"
    return str(display_text(value))


TEMPLATES.env.filters["show"] = _show
EFFECTS = {
    "runtime_change": "Runtime change; no restart",
    "service_reload": "Service reload",
    "container_recreate": "Recreate the DMS container",
    "operational_action": "Operational_Action",
    "unsupported": "Not supported",
}
MAILDATA_NOTE = (
    "The delete-mailbox contract removes the account entry only. Whether DMS deletes or retains its mail data "
    "has not been verified."
)
LEARNING_NOTE = "Training any mailbox affects the shared global learning database."
LEARNING_KEY = "spam.learning.auto.enabled"
LIST_BODY = "web/changes_body.html"
REVIEW_BODY = "web/review_body.html"
APPLY_BODY = "web/apply_body.html"
DRIFT_BODY = "web/drift_body.html"


def _publish(ctx: Ctx, *types: str) -> None:
    """Tell open browsers to reload what changed; the stream carries hints only."""
    bus = getattr(ctx.request.app.state, "event_bus", None)
    if bus is not None:
        for kind in types:
            bus.publish(LiveEvent(kind))


def _run(action: Callable[[], str], title: str) -> Notice:
    """Run an action; a refusal of the Apply_Engine, the preflight or the drift service becomes a notice."""
    try:
        return attempt(action, title)
    except (ApplyError, DriftError) as error:
        return Notice("error", "Not run", error_text(error))


def _notes(change_set: ChangeSetView) -> dict[str, str]:
    notes: dict[str, str] = {}
    for item in change_set.items:
        if template_value(KEY_MAILBOX_EXISTS, item.logical_key) is not None and item.new_value is False:
            notes[item.logical_key] = MAILDATA_NOTE
        if item.logical_key == LEARNING_KEY and item.new_value is True:
            notes[item.logical_key] = LEARNING_NOTE
    return notes


def _components(package: ReviewPackage | None) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    if package is not None and package.plan is not None:
        for step in package.plan.steps:
            for key in step.logical_keys:
                mapping[key] = step.components
    return mapping


def _next_steps(package: ReviewPackage | None) -> dict[str, Any]:
    findings = package.preflight.findings if package is not None and package.preflight is not None else []
    domains = [
        template_value(KEY_DOMAIN_EXISTS, key)
        for finding in findings
        if finding.code == CODE_NOT_TRANSLATABLE
        for key in finding.keys
    ]
    return {
        "adopt": any(finding.code == CODE_NOT_INITIALIZED for finding in findings),
        "domains": [domain for domain in domains if domain is not None],
    }


@contextmanager
def _warn_if_slow(change_set_id: int) -> Iterator[None]:
    # A timer rather than a duration check, so a prepare that never returns is logged too.
    timer = threading.Timer(
        SLOW_PREPARE_SECONDS,
        LOGGER.warning,
        ("Preparing change set %s takes longer than %g s", change_set_id, SLOW_PREPARE_SECONDS),
    )
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def _prepare_package(ctx: Ctx, change_set_id: int) -> ReviewPackage:
    with _warn_if_slow(change_set_id):
        return ctx.services.engine.prepare(ctx.actor, change_set_id)


def _review_value(key: str, value: Any) -> Any:
    if template_value(KEY_MAILBOX_QUOTA, key) is not None and isinstance(value, int) and not isinstance(value, bool):
        return format_quota(value)
    return value


@router.get("/changes")
def index(ctx: Ctx) -> HTMLResponse:
    sets = sorted(ctx.services.staging.list_change_sets(ctx.actor), key=lambda item: item.id, reverse=True)
    return page(ctx, LIST_BODY, title="Configuration Review", active="changes", change_sets=sets, notice=None)


@router.get("/apply-status")
def apply_status_index(ctx: Ctx) -> HTMLResponse:
    """Every Change_Set that is applied or waits for the external apply, newest first."""
    sets = ctx.services.staging.list_change_sets(ctx.actor)
    sets = sorted((item for item in sets if item.status not in OPEN_STATUSES), key=lambda item: item.id, reverse=True)
    return page(
        ctx,
        LIST_BODY,
        title="Apply Status",
        active="apply",
        change_sets=sets,
        notice=None,
        heading="Apply Status",
        intro="Applied, discarded and externally pending change sets.",
        empty="No change set has been applied yet.",
    )


def _review_context(ctx: Ctx, change_set_id: int, package: ReviewPackage | None = None) -> dict[str, Any]:
    staging = ctx.services.staging
    change_set = staging.get_change_set(ctx.actor, change_set_id)
    diff = staging.diff(ctx.actor, change_set_id)
    items = {item.logical_key: item for item in change_set.items}
    rows = []
    for entry in diff:
        item = items.get(entry.logical_key)
        rows.append(
            {
                "key": entry.logical_key,
                "title": describe_change(entry.logical_key, entry.old_value, entry.new_value),
                "id": None if item is None else item.id,
                "change": entry.change,
                "old": _review_value(entry.logical_key, entry.old_value),
                "new": _review_value(entry.logical_key, entry.new_value),
                "sensitive": entry.sensitive,
                "apply_class": "" if item is None else item.apply_class,
                "effect": "" if item is None else EFFECTS.get(item.apply_class, ""),
            }
        )
    return {
        "change_set": change_set,
        "rows": rows,
        "diff": diff,
        "dependencies": staging.dependencies(ctx.actor, change_set_id),
        "conflicts": staging.conflicts(ctx.actor, change_set_id),
        "package": package,
        "next_steps": _next_steps(package),
        "prepare_timeout_ms": PREPARE_TIMEOUT_MS,
        "components": _components(package),
        "notes": _notes(change_set),
        "editable": change_set.status in OPEN_STATUSES,
        "can_discard": ctx.access.apply
        if change_set.status == STATUS_AWAITING_EXTERNAL
        else change_set.status in OPEN_STATUSES and ctx.access.stage and change_set.creator == ctx.actor.name,
    }


def _review(
    ctx: Ctx, change_set_id: int, notice: Notice | None = None, package: ReviewPackage | None = None
) -> HTMLResponse:
    context = _review_context(ctx, change_set_id, package)
    title = f"Changes {change_set_id}"
    if ctx.request.headers.get("HX-Request"):
        return fragment(ctx, REVIEW_BODY, notice, stage_changed=True, **context)
    return page(ctx, REVIEW_BODY, title=title, active="changes", notice=notice, **context)


@router.get("/changes/{change_set_id}")
def review(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    return _review(ctx, change_set_id)


@router.get("/changes/{change_set_id}/diff")
def diff(change_set_id: int) -> RedirectResponse:
    """The review page already shows the diff; the old address stays valid."""
    return RedirectResponse(f"/ui/changes/{change_set_id}#diff", status_code=HTTPStatus.SEE_OTHER)


@router.post("/changes/{change_set_id}/prepare")
def prepare(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    result: dict[str, ReviewPackage] = {}

    def work() -> str:
        result["package"] = _prepare_package(ctx, change_set_id)
        if result["package"].ready:
            return "Changes checked. Confirm to apply them."
        return "These changes cannot be applied yet."

    notice = _run(work, "Changes")
    package = result.get("package")
    if package is not None and not package.ready:
        notice = Notice("error", "Changes", notice.text)
    _publish(ctx, "changes.pending")
    if package is not None and package.ready:
        response = _apply(ctx, change_set_id, notice, package)
        response.headers["HX-Push-Url"] = f"/ui/changes/{change_set_id}/apply"
        return response
    return _review(ctx, change_set_id, notice, package)


@router.post("/changes/{change_set_id}/discard")
def discard(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Discard a whole staged Change_Set from its review page; DMS stays unchanged."""

    def work() -> str:
        ctx.services.staging.discard_change_set(ctx.actor, change_set_id)
        return "The staged change set was discarded."

    notice = _run(work, "Discarded")
    if notice.kind == "error":
        return _review(ctx, change_set_id, notice)
    _publish(ctx, "changes.pending")
    return HTMLResponse("", headers={"HX-Redirect": CHANGES_URL})


@router.post("/changes/{change_set_id}/discard-item")
def discard_item(change_set_id: int, ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        item_id = int(first(values, "item_id"))
        ctx.services.staging.discard_change(ctx.actor, change_set_id, item_id)
        return "The change was removed from the change set; DMS remains unchanged."

    notice = _run(work, "Discarded")
    _publish(ctx, "changes.pending")
    return _review(ctx, change_set_id, notice)


@router.post("/changes/{change_set_id}/rebase")
def rebase(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    def work() -> str:
        ctx.services.staging.rebase_change_set(ctx.actor, change_set_id)
        return "The change set now uses the latest revision."

    notice = _run(work, "Updated")
    _publish(ctx, "changes.pending")
    return _review(ctx, change_set_id, notice)


@router.post("/changes/{change_set_id}/split")
def split(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Move the Container_Recreate changes into a Change_Set of their own (Requirement 49.9)."""

    def work() -> str:
        staging, actor = ctx.services.staging, ctx.actor
        with staging.atomic_changes():
            change_set = staging.get_change_set(actor, change_set_id)
            moved = [item for item in change_set.items if item.apply_class == "container_recreate"]
            if not moved or len(moved) == len(change_set.items):
                message = "This change set contains only one apply class; there is nothing to split."
                raise ValueError(message)
            if any(item.sensitive for item in moved):
                message = "Secret values cannot be moved. Remove them first."
                raise ValueError(message)
            new_id = staging.create_change_set(actor).id
            for item in moved:
                staging.stage_change(actor, new_id, item.logical_key, item.new_value)
            for item in moved:
                staging.discard_change(actor, change_set_id, item.id)
        return f"The container recreation changes are now in change set {new_id}."

    notice = _run(work, "Split")
    _publish(ctx, "changes.pending")
    return _review(ctx, change_set_id, notice)


def _apply(
    ctx: Ctx,
    change_set_id: int,
    notice: Notice | None = None,
    package: ReviewPackage | None = None,
    outcome: Any = None,
) -> HTMLResponse:
    engine = ctx.services.engine
    history = engine.history_of(ctx.actor, change_set_id)
    external = history.status == STATUS_AWAITING_EXTERNAL and ctx.access.apply
    context = {
        "history": history,
        "change_set_id": change_set_id,
        "package": package,
        "outcome": outcome,
        "awaiting": engine.awaiting_view(change_set_id) if external else None,
        "export": engine.export_of(change_set_id) if external else None,
        "environment": engine.environment_status(change_set_id) if external else [],
    }
    if ctx.request.headers.get("HX-Request"):
        return fragment(ctx, APPLY_BODY, notice, stage_changed=True, **context)
    title = f"Apply Status: Change_Set {change_set_id}"
    return page(ctx, APPLY_BODY, title=title, active="changes", notice=notice, **context)


@router.get("/changes/{change_set_id}/apply")
def apply_status(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    return _apply(ctx, change_set_id)


@router.get("/changes/{change_set_id}/progress")
def apply_progress(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    return fragment(
        ctx,
        "web/apply-progress.html",
        change_set_id=change_set_id,
        history=ctx.services.engine.history_of(ctx.actor, change_set_id),
        outcome=None,
    )


@router.post("/changes/{change_set_id}/plan")
def plan(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Load the plan the confirmation refers to; the confirmation form is part of this answer only."""
    result: dict[str, ReviewPackage] = {}

    def work() -> str:
        result["package"] = _prepare_package(ctx, change_set_id)
        return "The complete execution plan is loaded."

    notice = _run(work, "Plan")
    _publish(ctx, "changes.pending")
    return _apply(ctx, change_set_id, notice, result.get("package"))


@router.post("/changes/{change_set_id}/confirm")
def confirm(change_set_id: int, ctx: Ctx, values: FormValues) -> HTMLResponse:
    result: dict[str, Any] = {}

    def work() -> str:
        if not confirmed_flag(values, "plan_read"):
            message = "Confirm that you have read the complete execution plan first."
            raise ValueError(message)
        base = first(values, "base_revision")
        confirmation = ApplyConfirmation(
            content_digest=first(values, "content_digest"),
            base_revision=None if base in {"", "none"} else int(base),
            plan_id=first(values, "plan_id"),
            risk_acknowledged=confirmed_flag(values, "risk_acknowledged"),
        )
        result["outcome"] = ctx.services.engine.apply(ctx.actor, change_set_id, confirmation)
        return f"Apply finished with status {display_text(result['outcome'].status)}."

    notice = _run(work, "Apply")
    outcome = result.get("outcome")
    if outcome is not None and outcome.status != "succeeded" and notice.kind == "success":
        notice = Notice("info", "Apply", notice.text)
    _publish(ctx, "changes.pending", "apply.progress", "drift.changed", "dashboard.changed")
    return _apply(ctx, change_set_id, notice, outcome=outcome)


@router.post("/changes/{change_set_id}/verify-external")
def verify_external(change_set_id: int, ctx: Ctx, values: FormValues) -> HTMLResponse:
    result: dict[str, Any] = {}

    def work() -> str:
        result["outcome"] = ctx.services.engine.verify_external_apply(
            change_set_id, actor=ctx.actor, reported_applied=confirmed_flag(values, "reported_applied")
        )
        return f"Status: {display_text(result['outcome'].status)}"

    notice = _run(work, "Verification")
    if notice.kind == "success":
        notice = Notice("info", "Verification", notice.text)
    _publish(ctx, "changes.pending", "apply.progress", "drift.changed")
    return _apply(ctx, change_set_id, notice, outcome=result.get("outcome"))


@router.post("/changes/{change_set_id}/reverify")
def reverify(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    def work() -> str:
        report = ctx.services.engine.reverify(ctx.actor, change_set_id)
        return "All steps are verified." if report.all_verified else "At least one step has not been verified."

    return _apply(ctx, change_set_id, _run(work, "Verification"))


def _drift_context(ctx: Ctx, *, refresh: bool = False) -> dict[str, Any]:
    drift = ctx.services.drift
    report = drift.check(TRIGGER_VIEW) if refresh else None
    state = drift.state_view(ctx.actor, cached=True)
    return {
        "state": state,
        "provisioning": provisioning_status(
            directories(os.environ)[0],
            initialized=state.initialized,
            dms_reachable=state.actual.complete and not state.actual.simulated,
        ),
        "report": report or drift.latest_report(ctx.actor),
        "baseline": drift.preview_baseline(ctx.actor, cached=True) if ctx.access.decide else None,
    }


def _drift(ctx: Ctx, notice: Notice | None = None, *, refresh: bool = False) -> HTMLResponse:
    context = _drift_context(ctx, refresh=refresh)
    if ctx.request.headers.get("HX-Request"):
        return fragment(ctx, DRIFT_BODY, notice, **context)
    return page(ctx, DRIFT_BODY, title="Configuration Drift", active="drift", notice=notice, **context)


@router.get("/drift")
def drift_view(ctx: Ctx) -> HTMLResponse:
    return _drift(ctx)


@router.post("/drift/initialize")
def drift_initialize(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        result = ctx.services.drift.confirm_initialization(ctx.actor, first(values, "digest"))
        return f"The actual state is recorded as revision {result.revision} ({result.origin}). DMS was not changed."

    notice = _run(work, "Adopted")
    _publish(ctx, "drift.changed", "dashboard.changed")
    return _drift(ctx, notice, refresh=True)


@router.post("/drift/adopt")
def drift_adopt(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        result = ctx.services.drift.adopt_actual_state(ctx.actor, first(values, "digest"))
        return f"The actual state is now revision {result.revision}. DMS was not changed."

    notice = _run(work, "Adopted")
    _publish(ctx, "drift.changed", "dashboard.changed")
    return _drift(ctx, notice, refresh=True)


@router.post("/drift/keep")
def drift_keep(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        key, reason = first(values, "key"), first(values, "reason")
        if not key or not reason:
            message = "A key and a reason are required."
            raise ValueError(message)
        ctx.services.drift.keep_drift(ctx.actor, key, reason)
        return f"Drift for {key} is retained with the supplied reason."

    notice = _run(work, "Acknowledged")
    _publish(ctx, "drift.changed")
    return _drift(ctx, notice, refresh=True)


@router.post("/drift/restore")
def drift_restore(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        keys = first(values, "keys").split() or None
        result = ctx.services.drift.restore_desired_state(ctx.actor, keys)
        return (
            f"Change set {result.change_set_id} with {len(result.staged)} restoration changes is staged. "
            "It requires review and apply."
        )

    notice = _run(work, "Staged")
    _publish(ctx, "changes.pending", "drift.changed")
    response = _drift(ctx, notice, refresh=True)
    response.headers["HX-Trigger"] = PENDING_TRIGGER
    return response


@router.get("/apply", include_in_schema=False)
def apply_entry() -> RedirectResponse:
    return RedirectResponse(CHANGES_URL, status_code=HTTPStatus.SEE_OTHER)
