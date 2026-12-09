#!/usr/bin/env python3
#
# app/web/views/changes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Changes view: the administrator's cart, review and apply in one place, and the deviations of the mail server
(Requirements 42 to 44, 49). Every action calls the Service_Layer function the Management_API calls. The confirmation
of an Apply is part of the answer that shows the plan and of no other answer (Requirement 49.7); a plain plan is applied
by the click that prepares it (Requirement 49.12).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.apply.deployment_export import DeploymentExportError
from app.apply.model import ApplyConfirmation, ApplyError, ApplyOutcome, ExecutionPlan, Finding, ReviewPackage
from app.middleware.route_limit import RATE_LIMIT_HEAVY, rate_limit
from app.services.drift import TRIGGER_VIEW, DriftError, DriftItem
from app.services.onboarding_activation import ActivationError
from app.services.ports import PermissionDeniedError
from app.services.staging import (
    CONFLICT_DEPENDENCY,
    CONFLICT_OVERLAP,
    CONFLICT_STALE,
    STATUS_APPLYING,
    STATUS_AWAITING_EXTERNAL,
    STATUS_CONFLICTED,
    STATUS_FAILED,
    STATUS_PARTIAL,
    STATUS_SUCCEEDED,
    ChangeItemKind,
    ChangeSetView,
    ConflictView,
)
from app.settings.registry import KEY_DOMAIN_EXISTS, KEY_MAILBOX_EXISTS, UnknownSettingError, template_value
from app.web.change_results import (
    FINISHED_STATUSES,
    FINISHED_WINDOW,
    HistoryRow,
    compact_history,
    describe_run,
    is_verified_success,
    shown_results,
)
from app.web.change_text import Operation, edit_url, format_value, group_changes, subject_title
from app.web.forms import confirmation as confirmed_flag
from app.web.support import (
    CHANGES_URL,
    OPEN_STATUSES,
    TEMPLATES,
    Ctx,
    FormValues,
    Notice,
    as_toast,
    attempt,
    draft,
    first,
    fragment,
    page,
    render,
)
from app.web.text import ERROR_TEXT, display_text, error_text

router = APIRouter()
LOGGER = logging.getLogger(__name__)
SLOW_PREPARE_SECONDS = 10.0
# Operations whose apply deletes nothing and needs no restart; any other operation keeps the explicit confirmation.
DIRECT_APPLY_OPERATIONS = frozenset({"create-mailbox", "set-alias", "set-mailbox-password", "set-quota-target"})
BODY = "web/changes_body.html"
CART = "web/changes_cart.html"
DEVIATIONS = "web/changes_deviations.html"
REVIEW = "web/changes_review.html"
RESULTS = "web/changes_results.html"


def _show(value: Any) -> str:
    """A value as text; a missing value is Unknown and never shown as empty or zero."""
    if value is None:
        return "Unknown"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(_show(item) for item in value) or "(empty)"
    return str(display_text(value))


def _finding_text(finding: Finding) -> str:
    return ERROR_TEXT.get(finding.code) or finding.message


TEMPLATES.env.filters["show"] = _show
TEMPLATES.env.filters["subject_title"] = subject_title
TEMPLATES.env.filters["finding_text"] = _finding_text

