#!/usr/bin/env python3
#
# tests/api/test_dashboard_api.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Dashboard_Layout, tile state and time series through the Management_API (Requirements 50.7 to 50.12, 51)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import pytest

from app.adapters.base import Availability
from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import Role
from app.container import ServiceParts
from app.schemas.capabilities import Capability
from app.services.metrics import HOURS_24
from app.services.metrics_sampler import SamplerOptions
from app.services.ports import AuditWriteError
from app.services.tiles import LAYOUT_VERSION, TILE_IDS, default_layout
from tests.api.support import LOGIN, ORIGIN, SIMULATED_HEADER, Api, ApiWorld, build_world

LAYOUT_SQL = "SELECT * FROM dashboard_layouts ORDER BY user_id"
AUDIT_SQL = "SELECT * FROM audit_log WHERE action LIKE 'dashboard_layout.%' ORDER BY id"


def standard() -> list[dict]:
    return [{"id": p.id, "x": p.x, "y": p.y, "w": p.w, "h": p.h, "hidden": p.hidden} for p in default_layout()]


def shown() -> list[dict]:
    return [{**item, "hidden": False} for item in standard()]


def first_tile_shown() -> list[dict]:
    layout = standard()
    layout[0] = {**layout[0], "hidden": False}
    return layout


@pytest.fixture
def world() -> ApiWorld:
    return build_world(users={"clerk": Role.OPERATOR, "viewer": Role.READ_ONLY})


def test_without_a_stored_layout_the_standard_layout_applies(admin: Api) -> None:
    body = admin.get("/me/dashboard-layout").json()
    assert body["is_default"] is True
    assert body["layout"] == standard()


def test_saving_stores_the_layout_in_one_direct_transaction_and_audits_it(world: ApiWorld, admin: Api) -> None:
    change_sets_before = world.rows("SELECT * FROM change_sets")

    saved = admin.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": first_tile_shown()})

    assert saved.status_code == HTTPStatus.OK
    assert admin.get("/me/dashboard-layout").json() == {
        "version": LAYOUT_VERSION,
        "layout": first_tile_shown(),
        "is_default": False,
    }
    assert world.rows("SELECT * FROM change_sets") == change_sets_before
    (entry,) = world.rows(AUDIT_SQL)
    assert (entry["actor"], entry["action"], entry["result"]) == ("root", "dashboard_layout.save", "success")


def test_a_layout_is_kept_per_user(world: ApiWorld, admin: Api) -> None:
    other = world.signed_in("clerk")
    admin.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": first_tile_shown()})

    assert other.get("/me/dashboard-layout").json()["is_default"] is True
    assert len(world.rows(LAYOUT_SQL)) == 1


def test_resetting_removes_the_layout_with_an_audit_entry(world: ApiWorld, admin: Api) -> None:
    admin.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": first_tile_shown()})

    reset = admin.delete("/me/dashboard-layout")

    assert reset.status_code == HTTPStatus.NO_CONTENT
    assert admin.get("/me/dashboard-layout").json()["is_default"] is True
    assert world.rows(LAYOUT_SQL) == []
    assert [row["action"] for row in world.rows(AUDIT_SQL)] == ["dashboard_layout.save", "dashboard_layout.reset"]


def overlapping() -> list[dict]:
    layout = shown()
    layout[1] = {**layout[1], "x": layout[0]["x"], "y": layout[0]["y"]}
    return layout


def unknown_tile() -> list[dict]:
    layout = shown()
    layout[0] = {**layout[0], "id": "foreign"}
    return layout


def duplicate_tile() -> list[dict]:
    layout = shown()
    layout[1] = {**layout[1], "id": layout[0]["id"]}
    return layout


def out_of_bounds() -> list[dict]:
    layout = shown()
    layout[0] = {**layout[0], "x": 10, "w": 6}
    return layout


def missing_tile() -> list[dict]:
    return shown()[:-1]


@pytest.mark.parametrize(
    "layout",
    [overlapping(), unknown_tile(), duplicate_tile(), out_of_bounds(), missing_tile()],
    ids=["overlapping", "unknown-tile", "duplicate-tile", "out-of-bounds", "missing-tile"],
)
def test_an_invalid_layout_is_refused_with_422_and_nothing_is_stored(
    world: ApiWorld, admin: Api, layout: list[dict]
) -> None:
    refused = admin.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": layout})

    assert refused.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert refused.json()["code"] == "layout_invalid"
    assert world.rows(LAYOUT_SQL) == []
    assert world.rows(AUDIT_SQL) == []


