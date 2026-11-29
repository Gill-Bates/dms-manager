#!/usr/bin/env python3
#
# app/adapters/capability_matrix.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Loader and comparison for the Capability_Matrix (Requirement 13.2 to 13.5).

The matrix only records what the integration gate proved. A version that is not listed counts as not
supported, whatever its number looks like, and a version that was not confirmed at runtime keeps all
write operations locked.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.capabilities import Capability
from app.settings.registry import ApplyClass

MATRIX_RELATIVE_PATH = Path("integration") / "capability-matrix.json"
CONTRACTS_DIR_ENV = "DMS_MANAGER_CONTRACTS_DIR"
DEFAULT_CONTRACTS_DIR = Path(__file__).resolve().parents[2] / ".agents" / "contracts"


class Evidence(StrEnum):
    PROVEN = "nachgewiesen"
    UNVERIFIED = "nicht verifiziert"
    NOT_FEASIBLE = "nicht realisierbar"


class VersionDetection(StrEnum):
    UNCONFIRMED = "unbestaetigt"
    CONFIRMED = "bestaetigt"


class WriteAccess(StrEnum):
    LOCKED = "gesperrt"
    RELEASED = "freigegeben"


class CompatibilityStatus(StrEnum):
    """Result of the comparison between a detected version and the matrix (Requirement 13.2, 13.4, 13.5)."""

    SUPPORTED = "unterstützt"
    RESTRICTED = "eingeschränkt unterstützt"
    UNSUPPORTED = "nicht unterstützt"
    VERSION_UNKNOWN = "DMS-Version unbekannt"


class FunctionSupport(StrEnum):
    SUPPORTED = "unterstützt"
    RESTRICTED = "eingeschränkt unterstützt"
    UNSUPPORTED = "nicht unterstützt"
    UNVERIFIED = "nicht verifiziert"


class MatrixModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Variable(MatrixModel):
    name: str
    default: str | None = None
    verification: Evidence
    source: str


class MatrixVersion(MatrixModel):
    version: str = Field(min_length=1)
    binding: str


class FunctionEntry(MatrixModel):
    id: Capability
    function: str
    operations: list[str]
    backend_interface: str
    apply_class: ApplyClass
    variables: list[Variable]
    tested_versions: list[str]
    evidence: Evidence
    scope: str | None = None
    unverified_parts: list[str]
    restrictions: list[str]
    gate_operations: list[str]

    @model_validator(mode="after")
    def _evidence_needs_versions(self) -> FunctionEntry:
        if self.evidence is Evidence.PROVEN and not self.tested_versions:
            raise ValueError(_PROVEN_WITHOUT_VERSION)
        if self.evidence is not Evidence.PROVEN and self.tested_versions:
            raise ValueError(_VERSION_WITHOUT_PROOF)
        return self


_PROVEN_WITHOUT_VERSION = "a proven function names the DMS versions it was tested with"
_VERSION_WITHOUT_PROOF = "only a proven function lists tested versions"
_INCOMPLETE = "the matrix lists every capability exactly once"


class StateEntry(MatrixModel):
    state: str
    reason: str


class CapabilityMatrix(MatrixModel):
    schema_version: int
    title: str
    description: str
    version_detection: StateEntry
    write_access: StateEntry
    tested_versions: list[MatrixVersion]
    functions: list[FunctionEntry]

    @model_validator(mode="after")
    def _complete(self) -> CapabilityMatrix:
        if sorted(entry.id for entry in self.functions) != sorted(Capability):
            raise ValueError(_INCOMPLETE)
        return self


class CompatibilityResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: CompatibilityStatus
    writes_enabled: bool
    reason: str
    functions: dict[Capability, FunctionSupport]


def contracts_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Directory of the contract artifacts; the environment may point to a copy shipped with the image."""
    override = (os.environ if environ is None else environ).get(CONTRACTS_DIR_ENV)
    return Path(override) if override else DEFAULT_CONTRACTS_DIR


def load_matrix(path: Path | None = None, environ: Mapping[str, str] | None = None) -> CapabilityMatrix:
    """Load and validate the Capability_Matrix; ``environ`` replaces os.environ for the directory lookup."""
    source = path or contracts_dir(environ) / MATRIX_RELATIVE_PATH
    data: Any = json.loads(source.read_text(encoding="utf-8"))
    return CapabilityMatrix.model_validate(data)


def function_support(entry: FunctionEntry, version: str) -> FunctionSupport:
    """Support of one function for one version listed in the matrix."""
    if entry.evidence is Evidence.NOT_FEASIBLE:
        return FunctionSupport.UNSUPPORTED
    if entry.evidence is Evidence.UNVERIFIED or version not in entry.tested_versions:
        return FunctionSupport.UNVERIFIED
    if entry.restrictions or entry.unverified_parts:
        return FunctionSupport.RESTRICTED
    return FunctionSupport.SUPPORTED


def evaluate(matrix: CapabilityMatrix, detected_version: str | None) -> CompatibilityResult:
    """Compare a runtime-confirmed DMS version with the matrix.

    ``detected_version`` is None when the version could not be confirmed; the match is exact on purpose.
    """
    functions_unknown = dict.fromkeys(Capability, FunctionSupport.UNVERIFIED)
    if not detected_version:
        return CompatibilityResult(
            status=CompatibilityStatus.VERSION_UNKNOWN,
            writes_enabled=False,
            reason=matrix.version_detection.reason,
            functions=functions_unknown,
        )
    if detected_version not in {tested.version for tested in matrix.tested_versions}:
        return CompatibilityResult(
            status=CompatibilityStatus.UNSUPPORTED,
            writes_enabled=False,
            reason=f"version {detected_version} is not listed in the Capability_Matrix",
            functions=functions_unknown,
        )
    functions = {entry.id: function_support(entry, detected_version) for entry in matrix.functions}
    status = (
        CompatibilityStatus.SUPPORTED
        if all(support is FunctionSupport.SUPPORTED for support in functions.values())
        else CompatibilityStatus.RESTRICTED
    )
    released = (
        matrix.write_access.state == WriteAccess.RELEASED
        and matrix.version_detection.state == VersionDetection.CONFIRMED
    )
    return CompatibilityResult(
        status=status,
        writes_enabled=released,
        reason="" if released else matrix.write_access.reason,
        functions=functions,
    )
