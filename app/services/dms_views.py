#!/usr/bin/env python3
#
# app/services/dms_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read views of the DMS-backed API areas (Requirements 15.5, 16 to 22, 47.7, 47.8).

Every read goes through the DMS_Adapter. The answer carries the capability status with its reason: the
evidence of the Capability_Matrix, the availability the adapter observes and whether the adapter is
simulated. A function without a proven integration path is answered as "nicht unterstützt" with the
reason and is never replaced by invented values.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import Availability, DmsAdapter, OperationCall
from app.adapters.capability_matrix import CapabilityMatrix, Evidence
from app.adapters.contract import OperationStatus, Role
from app.auth.roles import PERMISSION_OPERATIONAL_ACTION
from app.schemas.capabilities import Capability
from app.services.ports import Actor, PermissionChecker
from app.services.staging import PERMISSION_VIEW

LOG_CATEGORIES = ("smtp", "imap", "spam", "security")
MAX_LOG_PAGE = 500
MAX_LOG_LINES = 2000
_MASK = "[maskiert]"
_SECRET_PAIR = re.compile(
    r'(?i)\b(password|passwd|pass|pwd|secret|token|sasl_passwd|api[_-]?key)("?\s*[=:]\s*)("(?:[^"\\]|\\.)*"|\S+)'
)
_CRYPT_HASH = re.compile(r"\$[0-9A-Za-z_-]+\$[^\s]+")
_AUTH_PAYLOAD = re.compile(r"(?i)\b(AUTH\s+(?:PLAIN|LOGIN)\s+|Authorization:\s*(?:Bearer|Basic)\s+)\S+")
_REASON_NO_PATH = "kein Integrationsweg nachgewiesen"


class CapabilityStatus(BaseModel):
    """Why a function is available, simulated or not supported (Requirement 15.5)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    capability: str
    evidence: str
    availability: str
    simulated: bool


class NotSupportedError(Exception):
    """The function has no proven integration path; nothing was executed (Requirement 47.8)."""

    def __init__(self, status: CapabilityStatus | None, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class DmsUnavailableError(Exception):
    """The adapter failed technically or in time; ``code`` is the contract's error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class View:
    status: CapabilityStatus
    data: Any


@dataclass(frozen=True)
class LogPage:
    category: str
    page: int
    page_size: int
    total: int
    lines: list[str]
    truncated: bool = False


def mask_secrets(line: str) -> str:
    """Remove passwords, hashes and authentication payloads from a log line (Requirement 21.5)."""
    masked = _SECRET_PAIR.sub(lambda match: f"{match.group(1)}{match.group(2)}{_masked_value(match.group(3))}", line)
    masked = _AUTH_PAYLOAD.sub(lambda match: f"{match.group(1)}{_MASK}", masked)
    return _CRYPT_HASH.sub(_MASK, masked)


def _masked_value(value: str) -> str:
    return f'"{_MASK}"' if value.startswith('"') else _MASK