def test_a_foreign_version_and_a_malformed_body_are_refused_with_422(world: ApiWorld, admin: Api) -> None:
    foreign = admin.put("/me/dashboard-layout", {"version": 3, "layout": standard()})
    wrong_type = admin.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": [{"id": "queue", "x": "0"}]})

    assert foreign.status_code == wrong_type.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert foreign.json()["code"] == "layout_invalid"
    assert wrong_type.json()["code"] == "validation_error"
    assert world.rows(LAYOUT_SQL) == []


def test_a_stored_layout_that_became_invalid_falls_back_without_an_error(world: ApiWorld, admin: Api) -> None:
    admin.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": first_tile_shown()})
    world.services.database.execute('UPDATE dashboard_layouts SET layout_json = \'[{"id": "gone"}]\'')

    answer = admin.get("/me/dashboard-layout")

    assert answer.status_code == HTTPStatus.OK
    assert answer.json()["is_default"] is True
    assert answer.json()["layout"] == standard()


def test_an_api_key_has_no_layout(world: ApiWorld, admin: Api) -> None:
    created = admin.post("/api-keys", {"role": "administrator", "label": "ci", "reauth_password": LOGIN})
    key = created.json()["key"]

    answer = world.client().get("/me/dashboard-layout", headers={"Authorization": f"Bearer {key}"})

    assert answer.status_code == HTTPStatus.FORBIDDEN
    assert answer.json()["code"] == "no_user"


def test_theme_preference_is_per_user_and_saved_with_a_direct_audited_transaction(world: ApiWorld, admin: Api) -> None:
    other = world.signed_in("clerk")
    change_sets_before = world.rows("SELECT * FROM change_sets")

    assert admin.get("/me/theme").json() == {"theme": "system"}
    saved = admin.put("/me/theme", {"theme": "dark"})

    assert saved.status_code == HTTPStatus.OK
    assert saved.json() == {"theme": "dark"}
    assert admin.get("/me/theme").json() == {"theme": "dark"}
    assert other.get("/me/theme").json() == {"theme": "system"}
    assert world.rows("SELECT * FROM change_sets") == change_sets_before
    (entry,) = world.rows("SELECT * FROM audit_log WHERE action = 'theme.preference.update'")
    assert (entry["actor"], entry["target"], entry["result"], entry["change_set_id"]) == (
        "root",
        "user:1",
        "success",
        None,
    )


def test_theme_preference_rejects_unknown_values_and_api_keys(world: ApiWorld, admin: Api) -> None:
    invalid = admin.put("/me/theme", {"theme": "blue"})
    assert invalid.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert world.rows("SELECT * FROM user_theme_preferences") == []

    created = admin.post("/api-keys", {"role": "administrator", "label": "ci", "reauth_password": LOGIN})
    key = created.json()["key"]
    answer = world.client().get("/me/theme", headers={"Authorization": f"Bearer {key}"})
    assert answer.status_code == HTTPStatus.FORBIDDEN
    assert answer.json()["code"] == "no_user"