MAILDATA_NOTE = (
    "The delete-mailbox contract removes the account entry only. Whether DMS deletes or retains its mail data "
    "has not been verified."
)
LEARNING_NOTE = "Training any mailbox affects the shared global learning database."
LEARNING_KEY = "spam.learning.auto.enabled"
RECREATE_ELSEWHERE = "The DMS container has to be recreated outside DMS Manager."
RECREATE_NOTE = (
    "The DMS container has to be recreated, which DMS Manager cannot do itself. "
    "The change takes effect only after you recreate it."
)
START_RECREATE_NOTE = (
    "A start setting is saved when this is applied, but the mail server uses it only after you recreate its "
    "container. A restart is not enough."
)
CLASS_HINTS = {
    "service_reload": (
        "pending",
        "Reload",
        "A service is reloaded when this is applied; connections may drop briefly.",
    ),
    "mail_server_recreate": ("pending", "Recreate", START_RECREATE_NOTE),
    "container_recreate": ("pending", "Restart", RECREATE_NOTE),
    "unsupported": ("unsupported", None, "The current adapter cannot apply this change."),
}
STARTING_POINT_REASONS = {
    "foreign_configuration": "The mail server already holds mailboxes or aliases that the setup did not create.",
    "volume_changed": "Managed files on the mail server volume were changed outside DMS Manager.",
    "apply_running": "Another apply was running when the setup finished.",
    "actual_incomplete": "Part of the mail server state could not be read when the setup finished.",
    "volume_unreadable": "The managed files on the mail server volume could not be read.",
    "permission_denied": "The setup was not allowed to save the starting point.",
}
STARTING_POINT_DEFAULT = "No starting point has been saved for this mail server yet."
SUMMARY_LIMIT = 200


@dataclass(frozen=True)
class Hint:
    """One note on a change; the label names the kind, so colour is never the only cue."""

    status: str
    label: str | None
    text: str

    @property
    def tone(self) -> str:
        return {"info": "info", "failed": "danger"}.get(self.status, "warning")


def _run(action: Callable[[], str], title: str) -> Notice:
    """Run an action; a refusal of the Apply_Engine, the preflight or the drift service becomes a notice."""
    try:
        return attempt(action, title)
    except (ApplyError, DriftError) as error:
        return Notice("error", "Not run", error_text(error))


# The cart


def _descriptions(ctx: Ctx, sets: list[ChangeSetView]) -> dict[str, str]:
    described: dict[str, str] = {}
    for change_set in sets:
        for item in change_set.items:
            try:
                described[item.logical_key] = ctx.services.staging.registry.lookup(item.logical_key)[0].description
            except UnknownSettingError:
                continue
    return described


CONFLICT_KIND_LABEL = {
    CONFLICT_OVERLAP: "Overlapping change",
    CONFLICT_DEPENDENCY: "Shared dependency",
    CONFLICT_STALE: "Outdated revision",
}
CONFLICT_BLOCKS = "This change cannot be applied until the conflict is resolved."
CONFLICT_RESOLUTION = "Edit or remove the conflicting change, or wait until the other change set is completed."
STALE_TEXT = "The saved configuration changed after you staged these changes. Update them before applying."


def _conflict_text(conflict: ConflictView) -> str:
    """The conflict in words: the other change set, the setting and how to resolve it; never a setting value."""
    if conflict.other_change_set_id is None or conflict.key is None:
        return STALE_TEXT
    other = f"Change Set #{conflict.other_change_set_id}"
    if conflict.other_creator:
        other += f", also staged by {conflict.other_creator}"
    if conflict.kind == CONFLICT_OVERLAP:
        what = f"Both change sets modify the same setting. {CONFLICT_BLOCKS} {CONFLICT_RESOLUTION}"
        return f"{other}. Setting: {subject_title(conflict.key)}. {what}"
    related = subject_title(conflict.related_key) if conflict.related_key else "another setting"
    what = f"It depends on {related}, which the other change set changes. {CONFLICT_BLOCKS} {CONFLICT_RESOLUTION}"
    return f"{other}. Setting: {subject_title(conflict.key)}. {what}"


def _hints(operation: Operation, keyed: dict[str, list[Hint]]) -> list[Hint]:
    classes: list[str] = []
    hints: list[Hint] = []
    for item in operation.items:
        if item.apply_class in CLASS_HINTS and item.apply_class not in classes:
            classes.append(item.apply_class)
        if template_value(KEY_MAILBOX_EXISTS, item.logical_key) is not None and item.new_value is False:
            hints.append(Hint("info", "Note", MAILDATA_NOTE))
        if item.logical_key == LEARNING_KEY and item.new_value is True:
            hints.append(Hint("info", "Note", LEARNING_NOTE))
        hints += keyed.get(item.logical_key, [])
    return [Hint(*CLASS_HINTS[name]) for name in classes] + hints


