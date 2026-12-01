#!/usr/bin/env python3
#
# tests/web/test_request_path.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The GUI request path answers from SQLite and the snapshot; only plan, Apply and the queue tile read DMS."""

from __future__ import annotations

import re
from http import HTTPStatus
from typing import Any

import pytest

from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import Role
from app.container import ServiceParts
from tests.api.support import ApiWorld, build_world
from tests.web.test_changes import ANNA, MIB, Browser
from tests.web.test_views import CREDENTIAL

READ_PAGES = (
    "/ui/dashboard",
    "/ui/domains",
    "/ui/mailboxes",
    "/ui/aliases",
    "/ui/changes",
    "/ui/changes/1",
    "/ui/changes/1/apply",
    "/ui/apply-status",
    "/ui/drift",
    "/ui/system",
    "/ui/fragments/pending-changes",
)


class CountingAdapter:
    """Forwards to the simulated adapter and records every method that is called."""

    def __init__(self, inner: SimulatedDmsAdapter) -> None:
        self.inner = inner
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self.inner, name)
        if name == "simulated" or not callable(attribute):
            return attribute

        def counted(*args: Any, **kwargs: Any) -> Any:
            operation = args[0].operation if name == "run_operation" and args else None
            self.calls.append(name if operation is None else f"{name}:{operation}")
            return attribute(*args, **kwargs)

        return counted


@pytest.fixture
def counting() -> CountingAdapter:
    return CountingAdapter(SimulatedDmsAdapter())


@pytest.fixture
def world(counting: CountingAdapter) -> ApiWorld:
    for address in (ANNA, "bert@example.org"):
        counting.inner.state.mailboxes[address] = {"password_hash": "$6$seed$hash", "quota_bytes": MIB}
    return build_world(parts=ServiceParts(adapter=counting), users={"viewer": Role.READ_ONLY})


def test_reading_and_staging_never_call_the_adapter(world: ApiWorld, counting: CountingAdapter) -> None:
    browser = Browser(world)
    browser.take_over()
    counting.calls.clear()

    staged = [
        browser.post("/ui/domains/add", domain="new.example", password=CREDENTIAL),
        browser.post("/ui/mailboxes/create", address=f"carl@{'example.org'}", password=CREDENTIAL),
        browser.post("/ui/mailboxes/quota", address=ANNA, quota_mib="5"),
        browser.post("/ui/aliases/set", source="info@example.org", kind="address", targets=ANNA),
    ]
    assert [answer.status_code for answer in staged] == [HTTPStatus.OK] * len(staged)
    for path in READ_PAGES:
        assert browser.get(path).status_code == HTTPStatus.OK, path
    item = re.search(r"/ui/changes/1/discard-item", browser.get("/ui/changes/1").text)
    assert item is not None
    assert browser.post("/ui/changes/1/discard-item", item_id="1").status_code == HTTPStatus.OK
    assert browser.post("/ui/changes/1/discard").status_code == HTTPStatus.OK

    # The dashboard queue tile is the one deliberate read-only adapter call on a page read.
    assert counting.calls == ["run_operation:list-queue"]


def test_lists_show_the_snapshot_time_and_loading_before_the_first_reading(world: ApiWorld) -> None:
    browser = Browser(world)
    assert "Actual state as of" in browser.get("/ui/mailboxes").text

    world.services.snapshot.reset()
    page = browser.get("/ui/mailboxes").text
    assert "Loading actual state…" in page


def test_staging_validates_against_the_snapshot_and_refuses_a_missing_mailbox(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()

    answer = browser.post("/ui/mailboxes/quota", address="ghost@example.org", quota_mib="5")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Rejected" in answer.text

    duplicate = browser.post("/ui/mailboxes/create", address=ANNA, password=CREDENTIAL)
    assert duplicate.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_preflight_reads_dms_fresh(world: ApiWorld, counting: CountingAdapter) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    counting.calls.clear()

    assert browser.post("/ui/changes/1/plan").status_code == HTTPStatus.OK

    assert "read_state" in counting.calls
    assert any(call.startswith("run_operation") for call in counting.calls)


def test_preflight_rejects_a_mailbox_that_appeared_in_dms_after_the_snapshot(
    world: ApiWorld, counting: CountingAdapter
) -> None:
    browser = Browser(world)
    browser.take_over()
    assert (
        browser.post("/ui/mailboxes/create", address="carl@example.org", password=CREDENTIAL).status_code
        == HTTPStatus.OK
    )
    counting.inner.state.mailboxes["carl@example.org"] = {"password_hash": "$6$seed$hash", "quota_bytes": None}

    answer = browser.post("/ui/changes/1/plan")

    assert answer.status_code == HTTPStatus.OK
    assert "carl@example.org" in answer.text
    assert 'name="plan_id"' not in answer.text


def test_the_sidebar_renders_a_heading_only_above_visible_entries(world: ApiWorld) -> None:
    owner = Browser(world).get("/ui/dashboard").text
    assert 'class="app-nav-heading">System<' in owner
    assert 'href="/ui/administration"' in owner

    viewer = Browser(world, "viewer").get("/ui/dashboard").text
    assert 'href="/ui/system"' in viewer
    assert 'href="/ui/administration"' not in viewer
