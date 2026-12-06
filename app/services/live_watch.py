#!/usr/bin/env python3
#
# app/services/live_watch.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Server-side change watcher: DMS has no push channel, so the manager observes it once and pushes hints over SSE."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

WATCH_SECONDS = 10.0


async def run_live_watch(
    observe: Callable[[], tuple[str, ...]],
    emit: Callable[..., None],
    stop: asyncio.Event,
    interval: float = WATCH_SECONDS,
) -> None:
    """Observe every ``interval`` seconds and emit the events ``observe`` names."""
    source = getattr(observe, "__qualname__", "observe")
    logger.debug("live watch start source=%s interval=%ss", source, interval)
    while not stop.is_set():
        try:
            names = await asyncio.to_thread(observe)
        except Exception:
            logger.exception("the live observation failed")
            names = ()
        if names:
            logger.debug("live watch change source=%s names=%s", source, ",".join(names))
            emit(*names)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
    logger.debug("live watch stop source=%s", source)
