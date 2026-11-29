#!/usr/bin/env python3
#
# tests/services/test_dashboard_layout.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Tile registry, tile states and Dashboard_Layout: validation, fallback to the Standard_Layout, persistence."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.adapters.capability_matrix import Evidence, load_matrix
from app.db.sqlite.repositories import AuditLogRepository, DashboardLayoutRepository, UserRepository
from app.schemas.capabilities import Capability
from app.services.dashboard_layout import (
    ACTION_RESET,
    ACTION_SAVE,
    DashboardLayoutService,
    LayoutInvalidError,
    resolve_layout,
    validate_layout,
)
from app.services.ports import AuditWriteError
from app.services.tiles import (
    GRID_COLUMNS,
    LAYOUT_VERSION,
    MAX_TILE_HEIGHT,
    TILE_IDS,
    TILES,
    TileState,
    default_layout,
    evidence_from_matrix,
    tile_statuses,
)
from tests.services.doubles import ADMIN, DatabaseAudit, FailingAudit, fresh_database

DEFAULT_JSON = [asdict(placement) for placement in default_layout()]
EXAMPLES = 300


def test_registry_has_the_tiles_and_a_non_overlapping_default_layout_on_the_grid():
    assert TILE_IDS == (
        "mailboxes",
        "queue",
        "spam-rate",
        "dms-status",
        "traffic-24h",
        "pending-changes",
        "drift",
        "quota-usage",
    )
    placements = validate_layout(LAYOUT_VERSION, DEFAULT_JSON)
    assert placements == default_layout()
    assert all(placement.x + placement.w <= GRID_COLUMNS for placement in placements)


def test_a_valid_custom_layout_is_kept_and_hidden_tiles_take_no_space():
    layout = copy.deepcopy(DEFAULT_JSON)
    layout[1]["hidden"] = True
    layout[0].update(w=6)
    resolved = resolve_layout(LAYOUT_VERSION, layout)
    assert not resolved.is_default
    assert resolved.placements[1].hidden


def mutations():
    def foreign_id(layout):
        layout[0]["id"] = "does-not-exist"

    def duplicate(layout):
        layout[1]["id"] = layout[0]["id"]

    def missing_tile(layout):
        layout.pop()

    def negative(layout):
        layout[0]["x"] = -1

    def overflow(layout):
        layout[0].update(x=10, w=4)

    def too_tall(layout):
        layout[0]["h"] = MAX_TILE_HEIGHT + 1

    def zero_width(layout):
        layout[0]["w"] = 0

    def overlap(layout):
        layout[1].update(x=layout[0]["x"], y=layout[0]["y"])

    def wrong_type(layout):
        layout[0]["w"] = "3"

    def boolean_as_number(layout):
        layout[0]["x"] = True

    def float_position(layout):
        layout[0]["y"] = 0.5

    def extra_field(layout):
        layout[0]["color"] = "red"

    def hidden_not_bool(layout):
        layout[0]["hidden"] = 1

    def not_an_object(layout):
        layout[0] = "queue"

    return [
        foreign_id,
        duplicate,
        missing_tile,
        negative,
        overflow,
        too_tall,
        zero_width,
        overlap,
        wrong_type,
        boolean_as_number,
        float_position,
        extra_field,
        hidden_not_bool,
        not_an_object,
    ]


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8),
    lambda children: st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=6), children, max_size=4),
    max_leaves=12,
)


@settings(max_examples=EXAMPLES, deadline=None)
@given(version=json_values, layout=json_values)
def test_property_arbitrary_json_never_raises_and_resolves_to_a_valid_or_the_default_layout(version, layout):
    resolved = resolve_layout(version, layout)
    if resolved.is_default:
        assert resolved.placements == default_layout()
    else:
        assert resolved.placements == validate_layout(version, layout)


@settings(max_examples=EXAMPLES, deadline=None)
@given(mutation=st.sampled_from(mutations()), version=st.sampled_from([LAYOUT_VERSION, 2, 0, "1", None, True]))
def test_property_mutated_layouts_and_foreign_versions_fall_back_to_the_standard_layout(mutation, version):
    layout = copy.deepcopy(DEFAULT_JSON)
    mutation(layout)
    resolved = resolve_layout(version, layout)
    assert resolved.is_default
    assert resolved.placements == default_layout()
    with pytest.raises(LayoutInvalidError):
        validate_layout(version, layout)


@settings(max_examples=EXAMPLES, deadline=None)
@given(
    data=st.data(),
    hidden=st.lists(st.booleans(), min_size=len(TILES), max_size=len(TILES)),
)
def test_property_valid_layouts_stack_in_any_order_and_survive_resolution(data, hidden):
    order = data.draw(st.permutations(TILE_IDS))
    layout = [
        {"id": tile_id, "x": 0, "y": row * MAX_TILE_HEIGHT, "w": GRID_COLUMNS, "h": MAX_TILE_HEIGHT, "hidden": flag}
        for row, (tile_id, flag) in enumerate(zip(order, hidden, strict=True))
    ]
    resolved = resolve_layout(LAYOUT_VERSION, layout)
    assert not resolved.is_default
    assert [placement.id for placement in resolved.placements] == list(order)


