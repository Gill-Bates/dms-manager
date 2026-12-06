#!/usr/bin/env python3
#
# app/apply/preflight.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Preflight_Validation: inputs, permissions, capabilities, dependencies and Apply classes (Requirement 43.3).

The check runs before any change reaches DMS. It rejects what the detected version cannot do (43.4), what
the adapter cannot translate (unknown DMS parameters, 43.5) and Change_Sets that mix Container_Recreate with
another Apply class (43.16), and it names the reason of every rejection.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import Availability, DmsAdapter, FunctionalError, NotTranslatableError, TechnicalError
from app.adapters.capability_detector import DetectionResult
from app.adapters.capability_matrix import FunctionSupport, contracts_dir
from app.adapters.version_declaration import REVIEWED_RELEASES
from app.apply.deployment_export import DeploymentExportError, build_variables, export_settings
from app.apply.model import (
    CODE_BASELINE_UNKNOWN,
    CODE_CAPABILITY,
    CODE_CONSTRAINT,
    CODE_COUPLED_UNPROVEN,
    CODE_DEPENDENCY,
    CODE_EMPTY,
    CODE_EXPORT_INVALID,
    CODE_INVALID_VALUE,
    CODE_MISSING_CREDENTIAL,
    CODE_MIXED,
    CODE_NO_BACKUP,
    CODE_NO_SAFE_ORDER,
    CODE_NOT_INITIALIZED,
    CODE_NOT_TRANSLATABLE,
    CODE_PERMISSION,
    CODE_UNMANAGED,
    CODE_UNREADABLE_STATE,
    CODE_UNSUPPORTED,
    CODE_WRITES_LOCKED,
    Finding,
    PreflightResult,
    SplitOffer,
)
from app.apply.plan import StartBatchPreparer, start_target
from app.db.sqlite.repositories import Record
from app.schemas.capabilities import Capability
from app.schemas.domain import CATCH_ALL_PREFIX, AliasKind, alias_kind_of
from app.services.staging import ChangeItemKind
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    MANAGER_INTERNAL_KEYS,
    ApplyClass,
    SettingDefinition,
    SettingsRegistry,
    SettingValueError,
    UnknownSettingError,
    logical_key,
)


@dataclass(frozen=True)
class PreflightContext:
    """What the checks need besides the staged changes."""

    registry: SettingsRegistry
    adapter: DmsAdapter
    detection: DetectionResult
    desired_values: Mapping[str, Any]
    desired_unknown: frozenset[str]
    initialized: bool
    holds: Callable[[str], bool]
    management_backup_available: bool
    actual_complete: bool = True
    coupled_start_batches_proven: bool = False
    # Known written values of keys a staged setting depends on; the Desired_State wins where it holds the key.
    observed_values: Mapping[str, Any] = field(default_factory=dict)


_EVIDENCED = frozenset({FunctionSupport.SUPPORTED, FunctionSupport.RESTRICTED})


def run_preflight(items: list[Record], context: PreflightContext) -> PreflightResult:
    """All findings of the Change_Set; the result is ``ok`` exactly when there are none."""
    findings: list[Finding] = []
    if not context.initialized:
        message = "DMS writing is blocked: the desired state is not initialized"
        findings.append(Finding(code=CODE_NOT_INITIALIZED, message=message))
    if not items:
        findings.append(Finding(code=CODE_EMPTY, message="the change set contains no change"))
    if not context.actual_complete:
        message = "the actual state is not fully readable; nothing is applied without it"
        findings.append(Finding(code=CODE_UNREADABLE_STATE, message=message))
    resolved = _resolve(items, context, findings)
    classes = sorted({definition.apply_class.value for definition, _ in resolved.values()})
    _check_permissions(resolved, context, findings)
    _check_capabilities(resolved, context, findings)
    if _touches_dms(items, context.registry) and not (context.detection.writes_enabled or context.adapter.simulated):
        message = f"Write operations are blocked: {context.detection.reason}"
        findings.append(Finding(code=CODE_WRITES_LOCKED, message=message))
    _check_dependencies(items, resolved, context, findings)
    _check_start_settings(items, resolved, context, findings)
    _check_baseline(resolved, context, findings)
    _check_passwords(items, context.registry, findings)
    split = _check_mixed(resolved, findings)
    _check_recreate(items, resolved, context, findings)
    return PreflightResult(ok=not findings, findings=findings, apply_classes=classes, split_offer=split)


