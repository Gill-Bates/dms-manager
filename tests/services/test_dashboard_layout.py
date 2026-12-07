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
    migrate_v1_layout,
    resolve_layout,
    validate_layout,
)
from app.services.ports import AuditWriteError
from app.services.tiles import (
    GRID_COLUMNS,
    HERO_IDS,
    LAYOUT_IDS,
    LAYOUT_VERSION,
    MAX_TILE_HEIGHT,
    OPTIONAL_TILE_IDS,
    TILE_IDS,
    TILES,
    TileState,
    default_layout,
    evidence_from_matrix,
    tile_statuses,
)
from tests.services.doubles import ADMIN, DatabaseAudit, FailingAudit, fresh_database

DEFAULT_JSON = [asdict(placement) for placement in default_layout()]
SHOWN_JSON = [{**entry, "hidden": False} for entry in DEFAULT_JSON]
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
    assert ("system", "mail-flow", "open-issues", "mailboxes", *(i for i in TILE_IDS if i != "mailboxes")) == LAYOUT_IDS
    placements = validate_layout(LAYOUT_VERSION, DEFAULT_JSON)
    assert placements == default_layout()
    assert all(placement.x + placement.w <= GRID_COLUMNS for placement in placements)


def test_the_hero_cards_are_shown_in_order_and_every_other_tile_is_hidden_in_the_standard_layout():
    assert OPTIONAL_TILE_IDS == ("spam-rate", "traffic-24h", "quota-usage", "dms-status")
    assert HERO_IDS == ("system", "mail-flow", "open-issues", "mailboxes")
    heroes = [placement for placement in default_layout() if placement.id in HERO_IDS]
    assert [(p.id, p.x, p.y) for p in heroes] == [
        ("system", 0, 0),
        ("mail-flow", 3, 0),
        ("open-issues", 6, 0),
        ("mailboxes", 9, 0),
    ]
    assert not any(placement.hidden for placement in heroes)
    assert all(placement.hidden for placement in default_layout() if placement.id not in HERO_IDS)


def test_a_valid_custom_layout_is_kept_and_hidden_tiles_take_no_space():
    layout = copy.deepcopy(DEFAULT_JSON)
    layout[4]["hidden"] = True
    layout[5].update(w=6)
    resolved = resolve_layout(LAYOUT_VERSION, layout)
    assert not resolved.is_default
    assert resolved.placements[4].hidden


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
    layout = copy.deepcopy(SHOWN_JSON)
    mutation(layout)
    resolved = resolve_layout(version, layout)
    assert resolved.is_default
    assert resolved.placements == default_layout()
    with pytest.raises(LayoutInvalidError):
        validate_layout(version, layout)


