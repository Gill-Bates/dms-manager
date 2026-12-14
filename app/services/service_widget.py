#!/usr/bin/env python3
#
# app/services/service_widget.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Services widget of the dashboard: only services that need attention, read like System → Services."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.adapters.contract import ServiceObservation, ServiceRole, ServiceState
from app.services.dms_views import ServiceRuntime

# Problems list core services first, then the monitored one, then the rest.
_ROLE_ORDER = {ServiceRole.CORE: 0, ServiceRole.MONITORED: 1, ServiceRole.OTHER: 2}
SERVICE_DISPLAY = {"smtp": "SMTP (25)", "submission": "Submission (587)", "imap": "IMAPS (993)", "rspamd": "Rspamd"}
REASON_NO_ANSWER = "The service check gave no answer."


@dataclass(frozen=True)
class WidgetProblem:
    service: str
    display: str
    # A status vocabulary key: inactive or unknown.
    badge: str
    reason: str


@dataclass(frozen=True)
class ServiceWidget:
    """``problems`` is empty for a healthy mail server; ``readable`` is False when no check result exists."""

    problems: tuple[WidgetProblem, ...]
    checked: int
    not_observable: int
    disabled: int
    readable: bool = True
    reason: str = ""

    @property
    def healthy(self) -> bool:
        """Every checked service is active; a read without any checked service claims nothing."""
        return self.readable and not self.problems and self.checked > 0

    @property
    def caption(self) -> str:
        parts = [f"{self.checked} checked"]
        if self.not_observable:
            parts.append(f"{self.not_observable} not observable")
        if self.disabled:
            parts.append(f"{self.disabled} disabled")
        return " · ".join(parts)


def build_service_widget(states: Sequence[ServiceState], runtime: ServiceRuntime) -> ServiceWidget:
    """Classify each service by the row System → Services shows for it (stale checks are already unknown there)."""
    if not runtime.rows:
        return ServiceWidget((), 0, 0, 0, readable=False, reason=runtime.reason or REASON_NO_ANSWER)
    problems: list[tuple[int, str, WidgetProblem]] = []
    checked = not_observable = disabled = 0
    for item in states:
        if item.observation is ServiceObservation.DISABLED:
            disabled += 1
            continue
        if item.observation is ServiceObservation.NOT_OBSERVABLE:
            not_observable += 1
            continue
        row = runtime.row(item.service)
        checked += item.observation is ServiceObservation.CHECKED
        if row.badge == "active":
            continue
        # A first check that never settled is Unknown here, like on the Services page after its limit.
        badge = "inactive" if row.badge == "inactive" else "unknown"
        reason = row.cause or (item.detail or "The service is not running.")
        display = SERVICE_DISPLAY.get(item.service, item.service)
        problems.append((_ROLE_ORDER[item.role], item.service, WidgetProblem(item.service, display, badge, reason)))
    ordered = tuple(problem for _, _, problem in sorted(problems, key=lambda entry: entry[:2]))
    return ServiceWidget(ordered, checked, not_observable, disabled)