def test_theme_preference_rolls_back_when_audit_fails(
    world: ApiWorld, admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingAudit:
        def record(self, _event: object) -> None:
            raise AuditWriteError

    monkeypatch.setattr(world.services.theme_preferences, "_audit", FailingAudit())

    answer = admin.put("/me/theme", {"theme": "dark"})

    assert answer.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert world.rows("SELECT * FROM user_theme_preferences") == []


def test_the_layout_needs_a_signed_in_caller_and_a_csrf_token(world: ApiWorld, admin: Api) -> None:
    anonymous = world.client()
    assert anonymous.get("/me/dashboard-layout").status_code == HTTPStatus.UNAUTHORIZED
    assert anonymous.get("/me/theme").status_code == HTTPStatus.UNAUTHORIZED
    unsigned_write = anonymous.put("/me/dashboard-layout", {"version": LAYOUT_VERSION, "layout": standard()})
    assert unsigned_write.status_code == HTTPStatus.UNAUTHORIZED
    without_token = admin.client.put(
        "/api/v1/me/dashboard-layout",
        json={"version": LAYOUT_VERSION, "layout": first_tile_shown()},
        headers={"Origin": ORIGIN},
    )
    assert without_token.status_code == HTTPStatus.FORBIDDEN
    assert without_token.json()["code"] == "csrf_failed"
    assert world.rows(LAYOUT_SQL) == []
    theme_without_token = admin.client.put("/api/v1/me/theme", json={"theme": "dark"}, headers={"Origin": ORIGIN})
    assert theme_without_token.status_code == HTTPStatus.FORBIDDEN
    assert theme_without_token.json()["code"] == "csrf_failed"
    assert world.rows("SELECT * FROM user_theme_preferences") == []


def tiles(api: Api) -> dict[str, dict]:
    answer = api.get("/dashboard/tiles")
    assert answer.status_code == HTTPStatus.OK
    return {tile["id"]: tile for tile in answer.json()["items"]}


def test_every_registry_tile_is_listed_and_a_tile_without_a_proven_interface_has_no_value(admin: Api) -> None:
    by_id = tiles(admin)

    assert list(by_id) == list(TILE_IDS)
    assert by_id["quota-usage"]["state"] == "unavailable"
    assert by_id["quota-usage"]["value"] is None
    assert by_id["quota-usage"]["reason"]


def test_a_capability_the_adapter_loses_turns_its_tiles_unavailable_without_a_value() -> None:
    adapter = SimulatedDmsAdapter()
    world = build_world(parts=ServiceParts(adapter=adapter))
    api = world.signed_in()
    assert tiles(api)["mailboxes"]["state"] == "simulated"
    assert tiles(api)["mailboxes"]["value"] is not None

    adapter.set_capability(Capability.MAILBOX_MANAGEMENT, Availability.UNAVAILABLE)
    adapter.set_capability(Capability.SPAM_STATISTICS, Availability.UNAVAILABLE)
    adapter.set_capability(Capability.LOG_ACCESS, Availability.UNAVAILABLE)
    world.refresh()
    by_id = tiles(api)

    for tile_id in ("mailboxes", "spam-rate", "traffic-24h"):
        assert by_id[tile_id]["state"] == "unavailable", tile_id
        assert by_id[tile_id]["value"] is None, tile_id
        assert by_id[tile_id]["reason"], tile_id


def test_simulated_tiles_are_marked_and_carry_demo_values(admin: Api) -> None:
    answer = admin.get("/dashboard/tiles")
    by_id = {tile["id"]: tile for tile in answer.json()["items"]}

    assert answer.headers[SIMULATED_HEADER] == "true"
    assert by_id["dms-status"]["state"] == "simulated"
    assert by_id["dms-status"]["simulated"] is True
    value = by_id["dms-status"]["value"]
    assert value["overall"] == "partially_verified"
    assert value["readable"] is True
    assert {item["service"] for item in value["services"]} >= {"smtp", "submission", "imap", "rspamd"}
    assert {"condition", "label", "role", "checked_at", "stale"} <= set(value["services"][0])
    assert by_id["pending-changes"]["state"] == "available"
    assert by_id["pending-changes"]["simulated"] is False


class RealLikeAdapter(SimulatedDmsAdapter):
    """Reports itself as a real adapter that does not implement the spam statistics and log access functions."""

    simulated = False

    def unsupported_capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.SPAM_STATISTICS, Capability.LOG_ACCESS})


def test_a_tile_without_an_implementation_in_the_adapter_is_not_supported_and_a_missing_source_is_unavailable() -> None:
    world = build_world(parts=ServiceParts(adapter=RealLikeAdapter()))
    actor = world.services.auth.login("root", LOGIN).principal
    by_id = {tile.id: tile for tile in world.services.dashboard.tiles(actor)}

    for tile_id in ("spam-rate", "traffic-24h"):
        assert by_id[tile_id].reason_kind == "not_supported", tile_id
        assert by_id[tile_id].reason == "Not supported by the current DMS Manager adapter", tile_id
        assert by_id[tile_id].value is None
    assert by_id["quota-usage"].reason_kind == "unavailable"
    assert by_id["pending-changes"].reason_kind == ""


class ReasonedAdapter(RealLikeAdapter):
    """Names why the log access function has no proven path."""

    def unsupported_reasons(self) -> dict[Capability, str]:
        return {Capability.LOG_ACCESS: "The log file cannot be read."}


def test_a_not_supported_tile_shows_the_reason_the_adapter_states() -> None:
    world = build_world(parts=ServiceParts(adapter=ReasonedAdapter()))
    actor = world.services.auth.login("root", LOGIN).principal
    by_id = {tile.id: tile for tile in world.services.dashboard.tiles(actor)}
    assert by_id["traffic-24h"].reason_kind == "not_supported"
    assert by_id["traffic-24h"].reason == "The log file cannot be read."
    assert by_id["spam-rate"].reason == "Not supported by the current DMS Manager adapter"


def test_a_tile_never_reports_the_rspamd_access_as_read_only(admin: Api) -> None:
    text = admin.get("/dashboard/tiles").text.casefold()

    assert "read-only" not in text


def test_a_staged_change_set_is_counted_on_the_pending_tile(admin: Api) -> None:
    assert tiles(admin)["pending-changes"]["value"] == {"count": 0}
    assert admin.post("/change-sets").status_code == HTTPStatus.CREATED

    assert tiles(admin)["pending-changes"]["value"] == {"count": 1}


