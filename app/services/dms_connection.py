#!/usr/bin/env python3
#
# app/services/dms_connection.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Observes the DMS connection for one request: the adapter, its cached version lock and the cached snapshot.
Nothing here asks DMS: the version lock is a background result and the snapshot is the last background reading.
"""

from __future__ import annotations

from app.adapters.base import DmsAdapter
from app.adapters.incompatible import IncompatibleDmsAdapter
from app.services.actual_snapshot import ActualSnapshotStore
from app.services.readiness import DmsConnection, ReadinessFacts, connection


def connection_facts(
    adapter: DmsAdapter, snapshot: ActualSnapshotStore, *, setup_offered: bool | None
) -> ReadinessFacts:
    """A simulated adapter stands for a connected DMS so tests can stage; a real one needs a full reading."""
    if adapter.simulated:
        return ReadinessFacts(
            setup_offered=setup_offered,
            adapter_selected=True,
            dms_pending=False,
            dms_reachable=True,
            version_confirmed=True,
        )
    explain = getattr(adapter, "version_lock_reason", None)
    lock_state = getattr(adapter, "version_lock_state", None)
    current = snapshot.current()
    # An incomplete reading where some reads succeeded is a partial answer, not a DMS that is down.
    partial = (
        current is not None and not current.state.complete and any(read.latest_ok for read in current.reads.values())
    )
    selected = not isinstance(adapter, IncompatibleDmsAdapter)
    return ReadinessFacts(
        setup_offered=setup_offered,
        adapter_selected=selected,
        adapter_detail="" if selected or explain is None else explain() or "",
        dms_pending=current is None,
        dms_reachable=None if current is None else current.state.complete,
        version_confirmed=None if explain is None else explain() is None,
        version_lock=None if lock_state is None else lock_state(),
        dms_partial=partial,
    )


def observe_connection(
    adapter: DmsAdapter, snapshot: ActualSnapshotStore, *, setup_offered: bool | None = None
) -> DmsConnection:
    return connection(connection_facts(adapter, snapshot, setup_offered=setup_offered))