def _cart_block(ctx: Ctx, change_set: ChangeSetView, descriptions: dict[str, str]) -> dict[str, Any]:
    staging = ctx.services.staging
    conflicts = staging.conflicts(ctx.actor, change_set.id)
    keyed: dict[str, list[Hint]] = {}
    for conflict in conflicts:
        if conflict.key:
            label = CONFLICT_KIND_LABEL.get(conflict.kind, "Conflict")
            keyed.setdefault(conflict.key, []).append(Hint("failed", label, _conflict_text(conflict)))
    for dependency in staging.dependencies(ctx.actor, change_set.id):
        if not dependency.satisfied:
            keyed.setdefault(dependency.key, []).append(Hint("failed", "Dependency", dependency.reason))
    rows = [
        {"operation": operation, "hints": _hints(operation, keyed), "edit_url": edit_url(operation)}
        for operation in group_changes(change_set.items, descriptions)
    ]
    own = change_set.creator == ctx.actor.name
    return {
        "change_set": change_set,
        "own": own,
        "rows": rows,
        "conflicts": [_conflict_text(item) for item in conflicts if not item.key],
        "blocked": bool(conflicts),
        "stale": any(item.kind == CONFLICT_STALE for item in conflicts),
        "can_edit": own and ctx.access.stage and change_set.status in OPEN_STATUSES,
        "can_review": ctx.access.apply,
    }


def _starting_point(ctx: Ctx) -> dict[str, Any] | None:
    """Why changes cannot be applied yet and the one confirmed way forward; None once a starting point exists.

    The preview reads the background snapshot and the fingerprint of the managed volume files; it never asks DMS. An
    incomplete preview or a failed read shows the reason and no button.
    """
    drift = ctx.services.drift
    if drift.is_initialized():
        return None
    reason = STARTING_POINT_DEFAULT
    activation = ctx.services.activation
    if activation is not None:
        try:
            refusal = activation.starting_point_refusal(ctx.principal)
        except PermissionDeniedError, ActivationError:
            refusal = None
        reason = STARTING_POINT_REASONS.get(refusal or "", reason)
    info: dict[str, Any] = {"reason": reason, "preview": None, "problem": None, "can_save": False, "reading": False}
    if not ctx.access.decide:
        return info
    # Without a connected DMS the state is not read yet; the shared notice names why, so no read error is claimed.
    reading = not ctx.services.dms_connection().connected
    try:
        preview = drift.preview_baseline(ctx.actor, cached=True)
    except (DriftError, PermissionDeniedError) as error:
        info["reading"] = reading
        info["problem"] = None if reading else error_text(error)
        return info
    info["preview"] = {
        "digest": preview.digest,
        "settings": sorted((subject_title(key), format_value(key, value)) for key, value in preview.values.items())[
            :SUMMARY_LIMIT
        ],
        "count": len(preview.values),
        "unknown": len(preview.unknown),
        "complete": preview.complete,
    }
    info["can_save"] = preview.complete and bool(preview.values)
    if not info["can_save"]:
        info["reading"] = reading
        info["problem"] = (
            None if reading else "The mail server state could not be read completely, so it cannot be saved yet."
        )
    return info


