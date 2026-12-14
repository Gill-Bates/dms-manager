#!/usr/bin/env python3
#
# app/services/service_condition.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The one rule that turns a service check into a condition, including when a check is too old to count."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum

from app.adapters.contract import ServiceObservation, ServiceState

# A check result older than this is no current proof (cache TTL 10 s + a 15 s SMTP check + one slow refresh).
SERVICE_STATUS_MAX_AGE = timedelta(seconds=120)
ACTIVE_STATE = "active"


class ServiceCondition(StrEnum):
    ACTIVE = "active"
    FAILED = "failed"
    DISABLED = "disabled"
    NOT_OBSERVABLE = "not_observable"
    UNKNOWN = "unknown"


def service_condition(item: ServiceState, now: datetime, *, force_stale: bool = False) -> tuple[ServiceCondition, bool]:
    """The condition of one service and whether it rests on an outdated check (then it is only ``unknown``)."""
    observation = item.observation
    if observation is ServiceObservation.DISABLED:
        return ServiceCondition.DISABLED, False
    if observation is ServiceObservation.NOT_OBSERVABLE:
        return ServiceCondition.NOT_OBSERVABLE, False
    if observation is not ServiceObservation.CHECKED:
        return ServiceCondition.UNKNOWN, False
    if force_stale or item.checked_at is None or now - item.checked_at > SERVICE_STATUS_MAX_AGE:
        return ServiceCondition.UNKNOWN, True
    return (ServiceCondition.ACTIVE if item.state == ACTIVE_STATE else ServiceCondition.FAILED), False