class DmsViewService:
    """Reads of the Actual_State and of the capability status; the one place the API areas read DMS."""

    def __init__(
        self,
        adapter: DmsAdapter,
        matrix: CapabilityMatrix,
        permissions: PermissionChecker,
        adapter_role: Callable[[Actor], Role],
    ) -> None:
        self._adapter = adapter
        self._matrix = matrix
        self._permissions = permissions
        self._adapter_role = adapter_role
        self._evidence = {entry.id: entry.evidence for entry in matrix.functions}

    @property
    def simulated(self) -> bool:
        return bool(self._adapter.simulated)

    def capability_status(self, capability: Capability) -> CapabilityStatus:
        observed = {item.capability: item.state for item in self._adapter.detect_capabilities()}
        return CapabilityStatus(
            capability=capability.value,
            evidence=self._evidence.get(capability, Evidence.UNVERIFIED).value,
            availability=observed.get(capability, Availability.UNKNOWN).value,
            simulated=self.simulated,
        )

    def capability_statuses(self, actor: Actor) -> list[CapabilityStatus]:
        self._permissions.require(actor, PERMISSION_VIEW)
        return [self.capability_status(capability) for capability in Capability]

    def domains(self, actor: Actor) -> View:
        return self._read(actor, "list-domains", Capability.DOMAIN_LISTING)

    def mailboxes(self, actor: Actor) -> View:
        return self._read(actor, "list-mailboxes", Capability.MAILBOX_MANAGEMENT)

    def aliases(self, actor: Actor) -> View:
        return self._read(actor, "list-aliases", Capability.ALIAS_MANAGEMENT)

    def service_status(self, actor: Actor) -> View:
        return self._read(actor, "read-service-status", Capability.SERVICE_STATUS)

    def dkim_status(self, actor: Actor, domain: str) -> View:
        return self._read(actor, "read-dkim-status", Capability.DKIM_STATUS, {"domain": domain})

    def spam_statistics(self, actor: Actor) -> View:
        return self._read(actor, "read-spam-statistics", Capability.SPAM_STATISTICS)

    def quota_usage(self, actor: Actor, address: str) -> View:
        return self._read(actor, "read-quota-usage", Capability.QUOTA_USAGE, {"address": address})

    def queue(self, actor: Actor) -> View:
        return self._read(actor, "list-queue", Capability.MAIL_QUEUE)

    def train(self, actor: Actor, address: str, verdict: str) -> View:
        """Spam or ham training is an Operational_Action; without a proven channel it is refused unexecuted."""
        return self._action(actor, "train-spam", {"address": address, "verdict": verdict}, Capability.SPAM_TRAINING)

    def delete_queue_entries(self, actor: Actor, entry_ids: list[str]) -> View:
        """Deleting queue entries is an Operational_Action; without a proven channel it is refused unexecuted."""
        return self._action(actor, "delete-queue-entries", {"entry_ids": entry_ids}, Capability.MAIL_QUEUE)

    def filter_rules(self, actor: Actor) -> View:
        """No operation and no capability exists for filter rules (Requirement 19.4)."""
        self._permissions.require(actor, PERMISSION_VIEW)
        raise NotSupportedError(None, f"Filterregeln: {_REASON_NO_PATH}")

    def logs(
        self, actor: Actor, category: str, *, page: int = 1, page_size: int = 100, contains: str | None = None
    ) -> LogPage:
        """Masked, filtered and paged log lines of one category; at most 500 lines per page (Requirement 21.3)."""
        if category not in LOG_CATEGORIES:
            message = f"unknown log category: {category}"
            raise ValueError(message)
        if page < 1 or not 1 <= page_size <= MAX_LOG_PAGE:
            message = f"page must be at least 1 and page_size between 1 and {MAX_LOG_PAGE}"
            raise ValueError(message)
        view = self._read(actor, "read-logs", Capability.LOG_ACCESS, {"category": category, "max_lines": MAX_LOG_LINES})
        truncated = len(view.data.lines) >= MAX_LOG_LINES
        lines = [mask_secrets(line) for line in view.data.lines]
        if contains:
            needle = contains.casefold()
            lines = [line for line in lines if needle in line.casefold()]
        start = (page - 1) * page_size
        return LogPage(category, page, page_size, len(lines), lines[start : start + page_size], truncated)

    def logs_status(self, actor: Actor) -> CapabilityStatus:
        self._permissions.require(actor, PERMISSION_VIEW)
        return self.capability_status(Capability.LOG_ACCESS)

    def _action(self, actor: Actor, name: str, parameters: dict[str, Any], capability: Capability) -> View:
        self._permissions.require(actor, PERMISSION_OPERATIONAL_ACTION)
        result = self._adapter.run_operation(
            OperationCall(operation=name, parameters=parameters, role=self._adapter_role(actor))
        )
        status = self.capability_status(capability)
        if result.status is OperationStatus.UNSUPPORTED:
            raise NotSupportedError(status, result.message or _REASON_NO_PATH)
        if result.status is OperationStatus.SUCCEEDED:
            return View(status, result.data)
        raise DmsUnavailableError(result.technical_error or "unexpected_response", result.message)

    def _read(self, actor: Actor, name: str, capability: Capability, parameters: dict[str, Any] | None = None) -> View:
        self._permissions.require(actor, PERMISSION_VIEW)
        result = self._adapter.run_operation(
            OperationCall(operation=name, parameters=parameters or {}, role=self._adapter_role(actor))
        )
        status = self.capability_status(capability)
        if result.status is OperationStatus.UNSUPPORTED:
            raise NotSupportedError(status, result.message or _REASON_NO_PATH)
        if result.status is not OperationStatus.SUCCEEDED:
            raise DmsUnavailableError(
                result.technical_error or result.functional_error or "unexpected_response", result.message
            )
        return View(status, result.data)