@pytest.fixture
def stack():
    database = fresh_database()
    user_id = UserRepository(database).create("operator", "$6$seed$hash", "admin")
    return database, user_id, DashboardLayoutService(database, DatabaseAudit(database))


def actions(database):
    return [event["action"] for event in AuditLogRepository(database).query()]


def test_without_a_stored_layout_the_standard_layout_applies(stack):
    _, user_id, service = stack
    assert service.load(user_id).is_default


def test_save_stores_the_layout_and_audits_it_in_the_same_transaction(stack):
    database, user_id, service = stack
    layout = copy.deepcopy(DEFAULT_JSON)
    layout[0]["hidden"] = True
    service.save(ADMIN, user_id, LAYOUT_VERSION, layout)
    assert not service.load(user_id).is_default
    assert service.load(user_id).placements[0].hidden
    assert actions(database) == [ACTION_SAVE]


def test_an_invalid_layout_is_rejected_without_a_write_or_an_audit_entry(stack):
    database, user_id, service = stack
    layout = copy.deepcopy(DEFAULT_JSON)
    layout[0]["id"] = "unknown"
    with pytest.raises(LayoutInvalidError):
        service.save(ADMIN, user_id, LAYOUT_VERSION, layout)
    assert DashboardLayoutRepository(database).get(user_id) is None
    assert actions(database) == []


def test_reset_deletes_the_entry_and_is_audited(stack):
    database, user_id, service = stack
    service.save(ADMIN, user_id, LAYOUT_VERSION, DEFAULT_JSON)
    service.reset(ADMIN, user_id)
    assert DashboardLayoutRepository(database).get(user_id) is None
    assert service.load(user_id).is_default
    assert actions(database) == [ACTION_SAVE, ACTION_RESET]


def test_an_audit_failure_rolls_the_change_back(stack):
    database, user_id, _ = stack
    failing = DashboardLayoutService(database, FailingAudit())
    with pytest.raises(AuditWriteError):
        failing.save(ADMIN, user_id, LAYOUT_VERSION, DEFAULT_JSON)
    assert DashboardLayoutRepository(database).get(user_id) is None
    DashboardLayoutService(database, DatabaseAudit(database)).save(ADMIN, user_id, LAYOUT_VERSION, DEFAULT_JSON)
    with pytest.raises(AuditWriteError):
        failing.reset(ADMIN, user_id)
    assert DashboardLayoutRepository(database).get(user_id) is not None


def test_a_stored_layout_that_is_corrupt_falls_back_without_an_error(stack):
    database, user_id, service = stack
    database.execute(
        "INSERT INTO dashboard_layouts (user_id, version, layout_json, updated_at) VALUES (?, ?, ?, ?)",
        (user_id, LAYOUT_VERSION, "{not json", "2026-01-01T00:00:00+00:00"),
    )
    assert service.load(user_id).is_default
    database.execute("UPDATE dashboard_layouts SET layout_json = ?, version = 9", (json.dumps(DEFAULT_JSON),))
    assert service.load(user_id).is_default


def matrix_evidence():
    return evidence_from_matrix(load_matrix())


def test_tiles_without_proof_deliver_no_value_and_dms_status_is_unknown():
    evidence = dict.fromkeys(Capability, Evidence.UNVERIFIED)
    statuses = tile_statuses(evidence)
    for tile_id in ("mailboxes", "queue", "spam-rate", "traffic-24h"):
        assert statuses[tile_id].state is TileState.UNAVAILABLE
        assert not statuses[tile_id].value_allowed
        assert statuses[tile_id].reason
    assert statuses["dms-status"].state is TileState.UNKNOWN
    assert not statuses["dms-status"].value_allowed
    assert statuses["pending-changes"].state is TileState.AVAILABLE
    assert statuses["drift"].state is TileState.AVAILABLE


def test_a_time_series_tile_is_not_available_while_the_sampler_has_no_real_source():
    evidence = dict.fromkeys(Capability, Evidence.PROVEN)
    statuses = tile_statuses(evidence)
    assert statuses["queue"].state is TileState.AVAILABLE
    assert statuses["spam-rate"].state is TileState.UNAVAILABLE
    assert tile_statuses(evidence, live_sampling=True)["spam-rate"].state is TileState.AVAILABLE


def test_proven_means_available_and_a_simulated_adapter_marks_tiles_simulated():
    evidence = dict.fromkeys(Capability, Evidence.NOT_FEASIBLE)
    evidence[Capability.MAIL_QUEUE] = Evidence.PROVEN
    statuses = tile_statuses(evidence)
    assert statuses["queue"].state is TileState.AVAILABLE
    assert statuses["mailboxes"].state is TileState.UNAVAILABLE
    simulated = tile_statuses(evidence, simulated=True)
    assert simulated["spam-rate"].state is TileState.SIMULATED
    assert simulated["spam-rate"].value_allowed
    assert simulated["pending-changes"].state is TileState.AVAILABLE


def test_the_real_capability_matrix_does_not_make_the_rspamd_tiles_available_nor_call_the_access_read_only():
    statuses = tile_statuses(matrix_evidence())
    assert statuses["spam-rate"].state is not TileState.AVAILABLE
    texts = " ".join(f"{tile.source} {statuses[tile.id].reason}" for tile in TILES).lower()
    assert "read-only" not in texts
    assert "lesend" not in texts