def _cart_context(ctx: Ctx) -> dict[str, Any]:
    staging = ctx.services.staging
    connection = ctx.services.dms_connection()
    if not ctx.access.view:
        return {"blocks": [], "own_count": 0, "other_count": 0, "starting_point": None, "connection": connection}
    everything = staging.list_change_sets(ctx.actor, (*OPEN_STATUSES, STATUS_AWAITING_EXTERNAL))
    editable = sorted((c for c in everything if c.status in OPEN_STATUSES and c.items), key=lambda c: c.id)
    own = [c for c in editable if c.creator == ctx.actor.name]
    descriptions = _descriptions(ctx, editable)
    blocks = [
        _cart_block(ctx, change_set, descriptions)
        for change_set in (*own, *(c for c in editable if c.creator != ctx.actor.name))
    ]
    for index, block in enumerate(item for item in blocks if item["own"]):
        block["step"], block["steps"] = index + 1, len(own)
    return {
        "blocks": blocks,
        "own_count": sum(len(group_changes(c.items)) for c in own),
        "other_count": sum(len(group_changes(c.items)) for c in editable if c.creator != ctx.actor.name),
        "starting_point": _starting_point(ctx),
        "connection": connection,
    }


# The deviations


def _deviation_row(item: DriftItem) -> dict[str, Any]:
    return {
        "key": item.key,
        "title": subject_title(item.key),
        "desired": format_value(item.key, item.desired),
        "actual": format_value(item.key, item.actual),
        "cause": str(display_text(item.cause)) if item.cause else "Unknown",
        "known": item.known_deviation,
        "restorable": item.kind == "configuration",
    }


def _deviation_context(ctx: Ctx) -> dict[str, Any]:
    """The last drift report of this process and the digest-bound offer to adopt the mail server's values."""
    drift = ctx.services.drift
    empty: dict[str, Any] = {"deviations": None, "connection": ctx.services.dms_connection()}
    if not ctx.access.view or not drift.is_initialized():
        return empty
    report = drift.latest_report(ctx.actor)
    if report is None or not (report.has_drift or not report.complete):
        return empty
    adopt = None
    if ctx.access.decide:
        try:
            preview = drift.preview_baseline(ctx.actor, cached=True)
        except DriftError, PermissionDeniedError:
            preview = None
        if preview is not None and preview.complete:
            adopt = {"digest": preview.digest, "count": len(preview.values)}
    return {
        "connection": empty["connection"],
        "deviations": {
            "rows": [_deviation_row(item) for item in (*report.configuration_drift, *report.operational_drift)],
            "complete": report.complete,
            "unknown": len(report.unknown),
            "checked_at": report.checked_at,
            "adopt": adopt,
        },
    }


# The results: what is running, what waits for the external apply, what needs attention, the recent history


def _result_entry(ctx: Ctx, change_set: ChangeSetView) -> dict[str, Any]:
    """One change set with its journal-based outcome; the export is shown only to those who may apply."""
    engine = ctx.services.engine
    export, export_problem = None, False
    if change_set.status == STATUS_AWAITING_EXTERNAL and ctx.access.apply:
        try:
            export = engine.export_of(change_set.id)
        except DeploymentExportError:
            export_problem = True
    return {
        "run": describe_run(change_set, engine.history_of(ctx.actor, change_set.id)),
        "export": export,
        "export_problem": export_problem,
        "can_check": ctx.access.apply and change_set.status in {STATUS_PARTIAL, STATUS_FAILED},
        "can_update": ctx.access.stage
        and change_set.creator == ctx.actor.name
        and change_set.status == STATUS_CONFLICTED,
    }


def _history_with_details(ctx: Ctx, row: HistoryRow) -> HistoryRow:
    """A succeeded run carries its journal read, so its technical details open from the history row."""
    if row.change_set.status != STATUS_SUCCEEDED or not row.change_set.journal_id:
        return row
    return replace(row, history=ctx.services.engine.history_of(ctx.actor, row.change_set.id))


