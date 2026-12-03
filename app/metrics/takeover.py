#!/usr/bin/env python3
#
# app/metrics/takeover.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Idempotent takeover of the SQLite ``metric_samples`` rows into the metric store (ADR-003).
The marker file records how many rows were imported and how many were skipped as malformed. Only a run without
a skipped row marks the takeover complete; an incomplete one is repeated at the next start and never overwrites
a point the store already holds.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from app.db.sqlite.connection import Database
from app.metrics.tsdb import IMPORTED_MARKER, SERIES_STEMS, TIER_RAW, InvalidPointError, MetricStore, Point, encode

logger = logging.getLogger(__name__)
EPOCH = datetime.fromtimestamp(0, UTC)
FAR = datetime.max.replace(tzinfo=UTC)


def takeover_state(store: MetricStore) -> dict[str, object] | None:
    """The recorded result of the last run (imported, skipped, complete), or None before the first run."""
    marker = store.directory / IMPORTED_MARKER
    try:
        state = json.loads(marker.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return state if isinstance(state, dict) and "complete" in state else None


def import_metric_samples(database: Database, store: MetricStore) -> int:
    """Copy the rows not yet in the store and return how many were written.
    Rows of a metric outside the registry are ignored by design; a malformed row is skipped and counted, which
    keeps the takeover incomplete so that the next start repeats it. An existing store point always wins.
    """
    state = takeover_state(store)
    if state is not None and state["complete"] is True:
        return 0
    present = {metric: {p.ts for p in store.query(metric, TIER_RAW, EPOCH, FAR)} for metric in SERIES_STEMS}
    copied = skipped = 0
    batches: dict[str, list[Point]] = {}
    for row in database.query_all("SELECT * FROM metric_samples ORDER BY bucket_ts"):
        if row["metric"] not in SERIES_STEMS:
            continue
        try:
            moment = datetime.fromisoformat(row["bucket_ts"]).astimezone(UTC)
            if moment in present[row["metric"]]:
                continue
            point = Point(
                moment,
                None if row["gap"] else row["value"],
                row["source"],
                row["gap_reason"] if row["gap"] else None,
                row["raw_counter"],
            )
            encode(point)
        except InvalidPointError, ValueError, TypeError:
            skipped += 1
            continue
        batches.setdefault(row["metric"], []).append(point)
    for metric, points in batches.items():
        store.append_points(metric, TIER_RAW, points)
        copied += len(points)
    if skipped:
        logger.warning("metric takeover skipped %d malformed row(s); it stays incomplete and runs again", skipped)
    previous = int(state["imported"]) if state is not None and isinstance(state.get("imported"), int) else 0
    marker = store.directory / IMPORTED_MARKER
    marker.write_text(
        json.dumps(
            {
                "complete": skipped == 0,
                "imported": previous + copied,
                "skipped": skipped,
                "finished_at": datetime.now(UTC).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    marker.chmod(0o600)
    return copied
