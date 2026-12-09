#!/usr/bin/env python3
#
# app/apply/plan.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Execution plan: the ordered adapter operations of a Change_Set (Requirement 43.6, 43.7, 45.3).

The plan is a pure function of the Change_Set, the observed Actual_State and the adapter state: the same
input gives the same steps in the same order, whatever the order in which changes were staged. Secrets
never enter the plan; a step only names the parameters whose value is read from the Change_Set at run time.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import FunctionalError
from app.adapters.contract import (
    OPERATION_EXPORT_DEPLOYMENT,
    OPERATION_WRITE_START_SETTINGS,
    ResetMarker,
    WriteStartSettingsParams,
    operation,
)
from app.apply.deployment_export import export_settings
from app.apply.model import ApplyError, ExecutionPlan, OperatorStep, PlanStep
from app.db.sqlite.repositories import Record
from app.schemas.domain import AliasKind, SettingScalar, alias_kind_of
from app.services.actual_state import ActualState
from app.services.staging import ChangeItemKind
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    MANAGER_INTERNAL_KEYS,
    ApplyClass,
    SettingsRegistry,
)

RECREATE_COMPONENT = "DMS container (recreation)"
START_SETTINGS_COMPONENT = "Start settings"
OPERATOR_RECREATE_KIND = "recreate_mail_server"
OPERATOR_RECREATE_DIRECTORY = "docker/"
OPERATOR_RECREATE_COMMAND = "docker compose up -d --force-recreate mailserver"
OPERATOR_RECREATE_NOTE = (
    "Run it in the docker/ directory of the installation after the apply has finished. "
    "A restart (docker compose restart) does not apply start settings consistently: it takes over only parts "
    "of them and can leave DMS inconsistent; only the recreate is supported."
)
NOTE_NO_ROLLBACK = "An apply is not a transactional apply and offers no guaranteed rollback."
NOTE_SIMULATED = "Simulation: the apply changes only the simulated DMS adapter, no real DMS."
RISK_NO_DMS_BACKUP = "no verified DMS backup available"
RISK_COVERAGE = "full recovery coverage is not verified"

_RANK_ALIAS_REMOVE = 0
_RANK_MAILBOX_DELETE = 1
_RANK_MAILBOX_CREATE = 2
_RANK_PASSWORD = 3
_RANK_QUOTA = 4
_RANK_ALIAS_SET = 5
_RANK_START = 6
_RANK_EXPORT = 7
_PLAN_ID_LENGTH = 32


# The adapter's planner of the start-settings batch: target values or resets in, write parameters out.
type StartBatchPreparer = Callable[[Mapping[str, SettingScalar | ResetMarker]], WriteStartSettingsParams]


@dataclass(frozen=True)
class PlanInputs:
    """Everything the plan depends on."""

    change_set_id: int
    base_revision: int | None
    content_digest: str
    items: list[Record]
    registry: SettingsRegistry
    actual: ActualState
    desired_values: Mapping[str, Any]
    adapter_state: Mapping[str, Any]
    simulated: bool
    last_verified_dms_backup: str | None = None
    prepare_start_write: StartBatchPreparer | None = None


@dataclass
class _Draft:
    rank: int
    sort_key: str
    operation: str
    logical_keys: list[str]
    parameters: dict[str, Any]
    secret_parameters: list[str] = field(default_factory=list)
    expected: dict[str, Any] = field(default_factory=dict)
    components: list[str] = field(default_factory=list)
    credential_address: str | None = None
    compensation: dict[str, Any] | None = None
    apply_class: ApplyClass = ApplyClass.RUNTIME_CHANGE