# No setting has this class until an integration check proves that a restart adopts the value (Requirement 3.1).
_NOT_PLANNED = frozenset({ApplyClass.MAIL_SERVER_RESTART})
_RECREATE_LABELS = {
    ApplyClass.CONTAINER_RECREATE: "Container_Recreate",
    ApplyClass.MAIL_SERVER_RECREATE: "Mail_Server_Recreate",
}
COUPLED_BATCH_CHECK = "SS-10"
# A clean Git commit id: the gate appends "+uncommitted" for a dirty tree and writes "unknown" when git fails.
_COMMIT_ID = re.compile(r"[0-9a-f]{7,40}")
_ADAPTER_CODES = {
    "setting_not_managed": CODE_UNMANAGED,
    "invalid_value": CODE_INVALID_VALUE,
    "baseline_unknown": CODE_BASELINE_UNKNOWN,
    "no_safe_write_order": CODE_NO_SAFE_ORDER,
}


def _touches_dms(items: list[Record], registry: SettingsRegistry) -> bool:
    """True when a staged key is not a Manager-owned one; those need no DMS compatibility."""
    for item in items:
        try:
            definition, _ = registry.lookup(item["logical_key"])
        except UnknownSettingError:
            return True
        if definition.key not in MANAGER_INTERNAL_KEYS:
            return True
    return False


def _resolve(
    items: list[Record], context: PreflightContext, findings: list[Finding]
) -> dict[str, tuple[SettingDefinition, dict[str, str]]]:
    """Look up every key; keys that fail an input check are reported and left out of the later checks."""
    resolved: dict[str, tuple[SettingDefinition, dict[str, str]]] = {}
    carried = _domains_with_created_mailbox(items, context.registry)
    emptied = _domains_with_removed_objects(items, context.registry)
    for item in sorted(items, key=lambda record: record["logical_key"]):
        key = item["logical_key"]
        try:
            definition, placeholders = context.registry.lookup(key)
        except UnknownSettingError:
            message = f"{key} is not tracked in the settings registry"
            findings.append(Finding(code=CODE_UNMANAGED, message=message, keys=[key]))
            continue
        if definition.apply_class in {ApplyClass.OPERATIONAL_ACTION, ApplyClass.UNSUPPORTED}:
            message = f"{key}: apply class {definition.apply_class.value} cannot be executed in a change set"
            if definition.restriction_reason:
                message = f"{message} ({definition.restriction_reason})"
            findings.append(Finding(code=CODE_UNSUPPORTED, message=message, keys=[key]))
            continue
        if definition.apply_class in _NOT_PLANNED:
            message = f"{key}: apply class {definition.apply_class.value} cannot be executed in a change set yet"
            findings.append(Finding(code=CODE_UNSUPPORTED, message=message, keys=[key]))
        carried_domain = definition.key == KEY_DOMAIN_EXISTS
        if carried_domain and placeholders["domain"] in (carried if item["new_value"] is True else emptied):
            resolved[key] = (definition, placeholders)
            continue
        if not _translatable(item, definition, context, findings):
            continue
        resolved[key] = (definition, placeholders)
    return resolved


def _domains_with_created_mailbox(items: list[Record], registry: SettingsRegistry) -> set[str]:
    """Domains that DMS learns from a mailbox created in the same Change_Set; their domain key needs no own write."""
    domains: set[str] = set()
    for item in items:
        try:
            definition, placeholders = registry.lookup(item["logical_key"])
        except UnknownSettingError:
            continue
        if definition.key == KEY_MAILBOX_EXISTS and item["new_value"] is True:
            domains.add(placeholders["address"].rpartition("@")[2])
    return domains


