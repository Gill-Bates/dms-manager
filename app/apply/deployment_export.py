#!/usr/bin/env python3
#
# app/apply/deployment_export.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Deployment_Export: validated Compose and env files for settings that need a container recreate (Requirement 45.9).

v1 has no deployment mechanism that recreates the container, so the Management_App hands the operator a
validated export with instructions for the backup before and the way back (45.9, 45.10). The export
changes only Settings_Registry keys and sets every service of the function profile explicitly instead of
relying on version-dependent defaults (40.3). Variable names come from the adapter; nothing here knows
a DMS variable.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import DmsAdapter, NotTranslatableError
from app.db.sqlite.repositories import Record
from app.schemas.domain import SettingScalar
from app.settings.registry import (
    ApplyClass,
    SettingDefinition,
    SettingsRegistry,
    SettingValueError,
    UnknownSettingError,
)

DEFAULT_COMPOSE_SERVICE = "mailserver"
SOURCE_STAGED = "festgelegt_im_change_set"
SOURCE_DESIRED = "zuletzt_freigegeben"
SOURCE_PROFILE_DEFAULT = "profil_vorgabe"
SERVICE_PREFIX = "services."
ENV_TARGET = "env"

_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_VALUE = re.compile(r"^[A-Za-z0-9_.:\-]{0,128}$")
_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,127}$")
_SERVICE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}$")


class DeploymentExportError(ValueError):
    """The export does not validate against the schema of the deployment configuration (Requirement 45.10)."""