def build_plan(inputs: PlanInputs) -> ExecutionPlan:
    """Build the deterministic plan; the Preflight_Validation has to pass first."""
    drafts = _drafts(inputs)
    drafts.sort(key=lambda draft: (draft.rank, draft.sort_key))
    known = inputs.actual.known()
    steps = [
        PlanStep(
            index=index,
            operation=draft.operation,
            logical_keys=sorted(draft.logical_keys),
            apply_class=draft.apply_class.value,
            parameters=draft.parameters,
            secret_parameters=draft.secret_parameters,
            expected=dict(sorted(draft.expected.items())),
            before={key: known[key] for key in sorted(draft.logical_keys) if key in known},
            components=sorted(set(draft.components)),
            credential_address=draft.credential_address,
            compensation=draft.compensation,
        )
        for index, draft in enumerate(drafts)
    ]
    export = any(step.operation == OPERATION_EXPORT_DEPLOYMENT for step in steps)
    start = any(step.operation == OPERATION_WRITE_START_SETTINGS for step in steps)
    recreate = export or start
    operator_steps = (
        [
            OperatorStep(
                kind=OPERATOR_RECREATE_KIND,
                working_directory=OPERATOR_RECREATE_DIRECTORY,
                command=OPERATOR_RECREATE_COMMAND,
                note=OPERATOR_RECREATE_NOTE,
            )
        ]
        if start
        else []
    )
    classes = sorted({step.apply_class for step in steps})
    risk: list[str] = []
    if recreate:
        risk = [RISK_COVERAGE] if inputs.last_verified_dms_backup is not None else [RISK_NO_DMS_BACKUP, RISK_COVERAGE]
    notes = [NOTE_NO_ROLLBACK, *([NOTE_SIMULATED] if inputs.simulated else [])]
    body = {
        "change_set_id": inputs.change_set_id,
        "content_digest": inputs.content_digest,
        "base_revision": inputs.base_revision,
        "steps": [step.model_dump(mode="json") for step in steps],
        "operator_steps": [step.model_dump(mode="json") for step in operator_steps],
        "adapter_state": dict(inputs.adapter_state),
        # The confirmation covers the backup and risks shown with the plan; a change must invalidate it.
        "last_verified_dms_backup": inputs.last_verified_dms_backup,
        "risk_reasons": risk,
    }
    plan_id = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return ExecutionPlan(
        plan_id=plan_id[:_PLAN_ID_LENGTH],
        change_set_id=inputs.change_set_id,
        content_digest=inputs.content_digest,
        base_revision=inputs.base_revision,
        steps=steps,
        apply_classes=classes,
        affected_components=sorted({component for step in steps for component in step.components}),
        recreations=[RECREATE_COMPONENT] if recreate else [],
        operator_steps=operator_steps,
        interruption_expected=recreate,
        requires_management_backup=export,
        last_verified_dms_backup=inputs.last_verified_dms_backup,
        requires_risk_confirmation=bool(risk),
        risk_reasons=risk,
        adapter_state=dict(inputs.adapter_state),
        simulated=inputs.simulated,
        notes=notes,
    )


def _drafts(inputs: PlanInputs) -> list[_Draft]:
    registry = inputs.registry
    mailboxes: dict[str, dict[str, Record]] = defaultdict(dict)
    drafts: list[_Draft] = []
    recreate_items: list[Record] = []
    start_items: list[Record] = []
    for item in inputs.items:
        definition, placeholders = registry.lookup(item["logical_key"])
        template = definition.key
        if template == KEY_MAILBOX_EXISTS:
            mailboxes[placeholders["address"]]["exists"] = item
        elif template == KEY_MAILBOX_CREDENTIAL:
            mailboxes[placeholders["address"]]["password"] = item
        elif template == KEY_MAILBOX_QUOTA:
            mailboxes[placeholders["address"]]["quota"] = item
        elif template == KEY_DOMAIN_EXISTS or template in MANAGER_INTERNAL_KEYS:
            continue
        elif template in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
            drafts.append(_alias_draft(item, placeholders, regex=template == KEY_REGEX_ALIAS_TARGETS))
        elif definition.apply_class is ApplyClass.MAIL_SERVER_RECREATE:
            start_items.append(item)
        elif definition.apply_class is ApplyClass.CONTAINER_RECREATE:
            recreate_items.append(item)
        else:
            message = f"{item['logical_key']} has no execution step"
            raise ApplyError("unplannable_key", message)
    for address, parts in mailboxes.items():
        drafts.extend(_mailbox_drafts(address, parts))
    if start_items:
        drafts.append(_start_draft(start_items, inputs))
    if recreate_items:
        drafts.append(_export_draft(recreate_items, inputs))
    return drafts


def _alias_draft(item: Record, placeholders: Mapping[str, str], *, regex: bool) -> _Draft:
    source = placeholders["pattern" if regex else "alias"]
    kind = AliasKind.REGEX if regex else alias_kind_of(source)
    targets = list(item["new_value"])
    identity = {"source": source, "kind": kind.value}
    if not targets:
        return _Draft(
            _RANK_ALIAS_REMOVE,
            item["logical_key"],
            "delete-alias",
            [item["logical_key"]],
            identity,
            expected={item["logical_key"]: []},
            components=["Aliases"],
        )
    safe = _safe_compensation("set-alias")
    return _Draft(
        _RANK_ALIAS_SET,
        item["logical_key"],
        "set-alias",
        [item["logical_key"]],
        {**identity, "targets": targets},
        expected={item["logical_key"]: targets},
        components=["Aliases"],
        compensation=None if safe is None else {**safe, "parameters": identity},
    )


