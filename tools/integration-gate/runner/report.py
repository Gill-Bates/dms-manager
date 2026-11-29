#!/usr/bin/env python3
#
# tools/integration-gate/runner/report.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Result schema of the integration gate."""

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from enum import StrEnum

SCHEMA_VERSION = 1
MAX_MESSAGE_LENGTH = 500

_SECRET_PATTERNS = (
    (re.compile(r"\{[A-Z0-9-]+\}\S+"), "[redacted]"),
    (re.compile(r"\$[0-9a-z]{1,2}\$\S+"), "[redacted]"),
    (re.compile(r"(?i)\b(pass(?:word|wd)?|secret|token)\b(\s*[=:]\s*)\S+"), r"\1\2[redacted]"),
)


class Status(StrEnum):
    SUCCEEDED = "erfolgreich"
    FAILED = "fehlgeschlagen"
    UNSUPPORTED = "nicht unterstützt"
    TIMEOUT = "Zeitüberschreitung"


class Evidence(StrEnum):
    PROVEN = "nachgewiesen"
    UNVERIFIED = "nicht verifiziert"
    INFEASIBLE = "nicht realisierbar"


@dataclass(frozen=True, kw_only=True)
class OperationResult:
    """Result of one operation or variant.

    Raises:
        ValueError: "nachgewiesen" without success and a runner observation, or
            "nicht realisierbar" without a cause.
    """

    operation: str
    name: str
    central: bool
    variant: str | None
    status: Status
    evidence: Evidence
    duration_seconds: float
    error: str | None
    cause: str | None
    interface: str
    observations: tuple[str, ...]
    permissions: str
    security_boundaries: str
    apply_behavior: str
    compatible_dms_versions: tuple[str, ...]
    limitations: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.evidence is Evidence.PROVEN and (
            self.status is not Status.SUCCEEDED or not any(text.strip() for text in self.observations)
        ):
            raise UnprovenSuccessError
        if self.evidence is Evidence.INFEASIBLE and not self.cause:
            raise MissingCauseError


class UnprovenSuccessError(ValueError):
    def __init__(self) -> None:
        super().__init__("proof needs success and an observation from the runner")


class MissingCauseError(ValueError):
    def __init__(self) -> None:
        super().__init__("an infeasible integration needs a cause")


def sanitize(message: str, secrets: Iterable[str] = ()) -> str:
    """Redact registered secrets and hash or password shapes, one bounded line."""
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        message = message.replace(secret, "[redacted]")
    for pattern, replacement in _SECRET_PATTERNS:
        message = pattern.sub(replacement, message)
    message = " ".join("".join(c if c.isprintable() else " " for c in message).split())
    return message[:MAX_MESSAGE_LENGTH]


def build_report(dms_version: str, results: Iterable[OperationResult]) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "requested_dms_version": dms_version,
        "results": [asdict(result) for result in results],
    }