@settings(max_examples=EXAMPLES, deadline=None)
@given(
    data=st.data(),
    hidden=st.lists(st.booleans(), min_size=len(LAYOUT_IDS), max_size=len(LAYOUT_IDS)),
)
def test_property_valid_layouts_stack_in_any_order_and_survive_resolution(data, hidden):
    order = data.draw(st.permutations(LAYOUT_IDS))
    layout = [
        {
            "id": tile_id,
            "x": 0,
            "y": row * MAX_TILE_HEIGHT,
            "w": 3 if tile_id in HERO_IDS else GRID_COLUMNS,
            "h": 1 if tile_id in HERO_IDS else MAX_TILE_HEIGHT,
            "hidden": flag,
        }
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


@pytest.mark.parametrize("invalid_id", [[], {}, None, True, 42])
def test_invalid_tile_ids_are_rejected_on_save_and_fall_back_on_load(stack, invalid_id):
    database, user_id, service = stack
    layout = copy.deepcopy(DEFAULT_JSON)
    layout[0]["id"] = invalid_id
    with pytest.raises(LayoutInvalidError):
        service.save(ADMIN, user_id, LAYOUT_VERSION, layout)
    assert DashboardLayoutRepository(database).get(user_id) is None
    assert actions(database) == []
    DashboardLayoutRepository(database).save(user_id, LAYOUT_VERSION, layout)
    resolved = service.load(user_id)
    assert resolved.is_default
    assert resolved.placements == default_layout()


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
    evidence[Capability.MAIL_QUEUE_READ] = Evidence.PROVEN
    statuses = tile_statuses(evidence)
    assert statuses["queue"].state is TileState.AVAILABLE
    assert statuses["mailboxes"].state is TileState.UNAVAILABLE
    simulated = tile_statuses(evidence, simulated=True)
    assert simulated["spam-rate"].state is TileState.SIMULATED
    assert simulated["spam-rate"].reason == "Sample data from the simulated adapter"
    assert simulated["spam-rate"].value_allowed
    assert simulated["pending-changes"].state is TileState.AVAILABLE


def test_the_real_capability_matrix_does_not_make_the_rspamd_tiles_available_nor_call_the_access_read_only():
    statuses = tile_statuses(matrix_evidence())
    assert statuses["spam-rate"].state is not TileState.AVAILABLE
    texts = " ".join(f"{tile.source} {statuses[tile.id].reason}" for tile in TILES).lower()
    assert "read-only" not in texts
    assert "lesend" not in texts


V1_DEFAULT = {
    "mailboxes": (0, 0, 3, 1),
    "queue": (3, 0, 3, 1),
    "spam-rate": (6, 0, 3, 1),
    "dms-status": (9, 0, 3, 1),
    "traffic-24h": (0, 1, 8, 2),
    "pending-changes": (8, 1, 4, 1),
    "drift": (8, 2, 4, 1),
    "quota-usage": (0, 3, 12, 2),
}


def v1_layout(**changes):
    layout = [
        {"id": tile_id, "x": x, "y": y, "w": w, "h": h, "hidden": False} for tile_id, (x, y, w, h) in V1_DEFAULT.items()
    ]
    for entry in layout:
        entry.update(changes.get(entry["id"], {}))
    return layout


def test_an_untouched_version_1_layout_migrates_to_the_standard_layout_with_hidden_optional_tiles():
    assert migrate_v1_layout(v1_layout()) == DEFAULT_JSON


def test_a_version_1_layout_keeps_the_arranged_optional_tiles_and_hides_the_core_cards():
    arranged = v1_layout(**{"traffic-24h": {"w": 6}, "spam-rate": {"hidden": True}})
    migrated = {entry["id"]: entry for entry in migrate_v1_layout(arranged)}
    assert migrated["traffic-24h"] == {"id": "traffic-24h", "x": 0, "y": 1, "w": 6, "h": 2, "hidden": False}
    assert migrated["spam-rate"]["hidden"] is True
    assert all(migrated[tile_id]["hidden"] for tile_id in TILE_IDS if tile_id not in OPTIONAL_TILE_IDS + HERO_IDS)
    assert not any(migrated[tile_id]["hidden"] for tile_id in HERO_IDS)
    assert validate_layout(LAYOUT_VERSION, list(migrated.values()))


def test_an_invalid_version_1_layout_does_not_migrate():
    layout = v1_layout()
    layout[1].update(x=0, y=0)
    with pytest.raises(LayoutInvalidError):
        migrate_v1_layout(layout)


def test_a_stored_version_1_layout_is_migrated_on_load_and_a_version_1_save_is_stored_as_version_2(stack):
    database, user_id, service = stack
    stored = DashboardLayoutRepository(database)
    stored.save(user_id, 1, v1_layout(**{"quota-usage": {"hidden": True}}))
    loaded = service.load(user_id)
    assert not loaded.is_default
    assert next(p for p in loaded.placements if p.id == "quota-usage").hidden
    assert next(p for p in loaded.placements if p.id == "traffic-24h").hidden is False
    service.save(ADMIN, user_id, 1, v1_layout())
    assert stored.get(user_id)["version"] == LAYOUT_VERSION
    assert service.load(user_id).placements == default_layout()


def test_an_invalid_stored_version_1_layout_falls_back_to_the_standard_layout(stack):
    database, user_id, service = stack
    broken = v1_layout()
    broken[1].update(x=0, y=0)
    DashboardLayoutRepository(database).save(user_id, 1, broken)
    assert service.load(user_id).is_default
    with pytest.raises(LayoutInvalidError):
        service.save(ADMIN, user_id, 1, broken)


def test_every_hero_card_can_be_hidden_and_the_hero_row_is_validated_apart_from_the_grid():
    layout = copy.deepcopy(DEFAULT_JSON)
    for entry in layout:
        entry["hidden"] = entry["hidden"] or entry["id"] in HERO_IDS
    assert all(placement.hidden for placement in validate_layout(LAYOUT_VERSION, layout))
    shown = copy.deepcopy(SHOWN_JSON)
    assert validate_layout(LAYOUT_VERSION, shown)


def test_hero_cards_reject_overlap_among_themselves_and_a_changed_size():
    layout = copy.deepcopy(DEFAULT_JSON)
    layout[1].update(x=layout[0]["x"], y=layout[0]["y"])
    with pytest.raises(LayoutInvalidError):
        validate_layout(LAYOUT_VERSION, layout)
    resized = copy.deepcopy(DEFAULT_JSON)
    resized[0].update(w=6)
    with pytest.raises(LayoutInvalidError):
        validate_layout(LAYOUT_VERSION, resized)


def test_a_stored_layout_from_before_the_hero_cards_shows_them_in_the_standard_order(stack):
    database, user_id, service = stack
    stored = [asdict(item) for item in default_layout() if item.id not in HERO_IDS]
    stored.append({"id": "mailboxes", "x": 0, "y": 4, "w": 3, "h": 1, "hidden": True})
    stored = [{**entry, "hidden": False} if entry["id"] == "spam-rate" else entry for entry in stored]
    DashboardLayoutRepository(database).save(user_id, LAYOUT_VERSION, stored)
    resolved = service.load(user_id)
    assert not resolved.is_default
    by_id = {placement.id: placement for placement in resolved.placements}
    assert [(i, by_id[i].hidden) for i in HERO_IDS] == [(i, False) for i in HERO_IDS]
    assert [(by_id[i].x, by_id[i].y) for i in HERO_IDS] == [(0, 0), (3, 0), (6, 0), (9, 0)]
    assert not by_id["spam-rate"].hidden


def test_a_save_without_the_hero_cards_is_rejected(stack):
    _, user_id, service = stack
    layout = [entry for entry in DEFAULT_JSON if entry["id"] not in HERO_IDS]
    with pytest.raises(LayoutInvalidError):
        service.save(ADMIN, user_id, LAYOUT_VERSION, layout)