def _results_context(ctx: Ctx) -> dict[str, Any]:
    """Applies in progress, changes waiting for the external apply, failures that need an answer, and the history.

    Everything comes from SQLite: the change sets and the journal. A failed or partly applied set stays in front until
    a later apply succeeded, and the last apply stays until the next one; older ones move on into the history.
    """
    connection = ctx.services.dms_connection()
    if not ctx.access.view:
        return {"results": None, "connection": connection}
    staging = ctx.services.staging
    running = staging.list_change_sets(ctx.actor, (STATUS_APPLYING, STATUS_AWAITING_EXTERNAL))
    finished = staging.list_change_sets(ctx.actor, FINISHED_STATUSES, newest=FINISHED_WINDOW)
    shown = shown_results(finished)
    entries = [_result_entry(ctx, change_set) for change_set in (*running, *shown)]
    # A fully verified apply gets no result box; its details stay reachable through the recent changes row.
    entries = [entry for entry in entries if not is_verified_success(entry["run"])]
    shown = [item for item in shown if item.id in {entry["run"].change_set.id for entry in entries}]
    history = [_history_with_details(ctx, row) for row in compact_history(finished, shown)]
    return {
        "results": {"entries": entries, "history": history} if entries or history else None,
        "connection": connection,
    }


def _applied_text(ctx: Ctx, outcome: ApplyOutcome) -> str:
    """A fully verified apply says so in one short sentence; anything else points at the result below."""
    change_set = ctx.services.staging.get_change_set(ctx.actor, outcome.change_set_id)
    run = describe_run(change_set, ctx.services.engine.history_of(ctx.actor, outcome.change_set_id))
    if is_verified_success(run):
        count = len(run.operations)
        return f"{count} change{'' if count == 1 else 's'} applied and verified."
    if run.operator_steps:
        return (
            "The changes are saved, but a start setting is not effective until you recreate the mail server. See below."
        )
    return "The changes were applied. The result of each change is shown below."


def _apply_notice(ctx: Ctx, outcome: ApplyOutcome) -> Notice:
    """The one sentence after a confirmed apply; the results below carry the detail."""
    texts = {
        STATUS_SUCCEEDED: ("success", _applied_text(ctx, outcome) if outcome.status == STATUS_SUCCEEDED else ""),
        STATUS_AWAITING_EXTERNAL: (
            "warning",
            ("The changes are saved and exported, but they are not effective yet. " + RECREATE_ELSEWHERE),
        ),
        STATUS_PARTIAL: (
            "warning",
            "Some changes were applied and others were not. Nothing is repeated or undone automatically.",
        ),
        STATUS_FAILED: ("warning", "The changes could not be applied. Nothing is repeated automatically."),
        STATUS_CONFLICTED: (
            "warning",
            "The saved configuration changed after these changes were reviewed, so DMS Manager did not apply them.",
        ),
    }
    kind, text = texts.get(outcome.status, ("info", f"Apply finished with status {display_text(outcome.status)}."))
    return Notice(kind, "Apply", text)


def _external_notice(ctx: Ctx, outcome: ApplyOutcome) -> Notice:
    """The answer of the check against the export; an unfinished check names what is not effective yet."""
    if outcome.status == STATUS_SUCCEEDED:
        return Notice(
            "success", "Verification", "The running configuration matches the export. The changes are effective."
        )
    if outcome.status != STATUS_AWAITING_EXTERNAL:
        return _apply_notice(ctx, outcome)
    return Notice(
        "warning",
        "Verification",
        "The changes are not effective yet. Apply the export and recreate the mailserver using the instructions below.",
    )


def _body_checked(ctx: Ctx, notice: Notice) -> HTMLResponse:
    """The body after a decision about the deviations; the check that follows shows what the decision changed."""
    ctx.services.drift.check(TRIGGER_VIEW)
    return _body(ctx, notice)


def _body(ctx: Ctx, notice: Notice | None = None, **extra: Any) -> HTMLResponse:
    context = {**_cart_context(ctx), **_results_context(ctx), **_deviation_context(ctx), **extra}
    if ctx.request.headers.get("HX-Request"):
        return fragment(ctx, BODY, notice, stage_changed=True, toast=notice is not None and as_toast(notice), **context)
    return page(ctx, BODY, title="Changes", active="changes", notice=notice, **context)


