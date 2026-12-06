#!/usr/bin/env python3
#
# app/web/views/ip_enrichment.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Authenticated batch lookups for IP literals shown by the web interface."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.middleware.route_limit import RATE_LIMIT_DEFAULT, rate_limit
from app.services.ip_enrichment import IpEnrichment
from app.web.support import Ctx

router = APIRouter()


class LookupRequest(BaseModel):
    ips: list[str] = Field(min_length=1, max_length=100)


@router.post("/ip-enrichment", dependencies=[Depends(rate_limit(RATE_LIMIT_DEFAULT))])
def lookup_ips(ctx: Ctx, payload: LookupRequest) -> dict[str, Any]:
    enrichment: IpEnrichment = ctx.request.app.state.ip_enrichment
    return {"data": enrichment.lookup_many(payload.ips)}
