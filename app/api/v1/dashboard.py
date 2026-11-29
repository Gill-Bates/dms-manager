#!/usr/bin/env python3
#
# app/api/v1/dashboard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""State and value of the dashboard tiles (Requirements 50.11, 50.12, 51.8)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.v1.deps import ActorDep, ServicesDep, mark_simulated
from app.api.v1.models import TileList, TileResponse

router = APIRouter(prefix="/dashboard", tags=["monitoring"], dependencies=[Depends(mark_simulated)])


@router.get("/tiles", summary="State and value of every tile")
def tiles(services: ServicesDep, actor: ActorDep) -> TileList:
    """A tile without a proven backend interface is "nicht verfügbar" and has no value."""
    return TileList(
        items=[
            TileResponse(
                id=tile.id,
                title=tile.title,
                kind=tile.kind.value,
                source=tile.source,
                state=tile.state.value,
                reason=tile.reason,
                simulated=tile.simulated,
                value=tile.value,
            )
            for tile in services.dashboard.tiles(actor)
        ]
    )