@router.get("/changes")
def index(ctx: Ctx) -> HTMLResponse:
    return _body(ctx)


@router.get("/changes/cart")
def cart_fragment(ctx: Ctx) -> HTMLResponse:
    return render(ctx, CART, _cart_context(ctx))


@router.get("/changes/results")
def results_fragment(ctx: Ctx) -> HTMLResponse:
    return render(ctx, RESULTS, _results_context(ctx))


@router.get("/changes/deviations")
def deviations_fragment(ctx: Ctx) -> HTMLResponse:
    return render(ctx, DEVIATIONS, _deviation_context(ctx))


# Review and apply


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


def _own_open_set(ctx: Ctx, change_set_id: int, *, conflicted: bool = False) -> ChangeSetView:
    """The change set of this administrator that can still be edited; a foreign or closed set is refused.

    A conflicted set is open for exactly one thing: moving it to the latest saved configuration.
    """
    change_set = ctx.services.staging.get_change_set(ctx.actor, change_set_id)
    if change_set.creator != ctx.actor.name:
        message = "These changes were staged by another administrator. Only that administrator can change them."
        raise ValueError(message)
    if change_set.status not in OPEN_STATUSES and not (conflicted and change_set.status == STATUS_CONFLICTED):
        message = "These changes can no longer be edited."
        raise ValueError(message)
    return change_set


def _review(ctx: Ctx, change_set_id: int, notice: Notice | None, package: ReviewPackage | None) -> HTMLResponse:
    context: dict[str, Any] = {
        "package": package,
        "change_set_id": change_set_id,
        "connection": ctx.services.dms_connection(),
        "waiting": ctx.access.view and ctx.services.staging.get_change_set(ctx.actor, change_set_id).blocked,
    }
    if package is not None:
        context["operation_count"] = len(group_changes(package.change_set.items))
        findings = package.preflight.findings if package.preflight is not None else []
        context["domains"] = [
            domain
            for finding in findings
            if finding.code == "not_translatable"
            for key in finding.keys
            if (domain := template_value(KEY_DOMAIN_EXISTS, key)) is not None
        ]
    return fragment(ctx, REVIEW, notice, toast=notice is not None and as_toast(notice), **context)


def _applies_directly(plan: ExecutionPlan) -> bool:
    """True for a plan that needs no decision: nothing is deleted, restarted, backed up first or carries a risk."""
    return (
        bool(plan.steps)
        and all(step.operation in DIRECT_APPLY_OPERATIONS for step in plan.steps)
        and not plan.requires_risk_confirmation
        and not plan.interruption_expected
        and not plan.recreations
        and not plan.requires_management_backup
    )