def _domains_with_removed_objects(items: list[Record], registry: SettingsRegistry) -> set[str]:
    """Domains that DMS forgets once their mailboxes or aliases are removed in the same Change_Set.

    A domain removal without such an object stays untranslatable, and the dependents check of the Apply refuses
    one that leaves objects behind.
    """
    domains: set[str] = set()
    for item in items:
        try:
            definition, placeholders = registry.lookup(item["logical_key"])
        except UnknownSettingError:
            continue
        if definition.key == KEY_MAILBOX_EXISTS and item["new_value"] is False:
            domains.add(placeholders["address"].rpartition("@")[2])
        elif definition.key == KEY_ALIAS_TARGETS and item["new_value"] == []:
            source = placeholders["alias"]
            catch_all = alias_kind_of(source) is AliasKind.CATCH_ALL
            domains.add(source.removeprefix(CATCH_ALL_PREFIX) if catch_all else source.rpartition("@")[2])
    return domains


def _translatable(
    item: Record, definition: SettingDefinition, context: PreflightContext, findings: list[Finding]
) -> bool:
    key = item["logical_key"]
    if item["kind"] == ChangeItemKind.RESET:
        # A reset carries no value; the adapter's write planner decides whether the file can be removed.
        return True
    try:
        checked = definition.validate_value(item["new_value"])
        if definition.key not in MANAGER_INTERNAL_KEYS:
            context.adapter.to_dms(key, checked)
    except SettingValueError as error:
        findings.append(Finding(code=CODE_INVALID_VALUE, message=f"{key}: {error.reason}", keys=[key]))
    except NotTranslatableError as error:
        message = f"{key}: the detected DMS version has no verified path for it ({error.reason})"
        findings.append(Finding(code=CODE_NOT_TRANSLATABLE, message=message, keys=[key]))
    else:
        return True
    return False


def _check_permissions(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], context: PreflightContext, findings: list[Finding]
) -> None:
    for key, (definition, _) in resolved.items():
        if not context.holds(definition.required_permission):
            message = f"{key}: the permission {definition.required_permission} is missing"
            findings.append(Finding(code=CODE_PERMISSION, message=message, keys=[key]))


def _check_capabilities(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], context: PreflightContext, findings: list[Finding]
) -> None:
    for key, (definition, _) in resolved.items():
        for capability in needed_capabilities(definition):
            outcome = context.detection.capabilities.get(capability)
            state = Availability.UNKNOWN if outcome is None else outcome.state
            if state is not Availability.AVAILABLE:
                message = f"{key}: capability {capability.value} is {state.value}"
                detail = {"capability": capability.value, "state": state.value}
                findings.append(Finding(code=CODE_CAPABILITY, message=message, keys=[key], detail=detail))
            elif not context.adapter.simulated and outcome is not None and outcome.support not in _EVIDENCED:
                message = f"{key}: capability {capability.value} is {outcome.support.value} for this DMS version"
                detail = {"capability": capability.value, "state": state.value, "support": outcome.support.value}
                findings.append(Finding(code=CODE_CAPABILITY, message=message, keys=[key], detail=detail))


def _check_dependencies(
    items: list[Record],
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]],
    context: PreflightContext,
    findings: list[Finding],
) -> None:
    """Dependencies of the Candidate_State: approved plus staged values, never defaults (40.5, 40.9)."""
    values = {key: value for key, value in context.observed_values.items() if _known(context.registry, key)}
    values.update({key: value for key, value in context.desired_values.items() if _known(context.registry, key)})
    staged = set()
    for item in items:
        key = item["logical_key"]
        if key in resolved and not resolved[key][0].sensitive:
            values[key] = item["new_value"]
            staged.add(key)
    for violation in context.registry.check_dependencies(values):
        if violation.key in staged or violation.requires_key in staged:
            message = f"{violation.key} requires {violation.requires_key}: {violation.reason}"
            keys = [violation.key, violation.requires_key]
            findings.append(Finding(code=CODE_DEPENDENCY, message=message, keys=keys))


def _known(registry: SettingsRegistry, key: str) -> bool:
    try:
        registry.lookup(key)
    except UnknownSettingError:
        return False
    return True


