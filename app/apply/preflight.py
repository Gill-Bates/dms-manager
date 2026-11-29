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

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.adapters.base import Availability, DmsAdapter, NotTranslatableError
from app.adapters.capability_detector import DetectionResult
from app.apply.deployment_export import DeploymentExportError, build_variables, export_settings
from app.apply.model import (
    CODE_BASELINE_UNKNOWN,
    CODE_CAPABILITY,
    CODE_DEPENDENCY,
    CODE_EMPTY,
    CODE_EXPORT_INVALID,
    CODE_INVALID_VALUE,
    CODE_MISSING_CREDENTIAL,
    CODE_MIXED,
    CODE_NO_BACKUP,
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
from app.db.sqlite.repositories import Record
from app.schemas.capabilities import Capability
from app.settings.registry import (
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


def run_preflight(items: list[Record], context: PreflightContext) -> PreflightResult:
    """All findings of the Change_Set; the result is ``ok`` exactly when there are none."""
    findings: list[Finding] = []
    if not context.initialized:
        message = "DMS-Schreiben ist gesperrt: der Desired_State ist nicht initialisiert"
        findings.append(Finding(code=CODE_NOT_INITIALIZED, message=message))
    if not items:
        findings.append(Finding(code=CODE_EMPTY, message="das Change_Set enthält keine Änderung"))
    if not context.actual_complete:
        message = "der Actual_State ist nicht vollständig lesbar; ohne ihn wird nichts angewendet"
        findings.append(Finding(code=CODE_UNREADABLE_STATE, message=message))
    resolved = _resolve(items, context, findings)
    classes = sorted({definition.apply_class.value for definition, _ in resolved.values()})
    _check_permissions(resolved, context, findings)
    _check_capabilities(resolved, context, findings)
    if items and not (context.detection.writes_enabled or context.adapter.simulated):
        message = f"Schreiboperationen sind gesperrt: {context.detection.reason}"
        findings.append(Finding(code=CODE_WRITES_LOCKED, message=message))
    _check_dependencies(items, resolved, context, findings)
    _check_baseline(resolved, context, findings)
    _check_passwords(items, context.registry, findings)
    split = _check_mixed(resolved, findings)
    _check_recreate(items, resolved, context, findings)
    return PreflightResult(ok=not findings, findings=findings, apply_classes=classes, split_offer=split)


def _resolve(
    items: list[Record], context: PreflightContext, findings: list[Finding]
) -> dict[str, tuple[SettingDefinition, dict[str, str]]]:
    """Look up every key; keys that fail an input check are reported and left out of the later checks."""
    resolved: dict[str, tuple[SettingDefinition, dict[str, str]]] = {}
    carried = _domains_with_created_mailbox(items, context.registry)
    for item in sorted(items, key=lambda record: record["logical_key"]):
        key = item["logical_key"]
        try:
            definition, placeholders = context.registry.lookup(key)
        except UnknownSettingError:
            message = f"{key} ist nicht in der Settings_Registry geführt"
            findings.append(Finding(code=CODE_UNMANAGED, message=message, keys=[key]))
            continue
        if definition.apply_class in {ApplyClass.OPERATIONAL_ACTION, ApplyClass.UNSUPPORTED}:
            message = f"{key}: die Apply_Klasse {definition.apply_class.value} ist in einem Change_Set nicht ausführbar"
            findings.append(Finding(code=CODE_UNSUPPORTED, message=message, keys=[key]))
            continue
        carried_domain = definition.key == KEY_DOMAIN_EXISTS and item["new_value"] is True
        if carried_domain and placeholders["domain"] in carried:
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


def _translatable(
    item: Record, definition: SettingDefinition, context: PreflightContext, findings: list[Finding]
) -> bool:
    key = item["logical_key"]
    try:
        checked = definition.validate_value(item["new_value"])
        if definition.key not in MANAGER_INTERNAL_KEYS:
            context.adapter.to_dms(key, checked)
    except SettingValueError as error:
        findings.append(Finding(code=CODE_INVALID_VALUE, message=f"{key}: {error.reason}", keys=[key]))
    except NotTranslatableError as error:
        message = f"{key}: die erkannte DMS-Version kennt dafür keinen nachgewiesenen Weg ({error.reason})"
        findings.append(Finding(code=CODE_NOT_TRANSLATABLE, message=message, keys=[key]))
    else:
        return True
    return False


def _check_permissions(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], context: PreflightContext, findings: list[Finding]
) -> None:
    for key, (definition, _) in resolved.items():
        if not context.holds(definition.required_permission):
            message = f"{key}: die Berechtigung {definition.required_permission} fehlt"
            findings.append(Finding(code=CODE_PERMISSION, message=message, keys=[key]))


def _check_capabilities(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], context: PreflightContext, findings: list[Finding]
) -> None:
    for key, (definition, _) in resolved.items():
        for capability in _needed_capabilities(definition):
            outcome = context.detection.capabilities.get(capability)
            state = Availability.UNKNOWN if outcome is None else outcome.state
            if state is not Availability.AVAILABLE:
                message = f"{key}: die Capability {capability.value} ist {state.value}"
                detail = {"capability": capability.value, "state": state.value}
                findings.append(Finding(code=CODE_CAPABILITY, message=message, keys=[key], detail=detail))