def sampled_world() -> tuple[ApiWorld, SimulatedDmsAdapter, Api]:
    adapter = SimulatedDmsAdapter()
    world = build_world(parts=ServiceParts(adapter=adapter))
    return world, adapter, world.signed_in()


def sample_hours(world: ApiWorld, adapter: SimulatedDmsAdapter, hours: int) -> None:
    """Full five-minute sampling of the last ``hours`` hours, with a steady rise of the scanned counter."""
    interval = SamplerOptions().interval
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    moment = now - timedelta(hours=hours)
    while moment < now:
        adapter.advance_counters(scanned=10, spam=1, inbound=7, outbound=3)
        world.services.sampler.sample_once(moment)
        moment += interval


def test_the_timeseries_carries_values_gaps_and_the_simulation_mark() -> None:
    world, adapter, api = sampled_world()
    sample_hours(world, adapter, 3)

    answer = api.get("/metrics/timeseries?metric=spam.scanned&range=24h")
    body = answer.json()

    assert answer.status_code == HTTPStatus.OK
    assert answer.headers[SIMULATED_HEADER] == "true"
    assert body["simulated"] is True
    assert body["state"] == "simulated"
    assert body["sources"] == ["simulated"]
    assert body["reason"] == "Sample data from the simulated adapter"
    points = body["points"]
    assert len(points) == HOURS_24
    complete = [p for p in points if not p["gap"]]
    assert complete
    assert all(p["value"] is not None and p["value"] >= 0 for p in complete)
    gaps = [p for p in points if p["gap"]]
    assert gaps
    assert all(p["value"] is None for p in gaps)
    assert all(p["mixed"] is False for p in points)


def test_an_incomplete_hour_is_null_and_flagged_never_zero() -> None:
    world, adapter, api = sampled_world()
    sample_hours(world, adapter, 2)
    adapter.fail_counter_queries()
    last_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(minutes=30)
    world.services.sampler.sample_once(last_hour)

    points = api.get("/metrics/timeseries?metric=mail.inbound").json()["points"]

    incomplete = points[-1]
    assert incomplete["gap"] is True
    assert incomplete["value"] is None
    assert incomplete["partial"] is not None
    assert incomplete["coverage"]["valid"] < incomplete["coverage"]["expected"]
    assert all(point["gap"] is (point["value"] is None) for point in points)


def test_without_a_proven_capability_the_series_is_unavailable_with_a_reason_and_no_point() -> None:
    adapter = SimulatedDmsAdapter()
    world = build_world(parts=ServiceParts(adapter=adapter))
    api = world.signed_in()
    adapter.set_capability(Capability.SPAM_STATISTICS, Availability.UNAVAILABLE)
    world.refresh()

    body = api.get("/metrics/timeseries?metric=spam.scanned").json()

    assert body["state"] == "unavailable"
    assert body["reason"]
    assert body["points"] == []
    assert body["simulated"] is False


def test_unknown_metric_and_range_are_refused_with_422() -> None:
    _, _, api = sampled_world()

    assert api.get("/metrics/timeseries?metric=queue.size").status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert api.get("/metrics/timeseries?metric=spam.scanned&range=7d").status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert api.get("/metrics/timeseries").status_code == HTTPStatus.UNPROCESSABLE_CONTENT


def test_the_timeseries_needs_a_signed_in_caller(world: ApiWorld) -> None:
    assert world.client().get("/metrics/timeseries?metric=spam.scanned").status_code == HTTPStatus.UNAUTHORIZED


def test_the_queue_tile_shows_the_total_and_deferred_count_of_a_known_queue(admin: Api, world: ApiWorld) -> None:
    world.adapter.state.queue = (7, 4, 2, 1)

    tile = tiles(admin)["queue"]

    assert tile["state"] == "simulated"
    assert tile["value"]["state"] == "known"
    assert (tile["value"]["total"], tile["value"]["deferred"]) == (7, 4)
    assert set(tile["value"]) == {"state", "reason", "total", "deferred", "measured_at"}


def test_the_queue_tile_shows_zero_only_for_a_complete_empty_reading(admin: Api, world: ApiWorld) -> None:
    world.adapter.state.queue = (0, 0, 0, 0)

    value = tiles(admin)["queue"]["value"]

    assert value["state"] == "zero"
    assert (value["total"], value["deferred"]) == (0, 0)


def test_an_unreadable_queue_is_unknown_on_the_tile_never_zero(admin: Api, world: ApiWorld) -> None:
    world.adapter.state.queue = None

    value = tiles(admin)["queue"]["value"]

    assert value["state"] == "unknown"
    assert value["reason"]
    assert (value["total"], value["deferred"]) == (None, None)