def start_preparer(adapter: DmsAdapter) -> StartBatchPreparer | None:
    """The adapter's planner of the start-settings batch; the adapter protocol leaves it optional."""
    preparer: StartBatchPreparer | None = getattr(adapter, "prepare_start_write", None)
    return preparer


def coupled_start_batches_proven(version: str | None, environ: Mapping[str, str] | None = None) -> bool:
    """True when the gate passed SS-10 against the reviewed image digest and names the manager revision."""
    digest = REVIEWED_RELEASES.get(version or "")
    if digest is None:
        return False
    source = contracts_dir(environ) / "integration" / f"start-settings-gate-{version}.json"
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
        checks = data["checks"]
        return (
            data["dms_version"] == version
            and str(data["image"]).endswith(f"@{digest}")
            and isinstance(data["manager_revision"], str)
            and _COMMIT_ID.fullmatch(data["manager_revision"]) is not None
            and any(check["id"] == COUPLED_BATCH_CHECK and check["status"] == "passed" for check in checks)
        )
    except OSError, ValueError, KeyError, TypeError:
        return False


def _check_start_settings(
    items: list[Record],
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]],
    context: PreflightContext,
    findings: list[Finding],
) -> None:
    """Size relations, release of coupled batches and the adapter's write plan (Requirements 3.9, 7.3)."""
    start = [
        item
        for item in items
        if item["logical_key"] in resolved
        and resolved[item["logical_key"]][0].apply_class is ApplyClass.MAIL_SERVER_RECREATE
    ]
    if not start:
        return
    keys = sorted(item["logical_key"] for item in start)
    violated = _check_constraints(items, resolved, context, findings)
    coupled = context.registry.coupled_keys(keys)
    if coupled and not context.coupled_start_batches_proven:
        grouped = "; ".join(" with ".join(group) for group in coupled)
        message = (
            f"start settings that depend on each other cannot be written in one change set yet ({grouped}): "
            f"the integration check {COUPLED_BATCH_CHECK} has not shown that DMS reads a valid value pair "
            "while the files are being written; stage them in separate change sets"
        )
        findings.append(
            Finding(code=CODE_COUPLED_UNPROVEN, message=message, keys=keys, detail={"check": COUPLED_BATCH_CHECK})
        )
    if violated:
        return
    preparer = start_preparer(context.adapter)
    if preparer is None:
        message = "the DMS adapter cannot plan start settings"
        findings.append(Finding(code=CODE_UNSUPPORTED, message=message, keys=keys))
        return
    try:
        preparer(start_target(start))
    except FunctionalError as error:
        findings.append(Finding(code=_ADAPTER_CODES.get(error.code, error.code), message=error.message, keys=keys))
    except TechnicalError as error:
        message = f"the stored start settings cannot be read: {error.message}"
        findings.append(Finding(code=CODE_UNREADABLE_STATE, message=message, keys=keys))


def _check_constraints(
    items: list[Record],
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]],
    context: PreflightContext,
    findings: list[Finding],
) -> bool:
    """Relations between values of the Candidate_State: approved plus staged values, a reset counts as default."""
    values = {key: value for key, value in context.desired_values.items() if _known(context.registry, key)}
    staged = set()
    for item in items:
        key = item["logical_key"]
        if key not in resolved or resolved[key][0].sensitive:
            continue
        staged.add(key)
        if item["kind"] == ChangeItemKind.RESET:
            values.pop(key, None)
        else:
            values[key] = item["new_value"]
    found = [v for v in context.registry.check_constraints(values) if staged.intersection(v.keys)]
    for violation in found:
        message = f"{' and '.join(violation.keys)}: {violation.reason}"
        findings.append(Finding(code=CODE_CONSTRAINT, message=message, keys=list(violation.keys)))
    return bool(found)


def _check_baseline(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], context: PreflightContext, findings: list[Finding]
) -> None:
    for key in sorted(set(resolved) & context.desired_unknown):
        if resolved[key][0].key in MANAGER_INTERNAL_KEYS:
            continue
        message = f"{key}: the value is marked unknown in the initial adoption; the change stays blocked"
        findings.append(Finding(code=CODE_BASELINE_UNKNOWN, message=message, keys=[key]))