def _check_dependencies(
    items: list[Record],
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]],
    context: PreflightContext,
    findings: list[Finding],
) -> None:
    """Dependencies of the Candidate_State: approved plus staged values, never defaults (40.5, 40.9)."""
    values = {key: value for key, value in context.desired_values.items() if _known(context.registry, key)}
    staged = set()
    for item in items:
        key = item["logical_key"]
        if key in resolved and not resolved[key][0].sensitive:
            values[key] = item["new_value"]
            staged.add(key)
    for violation in context.registry.check_dependencies(values):
        if violation.key in staged or violation.requires_key in staged:
            message = f"{violation.key} braucht {violation.requires_key}: {violation.reason}"
            keys = [violation.key, violation.requires_key]
            findings.append(Finding(code=CODE_DEPENDENCY, message=message, keys=keys))


def _known(registry: SettingsRegistry, key: str) -> bool:
    try:
        registry.lookup(key)
    except UnknownSettingError:
        return False
    return True


def _check_baseline(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], context: PreflightContext, findings: list[Finding]
) -> None:
    for key in sorted(set(resolved) & context.desired_unknown):
        if resolved[key][0].key in MANAGER_INTERNAL_KEYS:
            continue
        message = f"{key}: der Wert ist in der Initialübernahme als unbekannt markiert; die Änderung bleibt gesperrt"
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
                message = f"{address}: für ein neues Postfach fehlt das vorgemerkte Passwort"
                findings.append(Finding(code=CODE_MISSING_CREDENTIAL, message=message, keys=[key]))


def _check_mixed(
    resolved: Mapping[str, tuple[SettingDefinition, dict[str, str]]], findings: list[Finding]
) -> SplitOffer | None:
    recreate = sorted(key for key, (d, _) in resolved.items() if d.apply_class is ApplyClass.CONTAINER_RECREATE)
    other = sorted(key for key, (d, _) in resolved.items() if d.apply_class is not ApplyClass.CONTAINER_RECREATE)
    if not recreate or not other:
        return None
    classes = sorted({d.apply_class.value for d, _ in resolved.values()})
    message = (
        f"das Change_Set mischt Container_Recreate mit anderen Apply_Klassen ({', '.join(classes)}); "
        "bitte in ein Change_Set nur mit Container_Recreate und eines mit den übrigen Änderungen aufteilen"
    )
    findings.append(Finding(code=CODE_MIXED, message=message, keys=[*recreate, *other], detail={"classes": classes}))
    return SplitOffer(container_recreate_keys=recreate, other_keys=other, message=message)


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
        message = "vor einer Neuerstellung des DMS_Container muss eine Sicherung der Verwaltungsdaten möglich sein"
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
        needed.update(_needed_capabilities(definition))
    return needed


def _needed_capabilities(definition: SettingDefinition) -> list[Capability]:
    needed = list(definition.capabilities)
    if definition.apply_class is ApplyClass.CONTAINER_RECREATE:
        needed.append(Capability.DEPLOYMENT_EXPORT)
    return list(dict.fromkeys(needed))