@router.post("/changes/{change_set_id}/prepare")
def prepare(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Check the changes. A plain plan is applied in the same request, any other answer carries the one confirmation."""
    result: dict[str, Any] = {}

    def work() -> str:
        with _warn_if_slow(change_set_id):
            package = ctx.services.engine.prepare(ctx.actor, change_set_id)
        result["package"] = package
        if not package.ready or package.plan is None:
            return "These changes cannot be applied yet."
        plan = package.plan
        if not _applies_directly(plan):
            return "Changes checked. Confirm once to apply them."
        result["applying"] = True
        confirmation = ApplyConfirmation(
            content_digest=plan.content_digest, base_revision=plan.base_revision, plan_id=plan.plan_id
        )
        result["outcome"] = ctx.services.engine.apply(ctx.actor, change_set_id, confirmation)
        return ""

    notice = _run(work, "Review")
    if result.get("applying"):
        if "outcome" in result:
            notice = _apply_notice(ctx, result["outcome"])
        answer = _body(ctx, notice)
        # The click targeted the review part; an apply answers like the confirmation, with the whole body.
        answer.headers["HX-Retarget"] = "#view-body"
        answer.headers["HX-Reswap"] = "outerHTML"
        return answer
    package = result.get("package")
    if package is not None and not package.ready:
        notice = Notice("error", "Review", notice.text)
    return _review(ctx, change_set_id, notice, package)


@router.post("/changes/{change_set_id}/confirm", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def confirm(change_set_id: int, ctx: Ctx, values: FormValues) -> HTMLResponse:
    result: dict[str, Any] = {}

    def work() -> str:
        base = first(values, "base_revision")
        confirmation = ApplyConfirmation(
            content_digest=first(values, "content_digest"),
            base_revision=None if base in {"", "none"} else int(base),
            plan_id=first(values, "plan_id"),
            risk_acknowledged=confirmed_flag(values, "risk_acknowledged"),
        )
        result["outcome"] = ctx.services.engine.apply(ctx.actor, change_set_id, confirmation)
        return ""

    notice = _run(work, "Apply")
    if "outcome" in result:
        notice = _apply_notice(ctx, result["outcome"])
    return _body(ctx, notice)


@router.post("/changes/{change_set_id}/discard", response_model=None)
def discard(change_set_id: int, ctx: Ctx) -> Response:
    """Remove every staged change of a change set; DMS stays unchanged."""

    def work() -> str:
        change_set = ctx.services.staging.get_change_set(ctx.actor, change_set_id)
        if change_set.status != STATUS_AWAITING_EXTERNAL:
            _own_open_set(ctx, change_set_id)
        ctx.services.staging.discard_change_set(ctx.actor, change_set_id)
        return "The staged changes were removed."

    notice = _run(work, "Removed")
    if notice.kind == "error":
        return _body(ctx, notice)
    if ctx.request.headers.get("HX-Request"):
        return HTMLResponse("", headers={"HX-Redirect": CHANGES_URL})
    return RedirectResponse(CHANGES_URL, status_code=HTTPStatus.SEE_OTHER)


@router.post("/changes/{change_set_id}/discard-items")
def discard_items(change_set_id: int, ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Remove one change as a whole; the server groups the stored items, the token only names a group."""

    def work() -> str:
        change_set = _own_open_set(ctx, change_set_id)
        token = first(values, "operation")
        operation = next((item for item in group_changes(change_set.items) if item.token == token), None)
        if operation is None:
            message = "That change is no longer part of your changes."
            raise ValueError(message)
        # Discarding a domain creation removes its postmaster mailbox with it.
        members = operation.items[:1] if token.startswith("domain:") else operation.items
        with ctx.services.staging.atomic_changes():
            for item in members:
                ctx.services.staging.discard_change(ctx.actor, change_set_id, item.id)
        return f"{operation.title} was removed; DMS remains unchanged."

    notice = _run(work, "Removed")
    return _body(ctx, notice)


@router.post("/changes/{change_set_id}/rebase", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def rebase(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    def work() -> str:
        _own_open_set(ctx, change_set_id, conflicted=True)
        ctx.services.staging.rebase_change_set(ctx.actor, change_set_id)
        return "Your changes now use the latest saved configuration."

    notice = _run(work, "Updated")
    return _body(ctx, notice)


@router.post("/changes/{change_set_id}/recheck", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def recheck(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Check again: re-validate one change set against the real state; nothing is applied."""

    def work() -> str:
        _own_open_set(ctx, change_set_id)
        result = ctx.services.staging.recheck_change_set(ctx.actor, change_set_id)
        if result.valid:
            return "The changes were checked again and are still valid."
        return "The changes were checked again. Some of them need attention before they can be applied."

    notice = _run(work, "Checked")
    return _body(ctx, notice)


@router.post("/changes/{change_set_id}/split")
def split(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Move the Container_Recreate changes into a second step of the same administrator (Requirement 49.9)."""

    def work() -> str:
        staging, actor = ctx.services.staging, ctx.actor
        with staging.atomic_changes():
            change_set = _own_open_set(ctx, change_set_id)
            moved = [item for item in change_set.items if item.apply_class == "container_recreate"]
            if not moved or len(moved) == len(change_set.items):
                message = "These changes contain only one apply class; there is nothing to split."
                raise ValueError(message)
            if any(item.sensitive for item in moved):
                message = "Secret values cannot be moved. Remove them first."
                raise ValueError(message)
            new_id = staging.create_change_set(actor).id
            for item in moved:
                if item.kind is ChangeItemKind.RESET:
                    staging.stage_reset(actor, new_id, item.logical_key)
                else:
                    staging.stage_change(actor, new_id, item.logical_key, item.new_value)
            for item in moved:
                staging.discard_change(actor, change_set_id, item.id)
        return (
            "Your changes are now applied in two steps: first the other changes, then the one that recreates "
            "the DMS container."
        )

    notice = _run(work, "Two steps")
    return _body(ctx, notice)


# Verification of a finished apply; neither route executes an operation again


@router.post("/changes/{change_set_id}/verify-external", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def verify_external(change_set_id: int, ctx: Ctx, values: FormValues) -> HTMLResponse:
    result: dict[str, ApplyOutcome] = {}

    def work() -> str:
        result["outcome"] = ctx.services.engine.verify_external_apply(
            change_set_id, actor=ctx.actor, reported_applied=confirmed_flag(values, "reported_applied")
        )
        return ""

    notice = _run(work, "Verification")
    if "outcome" in result:
        notice = _external_notice(ctx, result["outcome"])
    return _body(ctx, notice)


@router.post("/changes/{change_set_id}/reverify", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def reverify(change_set_id: int, ctx: Ctx) -> HTMLResponse:
    """Compare the mail server with the finished apply again; the engine repeats the verify phase only."""
    result: dict[str, bool] = {}

    def work() -> str:
        result["verified"] = ctx.services.engine.reverify(ctx.actor, change_set_id).all_verified
        return "All steps are verified."

    notice = _run(work, "Verification")
    if result.get("verified") is False:
        notice = Notice(
            "warning",
            "Verification",
            "At least one step is still not verified. Nothing was executed again. See what to do next below.",
        )
    return _body(ctx, notice)


# The starting point and the deviations


@router.post("/changes/starting-point")
def starting_point(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        result = ctx.services.drift.confirm_initialization(ctx.actor, first(values, "digest"))
        return f"The mail server's current state is saved as the starting point (revision {result.revision})."

    notice = _run(work, "Starting point")
    return _body_checked(ctx, notice)


@router.post("/changes/deviations/adopt", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def deviations_adopt(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        result = ctx.services.drift.adopt_actual_state(ctx.actor, first(values, "digest"))
        return f"The mail server's values are now the saved configuration (revision {result.revision})."

    notice = _run(work, "Adopted")
    return _body_checked(ctx, notice)


@router.post("/changes/deviations/keep", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def deviations_keep(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        key, reason = first(values, "key"), first(values, "reason")
        if not key or not reason:
            message = "A key and a reason are required."
            raise ValueError(message)
        ctx.services.drift.keep_drift(ctx.actor, key, reason)
        return f"The difference for {subject_title(key)} is kept with the supplied reason."

    notice = _run(work, "Kept")
    return _body_checked(ctx, notice)


@router.post("/changes/deviations/restore", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def deviations_restore(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Stage the saved values into the own cart; nothing is replaced before review and confirmation."""

    def work() -> str:
        keys = first(values, "keys").split() or None
        result = ctx.services.drift.restore_desired_state(ctx.actor, keys, change_set_id=draft(ctx).id)
        return f"{len(result.staged)} restoring change(s) were added to your changes. Review and apply them above."

    notice = _run(work, "Staged")
    return _body_checked(ctx, notice)
