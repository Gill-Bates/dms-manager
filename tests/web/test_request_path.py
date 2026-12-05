#!/usr/bin/env python3
#
# tests/web/test_request_path.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The GUI request path answers from SQLite and the snapshot; only plan, Apply and the queue tile read DMS."""

from __future__ import annotations

import json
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
    "/ui/changes/cart",
    "/ui/changes/results",
    "/ui/changes/deviations",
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
        browser.post("/ui/mailboxes/create", address="carl@example.org", password=CREDENTIAL),
        browser.post("/ui/mailboxes/quota", address=ANNA, quota_mib="5"),
        browser.post("/ui/aliases/set", source="info@example.org", kind="address", targets=ANNA),
    ]
    assert [answer.status_code for answer in staged] == [HTTPStatus.OK] * len(staged)
    for path in READ_PAGES:
        assert browser.get(path).status_code == HTTPStatus.OK, path
    assert "/ui/changes/1/discard-items" in browser.get("/ui/changes").text
    assert browser.post("/ui/changes/1/discard-items", operation="domain:new.example").status_code == HTTPStatus.OK
    assert browser.post("/ui/changes/1/discard").status_code == HTTPStatus.OK

    # The queue tile and the service status are the deliberate read-only adapter calls on a page read; the
    # service status must not come from the snapshot, whose age is a drift round, because it is a current check.
    assert set(counting.calls) == {"run_operation:list-queue", "run_operation:read-service-status"}


def test_lists_omit_generic_snapshot_metadata_even_before_the_first_reading(world: ApiWorld) -> None:
    browser = Browser(world)
    for reset in (False, True):
        if reset:
            world.services.snapshot.reset()
        for path in ("/ui/dashboard", "/ui/domains", "/ui/mailboxes", "/ui/aliases", "/ui/system"):
            page = browser.get(path).text
            assert "Actual state as of" not in page, path
            assert "data-actual-state-time" not in page, path
            if reset and path == "/ui/domains":
                # The first snapshot is still being read: pending, not failed, and the page settles it itself.
                assert "Loading actual state…" in page
                assert "Analyzing" in page
                assert "data-pending-page" in page
                assert page.count("hourglass_empty") == 1
            if path == "/ui/domains" and not reset:
                assert "data-pending-page" not in page
                assert "hourglass_empty" not in page


def test_staging_validates_against_the_snapshot_and_refuses_a_missing_mailbox(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()

    answer = browser.post("/ui/mailboxes/quota", address="ghost@example.org", quota_mib="5")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["title"] == "Rejected"
    assert "ui-notification-error" not in answer.text

    duplicate = browser.post("/ui/mailboxes/create", address=ANNA, password=CREDENTIAL)
    assert duplicate.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_preflight_reads_dms_fresh(world: ApiWorld, counting: CountingAdapter) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    counting.calls.clear()

    assert browser.post("/ui/changes/1/prepare").status_code == HTTPStatus.OK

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

    answer = browser.post("/ui/changes/1/prepare")

    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "carl@example.org" in answer.text
    assert 'name="plan_id"' not in answer.text


def test_the_sidebar_renders_a_heading_only_above_visible_entries(world: ApiWorld) -> None:
    owner = Browser(world).get("/ui/dashboard").text
    assert 'class="app-nav-heading">System<' in owner
    assert 'href="/ui/administration"' in owner

    viewer = Browser(world, "viewer").get("/ui/dashboard").text
    assert 'href="/ui/system"' in viewer
    assert 'href="/ui/administration"' not in viewer