def _safe_compensation(name: str) -> dict[str, Any] | None:
    """The compensating action the contract marks as safe, if any (Requirement 43.18)."""
    for action in operation(name).compensating_actions:
        if action.get("safe") is True:
            return {"operation": action["operation"], "condition": action["condition"]}
    return None


def _mailbox_drafts(address: str, parts: Mapping[str, Record]) -> list[_Draft]:
    exists, password, quota = parts.get("exists"), parts.get("password"), parts.get("quota")
    if exists is not None and exists["new_value"] is False:
        return [
            _Draft(
                _RANK_MAILBOX_DELETE,
                address,
                "delete-mailbox",
                [exists["logical_key"]],
                {"address": address},
                expected={exists["logical_key"]: False},
                components=["Mailboxes"],
            )
        ]
    if exists is not None:
        keys = [exists["logical_key"]]
        parameters: dict[str, Any] = {"address": address}
        expected: dict[str, Any] = {exists["logical_key"]: True}
        if password is not None:
            keys.append(password["logical_key"])
        if quota is not None:
            keys.append(quota["logical_key"])
            expected[quota["logical_key"]] = quota["new_value"]
            if quota["new_value"]:
                parameters["quota_bytes"] = quota["new_value"]
        return [
            _Draft(
                _RANK_MAILBOX_CREATE,
                address,
                "create-mailbox",
                keys,
                parameters,
                ["password_hash"],
                expected,
                ["Mailboxes"],
                credential_address=address,
            )
        ]
    drafts = []
    if password is not None:
        drafts.append(
            _Draft(
                _RANK_PASSWORD,
                address,
                "set-mailbox-password",
                [password["logical_key"]],
                {"address": address},
                ["password_hash"],
                components=["Passwords"],
                credential_address=address,
            )
        )
    if quota is not None:
        limit = quota["new_value"] or None
        drafts.append(
            _Draft(
                _RANK_QUOTA,
                address,
                "set-quota-target",
                [quota["logical_key"]],
                {"address": address, "limit_bytes": limit},
                expected={quota["logical_key"]: quota["new_value"]},
                components=["Quota"],
            )
        )
    return drafts


def start_target(items: list[Record]) -> dict[str, SettingScalar | ResetMarker]:
    """The staged start settings as the adapter's planner takes them: target values and reset markers by key."""
    return {
        item["logical_key"]: ResetMarker(reset=True) if item["kind"] == ChangeItemKind.RESET else item["new_value"]
        for item in sorted(items, key=lambda item: item["logical_key"])
    }


def _start_draft(items: list[Record], inputs: PlanInputs) -> _Draft:
    """One batch for all start settings; the adapter plans files, observed texts and write order (Requirement 3.2)."""
    prepare = inputs.prepare_start_write
    if prepare is None:
        message = "start settings cannot be planned without the adapter's write planner"
        raise ApplyError("unplannable_key", message)
    target = start_target(items)
    resets = {key for key, value in target.items() if isinstance(value, ResetMarker)}
    try:
        batch = prepare(target)
    except FunctionalError as error:
        raise ApplyError(error.code, error.message) from error
    # The expected Written_State is the stored file, never the Registry_Default a reset leads to (Requirement 3.3).
    # An empty list has no file, like a reset.
    expected = {
        key: {"present": False} if key in resets or value == [] else {"present": True, "value": value}
        for key, value in target.items()
    }
    safe = _safe_compensation(OPERATION_WRITE_START_SETTINGS)
    return _Draft(
        _RANK_START,
        "start",
        OPERATION_WRITE_START_SETTINGS,
        list(target),
        batch.model_dump(mode="json"),
        expected=expected,
        components=[START_SETTINGS_COMPONENT],
        compensation=None if safe is None else {**safe, "parameters": {"keys": batch.order}},
        apply_class=ApplyClass.MAIL_SERVER_RECREATE,
    )


def _export_draft(items: list[Record], inputs: PlanInputs) -> _Draft:
    settings, _ = export_settings(items, inputs.desired_values, inputs.registry)
    staged = sorted(item["logical_key"] for item in items)
    return _Draft(
        _RANK_EXPORT,
        "export",
        OPERATION_EXPORT_DEPLOYMENT,
        staged,
        {"settings": settings},
        expected={key: settings[key] for key in staged},
        components=[RECREATE_COMPONENT, *(f"Service {_service_of(key)}" for key in staged)],
        apply_class=ApplyClass.CONTAINER_RECREATE,
    )


def _service_of(key: str) -> str:
    if key.startswith("services."):
        return key.split(".")[1]
    return "rspamd" if key.startswith("spam.") else "dkim"


__all__ = ["PlanInputs", "StartBatchPreparer", "build_plan", "start_target"]
