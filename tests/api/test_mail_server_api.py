#!/usr/bin/env python3
#
# tests/api/test_mail_server_api.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail server settings routes: separate states, staging of a reset, adoption and the operator report."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from app.auth.roles import Role
from app.settings.registry import KEY_MESSAGE_SIZE_LIMIT
from tests.api.support import Api, ApiWorld, build_world

SIZE = KEY_MESSAGE_SIZE_LIMIT
LONG_MAX = 2**63 - 1


@pytest.fixture
def world() -> ApiWorld:
    return build_world(users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR})


def stage(api: Api, body: dict[str, object]) -> tuple[int, object]:
    change_set = api.post("/change-sets").json()["id"]
    answer = api.post(f"/change-sets/{change_set}/changes", json=body)
    return change_set, answer


def test_the_states_of_a_start_setting_are_separate_and_a_staged_limit_stays_lossless(admin: Api) -> None:
    change_set, answer = stage(admin, {"key": SIZE, "value": str(LONG_MAX)})
    assert answer.status_code == HTTPStatus.CREATED
    assert answer.json()["new_value"] == str(LONG_MAX)
    states = admin.get(f"/settings/{SIZE}/states").json()
    assert {"desired", "staged", "written", "running", "adoption", "value_source"} <= set(states)
    assert states["desired"]["state"] == "not_set"
    assert states["staged"][0]["change_set_id"] == change_set
    assert states["staged"][0]["value"] == str(LONG_MAX)


def test_a_reset_is_its_own_alternative_and_not_a_null_value(admin: Api) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    path = f"/change-sets/{change_set}/changes"
    assert admin.post(path, json={"key": SIZE}).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    both = {"key": SIZE, "value": 1, "reset_to_default": True}
    assert admin.post(path, json=both).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert (
        admin.post(path, json={"key": SIZE, "reset_to_default": False}).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    )


def test_the_mail_server_settings_are_grouped_with_decimal_string_limits(admin: Api) -> None:
    answer = admin.get("/mail-server/settings").json()
    delivery = next(group for group in answer["groups"] if group["group"] == "delivery")
    size = next(entry for entry in delivery["settings"] if entry["key"] == SIZE)
    assert size["maximum"] == str(LONG_MAX)
    assert size["default"] == "10240000"
    assert answer["writing"] is False


def test_the_adoption_claims_no_recreation_and_a_report_changes_no_state(admin: Api) -> None:
    before = admin.get("/mail-server/adoption").json()
    assert before["recreate_evidence"] is None
    assert before["reported_recreate"] is None
    assert admin.post("/mail-server/adoption/report-recreated").status_code == HTTPStatus.OK
    after = admin.get("/mail-server/adoption").json()
    assert after["reported_recreate"]["note"] == "reported by the operator, not proven"
    assert {k: v for k, v in after.items() if k != "reported_recreate"} == {
        k: v for k, v in before.items() if k != "reported_recreate"
    }


def test_the_settings_status_names_group_value_source_and_adoption(admin: Api) -> None:
    entry = next(e for e in admin.get("/settings/status").json() if e["key"] == SIZE)
    assert entry["group"] == "delivery"
    assert {"value_source", "adoption"} <= set(entry)


@pytest.mark.parametrize("user", ["viewer", "operator"])
def test_a_role_without_apply_rights_cannot_report_a_recreation(world: ApiWorld, user: str) -> None:
    viewer = world.signed_in(user)
    assert viewer.post("/mail-server/adoption/report-recreated").status_code == HTTPStatus.FORBIDDEN
    assert viewer.get("/mail-server/adoption").status_code == HTTPStatus.OK
    assert viewer.get("/mail-server/adoption").json()["reported_recreate"] is None


def test_a_viewer_cannot_stage_a_change_and_nothing_is_staged(world: ApiWorld) -> None:
    admin = world.signed_in("root")
    change_set = admin.post("/change-sets").json()["id"]
    viewer = world.signed_in("viewer")
    answer = viewer.post(f"/change-sets/{change_set}/changes", json={"key": SIZE, "reset_to_default": True})
    assert answer.status_code == HTTPStatus.FORBIDDEN
    assert admin.get(f"/settings/{SIZE}/states").json()["staged"] == []


def test_an_over_long_decimal_text_is_refused_as_invalid_value_and_never_reaches_int(admin: Api) -> None:
    # CPython refuses int() above 4300 digits: the text must stay a string so staging answers with a typed refusal.
    _, answer = stage(admin, {"key": SIZE, "value": "9" * 5000})
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert answer.json()["code"] == "invalid_value"
    assert stage(admin, {"key": SIZE, "value": str(LONG_MAX + 1)})[1].status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert stage(admin, {"key": SIZE, "value": str(LONG_MAX)})[1].status_code == HTTPStatus.CREATED


def test_a_message_size_limit_of_zero_is_never_reported_as_effective(admin: Api) -> None:
    initialize(admin)
    change_set, _ = stage(admin, {"key": SIZE, "value": "0"})
    review_and_apply(admin, change_set)
    states = admin.get(f"/settings/{SIZE}/states").json()
    assert states["written"]["value"] == "0"
    assert states["adoption"]["state"] == "applied_unverified"


def review_and_apply(api: Api, change_set: int) -> dict[str, object]:
    package = api.post(f"/change-sets/{change_set}/review").json()
    assert package["ready"], package["preflight"]
    plan = package["plan"]
    confirmation = {
        "content_digest": plan["content_digest"],
        "base_revision": plan["base_revision"],
        "plan_id": plan["plan_id"],
        "risk_acknowledged": True,
    }
    assert all(step["parameters"] == {} for step in plan["steps"] if step["operation"] == "write-start-settings")
    answer = api.post(f"/change-sets/{change_set}/apply", json=confirmation)
    assert answer.status_code == HTTPStatus.OK
    return answer.json()


def initialize(api: Api) -> None:
    digest = api.get("/drift/baseline").json()["digest"]
    assert api.post("/drift/initialize", {"digest": digest}).status_code == HTTPStatus.OK


def test_a_verified_apply_lists_the_operator_step_and_a_reset_removes_the_value(admin: Api) -> None:
    initialize(admin)
    change_set, _ = stage(admin, {"key": SIZE, "value": "52428800"})
    outcome = review_and_apply(admin, change_set)
    assert outcome["status"] == "succeeded"
    assert outcome["operator_steps"][0]["kind"] == "recreate_mail_server"
    adoption = admin.get("/mail-server/adoption").json()
    assert adoption["settings"][SIZE]["state"] == "recreate_pending"
    assert adoption["operator_step"]["command"]
    states = admin.get(f"/settings/{SIZE}/states").json()
    assert states["written"] == {"state": "known", "value": "52428800", "observed_at": None, "covers": None}
    assert states["value_source"] == "user_override"
    reset_set = admin.post("/change-sets").json()["id"]
    staged = admin.post(f"/change-sets/{reset_set}/changes", json={"key": SIZE, "reset_to_default": True})
    assert staged.status_code == HTTPStatus.CREATED
    assert staged.json()["kind"] == "reset"
    review_and_apply(admin, reset_set)
    assert admin.get(f"/settings/{SIZE}/states").json()["value_source"] == "never_set"