class ExportVariable(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    name: str
    value: str
    source: str


class DeploymentExport(BaseModel):
    """The files and instructions handed to the operator."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reference: str
    compose_service: str
    variables: list[ExportVariable]
    env_text: str
    compose_text: str
    instructions: list[str]


def export_settings(
    items: Iterable[Record], desired_values: Mapping[str, Any], registry: SettingsRegistry
) -> tuple[dict[str, SettingScalar], dict[str, str]]:
    """The Logical_Keys and values of the export plus the source of each value.

    Staged settings come first, every other service of the profile keeps its last approved value, and a
    service without any approved value takes the profile default of the Settings_Registry, named as such.
    """
    settings: dict[str, SettingScalar] = {}
    sources: dict[str, str] = {}
    for item in sorted(items, key=lambda record: record["logical_key"]):
        definition, _ = registry.lookup(item["logical_key"])
        if definition.apply_class is ApplyClass.CONTAINER_RECREATE:
            settings[item["logical_key"]] = item["new_value"]
            sources[item["logical_key"]] = SOURCE_STAGED
    for definition in registry.definitions:
        key = definition.key
        if not key.startswith(SERVICE_PREFIX) or definition.apply_class is not ApplyClass.CONTAINER_RECREATE:
            continue
        if key in settings:
            continue
        if key in desired_values:
            try:
                settings[key], sources[key] = definition.validate_value(desired_values[key]), SOURCE_DESIRED
            except SettingValueError as error:
                message = f"{key}: der gespeicherte Sollwert ist ungültig"
                raise DeploymentExportError(message) from error
        elif definition.default is not None:
            settings[key], sources[key] = definition.default, SOURCE_PROFILE_DEFAULT
    return dict(sorted(settings.items())), sources


def build_variables(
    adapter: DmsAdapter,
    settings: Mapping[str, SettingScalar],
    sources: Mapping[str, str],
    registry: SettingsRegistry,
) -> list[ExportVariable]:
    """Translate and validate the settings; raise DeploymentExportError when one does not fit."""
    variables: list[ExportVariable] = []
    seen: dict[str, str] = {}
    for key, value in settings.items():
        definition = _definition(registry, key)
        if definition.apply_class is not ApplyClass.CONTAINER_RECREATE or definition.sensitive:
            message = f"{key} gehört nicht in einen Deployment_Export"
            raise DeploymentExportError(message)
        try:
            representation = adapter.to_dms(key, definition.validate_value(value))
        except NotTranslatableError as error:
            message = f"{key} hat keine Darstellung in der Deployment_Konfiguration: {error.reason}"
            raise DeploymentExportError(message) from error
        if representation.target != ENV_TARGET:
            message = f"{key} wird nicht über eine Umgebungsvariable gesetzt"
            raise DeploymentExportError(message)
        if not _NAME.fullmatch(representation.name) or not _VALUE.fullmatch(representation.value):
            message = f"{key}: Variablenname oder -wert ist nicht zulässig"
            raise DeploymentExportError(message)
        if representation.name in seen:
            message = f"{key} und {seen[representation.name]} setzen dieselbe Variable {representation.name}"
            raise DeploymentExportError(message)
        seen[representation.name] = key
        variables.append(
            ExportVariable(key=key, name=representation.name, value=representation.value, source=sources.get(key, ""))
        )
    _require_explicit_services(settings, registry)
    return sorted(variables, key=lambda variable: variable.name)


def build_export(
    reference: str,
    variables: list[ExportVariable],
    *,
    compose_service: str = DEFAULT_COMPOSE_SERVICE,
) -> DeploymentExport:
    """The env file, the Compose override and the instructions for the operator."""
    if not _SERVICE_NAME.fullmatch(compose_service):
        message = "der Compose-Dienstname ist nicht zulässig"
        raise DeploymentExportError(message)
    if not _REFERENCE.fullmatch(reference):
        message = "die Export-Referenz ist nicht zulässig"
        raise DeploymentExportError(message)
    env_lines = ["# DMS Manager Deployment_Export", f"# Referenz: {reference}"]
    env_lines += [f"{variable.name}={variable.value}" for variable in variables]
    compose_lines = [f"# DMS Manager Deployment_Export, Referenz {reference}", "services:", f"  {compose_service}:"]
    compose_lines.append("    environment:")
    compose_lines += [f'      {variable.name}: "{variable.value}"' for variable in variables]
    return DeploymentExport(
        reference=reference,
        compose_service=compose_service,
        variables=variables,
        env_text="\n".join(env_lines) + "\n",
        compose_text="\n".join(compose_lines) + "\n",
        instructions=_instructions(compose_service),
    )


def _instructions(compose_service: str) -> list[str]:
    return [
        (
            "Vor der Anwendung: die Verwaltungsdaten sichern (Sicherung der Verwaltungsdaten) und, soweit "
            "vorhanden, ein verifiziertes DMS_Backup erstellen."
        ),
        "Vor der Anwendung: die bisherige Compose- und Env-Datei an einen sicheren Ort kopieren.",
        f"Die Variablen in die Deployment_Konfiguration des Dienstes {compose_service} übernehmen, nicht mehr.",
        "Den Container kontrolliert neu erstellen; die Maildienste sind währenddessen unterbrochen.",
        (
            "Danach in der Management_App den Abgleich ausführen: die Änderung gilt erst nach bestätigter "
            "Running_Configuration als angewendet."
        ),
        "Rückweg: die gesicherte Compose- und Env-Datei wiederherstellen und den Container neu erstellen.",
    ]


def _definition(registry: SettingsRegistry, key: str) -> SettingDefinition:
    try:
        definition, _ = registry.lookup(key)
    except UnknownSettingError as error:
        message = f"{key} ist nicht in der Settings_Registry geführt"
        raise DeploymentExportError(message) from error
    return definition


def _require_explicit_services(settings: Mapping[str, SettingScalar], registry: SettingsRegistry) -> None:
    missing = [
        definition.key
        for definition in registry.definitions
        if definition.key.startswith(SERVICE_PREFIX)
        and definition.apply_class is ApplyClass.CONTAINER_RECREATE
        and definition.key not in settings
    ]
    if missing:
        message = f"Dienste des Funktionsprofils ohne ausdrücklichen Wert: {', '.join(missing)}"
        raise DeploymentExportError(message)
