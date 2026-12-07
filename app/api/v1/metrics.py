#!/usr/bin/env python3
#
# app/api/v1/metrics.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Time series for the dashboard charts (Requirements 51.8, 51.9, 51.11).

A bucket without any valid point has ``value`` null and ``gap`` true, never zero. A partly covered bucket has
``value`` null, ``gap`` false and its sum in ``partial``; only a complete bucket has a ``value``. The answer says
whether the data is simulated; without a proven capability it is "unavailable" and has no point.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from app.api.v1.deps import ActorDep, ServicesDep, mark_simulated
from app.services.metrics import RANGE_24H

router = APIRouter(prefix="/metrics", tags=["monitoring"], dependencies=[Depends(mark_simulated)])


class Coverage(BaseModel):
    valid: int
    expected: int


class TimeseriesPoint(BaseModel):
    ts: str
    value: int | None
    gap: bool
    partial: int | None
    mixed: bool = False
    coverage: Coverage


class TimeseriesResponse(BaseModel):
    metric: str
    range: str
    bucket: str
    interval_seconds: int
    sources: list[str]
    simulated: bool
    state: str
    reason: str
    pending: bool = False
    points: list[TimeseriesPoint]


@router.get("/timeseries", summary="Time series of one metric")
def timeseries(
    services: ServicesDep,
    actor: ActorDep,
    metric: Annotated[
        str, Query(max_length=64, description="mail.inbound, mail.outbound, spam.scanned or spam.rejected_or_junk")
    ],
    range_: Annotated[str, Query(alias="range", max_length=8)] = RANGE_24H,
) -> TimeseriesResponse:
    """Buckets of the chosen range (24h to 1y); an incomplete bucket has a null value, an empty one is a gap."""
    return TimeseriesResponse.model_validate(services.timeseries.query(actor, metric, range_))
