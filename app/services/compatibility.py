#!/usr/bin/env python3
#
# app/services/compatibility.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Compatibility check for a target DMS version and diagnostic data of failed operations (Requirement 29.2, 29.3, 29.7).

The check only states what the Capability_Matrix and the registered adapters prove. A version that the
matrix does not list is not supported, whatever its number looks like, and no statement about a state
migration is made without a documented rule.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.adapters.base import OperationResult, sanitize_message
from app.adapters.capability_matrix import (
    CapabilityMatrix,
    CompatibilityStatus,
    Evidence,
    FunctionSupport,
    evaluate,
)
from app.adapters.contract import OperationStatus
from app.adapters.registry import ADAPTER_FACTORIES, REAL_ADAPTERS
from app.adapters.version_declaration import REVIEWED_RELEASES
from app.schemas.capabilities import Capability

UNKNOWN_VERSION = "unknown"
NOT_VERIFIED_INTERFACE = "unverified"
DEFAULT_DIAGNOSTICS_CAPACITY = 200
RSPAMD_LEARNING_TOPIC = "rspamd-learning-data"
_TOPICS = {RSPAMD_LEARNING_TOPIC: "Rspamd learning data (for example Redis to Valkey)"}


class MigrationNeed(StrEnum):
    REQUIRED = "required"
    NOT_REQUIRED = "not required"
    NOT_VERIFIED = "unverified"


class StateMigrationRule(BaseModel):
    """A documented statement about one persistent state across one version transition."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    from_version: str
    to_version: str
    need: MigrationNeed
    source: str = Field(min_length=1, description="The DMS documentation the statement is taken from")


class StateMigration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    description: str
    need: MigrationNeed
    basis: str


class AffectedFunction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    capability: Capability
    function: str
    support: FunctionSupport
    reasons: list[str]


class AdapterAssessment(BaseModel):
    """Which adapter implementations exist and whether a real one covers the target version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    implementations: list[str]
    real_adapter_for_target: bool
    note: str


class CompatibilityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target_version: str
    current_version: str
    status: CompatibilityStatus
    writes_enabled: bool
    reason: str
    adapter: AdapterAssessment
    affected_functions: list[AffectedFunction]
    state_migrations: list[StateMigration]


class DiagnosticEntry(BaseModel):
    """What the diagnostic view shows about a failed operation (Requirement 29.7)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recorded_at: datetime
    operation: str
    status: OperationStatus
    dms_version: str
    backend_interface: str
    error_code: str | None
    message: str
    simulated: bool


def default_adapter_versions() -> dict[str, frozenset[str]]:
    """DMS versions each registered implementation covers; a simulated one covers no real version."""
    covered = {name: frozenset[str]() for name in ADAPTER_FACTORIES}
    for version in REAL_ADAPTERS:
        if version in REVIEWED_RELEASES:
            covered[f"dms-{version}"] = frozenset({version})
    return covered


class CompatibilityService:
    """Checks a target DMS version and keeps the diagnostic data of failed operations."""

    def __init__(
        self,
        matrix: CapabilityMatrix,
        *,
        adapter_versions: Mapping[str, frozenset[str]] | None = None,
        migration_rules: Iterable[StateMigrationRule] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        diagnostics_capacity: int = DEFAULT_DIAGNOSTICS_CAPACITY,
    ) -> None:
        self._matrix = matrix
        self._adapter_versions = dict(adapter_versions) if adapter_versions is not None else default_adapter_versions()
        self._rules = tuple(migration_rules)
        self._clock = clock
        self._diagnostics: deque[DiagnosticEntry] = deque(maxlen=diagnostics_capacity)

    def check(self, target_version: str, current_version: str | None = None) -> CompatibilityReport:
        """Compare the target version with the matrix and the adapters (Requirement 29.2, 29.3)."""
        compatibility = evaluate(self._matrix, target_version or None)
        current = current_version or UNKNOWN_VERSION
        return CompatibilityReport(
            target_version=target_version,
            current_version=current,
            status=compatibility.status,
            writes_enabled=compatibility.writes_enabled,
            reason=compatibility.reason,
            adapter=self._assess_adapter(target_version),
            affected_functions=self._affected(compatibility.status, compatibility.functions),
            state_migrations=self._migrations(current_version, target_version),
        )

    def record_failure(self, result: OperationResult, dms_version: str | None) -> DiagnosticEntry | None:
        """Keep the diagnostic data of a failed operation; successful results are not recorded."""
        if result.status is OperationStatus.SUCCEEDED:
            return None
        entry = DiagnosticEntry(
            recorded_at=self._clock(),
            operation=result.operation,
            status=result.status,
            dms_version=dms_version or UNKNOWN_VERSION,
            backend_interface=self._backend_interface(result.operation),
            error_code=result.functional_error or result.technical_error,
            message=sanitize_message(result.message),
            simulated=result.simulated,
        )
        self._diagnostics.append(entry)
        return entry

    def diagnostics(self) -> list[DiagnosticEntry]:
        """Newest first."""
        return list(reversed(self._diagnostics))

    def _backend_interface(self, operation_name: str) -> str:
        for entry in self._matrix.functions:
            if operation_name in entry.operations:
                return entry.backend_interface
        return NOT_VERIFIED_INTERFACE

    def _assess_adapter(self, target_version: str) -> AdapterAssessment:
        real = any(target_version in versions for versions in self._adapter_versions.values())
        note = (
            "a tested adapter implementation covers the target version"
            if real
            else "no real adapter implementation exists for the target version"
        )
        return AdapterAssessment(
            implementations=sorted(self._adapter_versions), real_adapter_for_target=real, note=note
        )

    def _affected(
        self, status: CompatibilityStatus, functions: Mapping[Capability, FunctionSupport]
    ) -> list[AffectedFunction]:
        affected = []
        for entry in self._matrix.functions:
            support = functions[entry.id]
            if support is FunctionSupport.SUPPORTED:
                continue
            affected.append(
                AffectedFunction(
                    capability=entry.id,
                    function=entry.function,
                    support=support,
                    reasons=self._reasons(entry.evidence, entry.restrictions, entry.unverified_parts, status),
                )
            )
        return affected

    @staticmethod
    def _reasons(
        evidence: Evidence, restrictions: list[str], unverified_parts: list[str], status: CompatibilityStatus
    ) -> list[str]:
        reasons = []
        if status is CompatibilityStatus.UNSUPPORTED:
            reasons.append("version is not in the capability matrix")
        elif status is CompatibilityStatus.VERSION_UNKNOWN:
            reasons.append("target version missing")
        if evidence is not Evidence.PROVEN:
            reasons.append(f"evidence: {evidence.value}")
        reasons += restrictions
        reasons += [f"not verified: {part}" for part in unverified_parts]
        return reasons

    def _migrations(self, current_version: str | None, target_version: str) -> list[StateMigration]:
        assessments = []
        for topic, description in _TOPICS.items():
            rule = next(
                (
                    candidate
                    for candidate in self._rules
                    if candidate.topic == topic
                    and candidate.from_version == current_version
                    and candidate.to_version == target_version
                ),
                None,
            )
            if rule is None:
                assessments.append(
                    StateMigration(
                        topic=topic,
                        description=description,
                        need=MigrationNeed.NOT_VERIFIED,
                        basis="the DMS documentation has no verified statement for this version transition",
                    )
                )
            else:
                assessments.append(
                    StateMigration(topic=topic, description=description, need=rule.need, basis=rule.source)
                )
        return assessments