def _check_passwords(items: list[Record], registry: SettingsRegistry, findings: list[Finding]) -> None:
    keys = {item["logical_key"] for item in items}
    for item in items:
        key = item["logical_key"]
        if (
            key.startswith("mailbox.")
            and key.endswith(".exists")
            and item["new_value"] is True
            and _known(registry, key)
        ):
            address = registry.lookup(key)[1]["address"]
            if logical_key(KEY_MAILBOX_CREDENTIAL, address) not in keys:
                message = f"{address}: the staged password is missing for a new mailbox"
                findings.append(Finding(code=CODE_MISSING_CREDENTIAL, message=message, keys=[key]))


def _check_mixed(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], findings: list[Finding]
) -> SplitOffer | None:
    """A recreate class (Container_Recreate, Mail_Server_Recreate) is applied on its own (Requirements 43.16, 3.2)."""
    groups = {
        apply_class: sorted(key for key, (d, _) in resolved.items() if d.apply_class is apply_class)
        for apply_class in _RECREATE_LABELS
    }
    present = [apply_class for apply_class, keys in groups.items() if keys]
    other = sorted(key for key, (d, _) in resolved.items() if d.apply_class not in _RECREATE_LABELS)
    if not present or (len(present) == 1 and not other):
        return None
    classes = sorted({d.apply_class.value for d, _ in resolved.values()})
    names = " and ".join(_RECREATE_LABELS[apply_class] for apply_class in present)
    if len(present) == 1:
        counterpart = "other apply classes"
        advice = f"one change set with only {names} and one with the remaining changes"
    else:
        counterpart = "other apply classes" if other else "each other"
        advice = "one change set per recreate class" + (" and one with the remaining changes" if other else "")
    message = f"the change set mixes {names} with {counterpart} ({', '.join(classes)}); split it into {advice}"
    container = groups[ApplyClass.CONTAINER_RECREATE]
    mail_server = groups[ApplyClass.MAIL_SERVER_RECREATE]
    keys = [*container, *mail_server, *other]
    findings.append(Finding(code=CODE_MIXED, message=message, keys=keys, detail={"classes": classes}))
    return SplitOffer(
        container_recreate_keys=container, other_keys=other, mail_server_recreate_keys=mail_server, message=message
    )


def _check_recreate(
    items: list[Record],
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]],
    context: PreflightContext,
    findings: list[Finding],
) -> None:
    recreate = [
        item for item in items if item["logical_key"] in resolved and _is_recreate(resolved[item["logical_key"]])
    ]
    if not recreate:
        return
    if not context.management_backup_available:
        message = "a management data backup must be possible before the DMS container is recreated"
        findings.append(Finding(code=CODE_NO_BACKUP, message=message))
    try:
        settings, sources = export_settings(recreate, context.desired_values, context.registry)
        build_variables(context.adapter, settings, sources, context.registry)
    except DeploymentExportError as error:
        findings.append(Finding(code=CODE_EXPORT_INVALID, message=str(error)))


def _is_recreate(entry: tuple[SettingDefinition, dict[str, str]]) -> bool:
    return entry[0].apply_class is ApplyClass.CONTAINER_RECREATE


def required_capabilities(items: list[Record], registry: SettingsRegistry) -> set[Capability]:
    """The capabilities the staged settings need; unmanaged keys need none (they are rejected anyway)."""
    needed: set[Capability] = set()
    for item in items:
        try:
            definition, _ = registry.lookup(item["logical_key"])
        except UnknownSettingError:
            continue
        needed.update(needed_capabilities(definition))
    return needed


def needed_capabilities(definition: SettingDefinition) -> list[Capability]:
    needed = list(definition.capabilities)
    if definition.apply_class is ApplyClass.CONTAINER_RECREATE:
        needed.append(Capability.DEPLOYMENT_EXPORT)
    return list(dict.fromkeys(needed))
