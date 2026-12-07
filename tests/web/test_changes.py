#!/usr/bin/env python3
#
# tests/web/test_changes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The Changes view: one cart per administrator, review and apply in the same view, results and deviations."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import Role
from app.container import ServiceParts
from app.db.sqlite.connection import Database
from app.db.sqlite.schema import initialize_schema
from app.metrics.tsdb import MetricStore
from app.middleware.route_limit import reset_route_limits
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupService
from app.services.drift import TRIGGER_VIEW, BaselinePreview, DriftError
from app.services.ports import Actor
from app.services.readiness import ReadinessFacts, connection
from app.services.staging import ChangeItemView
from app.settings.registry import KEY_METRICS_RAW_DAYS
from app.web.change_text import group_changes, subject_title
from app.web.text import ERROR_TEXT
from tests.api.support import LOGIN, ORIGIN, ApiWorld, SignedInBrowser, build_world
from tests.apply.support import FaultyAdapter
from tests.conftest import KEY_TEXT
from tests.web.test_views import CREDENTIAL as PASSWORD

ANNA = "anna@example.org"
QUOTA_KEY = f"mailbox.{ANNA}.quota"
MIB = 1024 * 1024
DRIFTED_QUOTA = 99
SAFETY_PLUS_ORIGINAL = 2
STEPS = 2
RAW_DAYS = 30
HISTORY_ROWS = 10
TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates" / "web"
BODIES = (
    "changes_body",
    "changes_cart",
    "changes_deviations",
    "changes_review",
    "changes_macros",
    "changes_results",
)
DIGEST = re.compile(r'name="digest" value="([0-9a-f]+)"')


class Browser(SignedInBrowser):
    """The signed-in browser of the change tests."""

    def __init__(self, world: ApiWorld, name: str = "root") -> None:
        super().__init__(world, name)
        self.name = name

    def take_over(self) -> None:
        """Save the starting point through the cart, as the administrator confirms it."""
        digest = DIGEST.search(self.get("/ui/changes").text)
        assert digest is not None
        answer = self.post("/ui/changes/starting-point", digest=digest.group(1))
        assert answer.status_code == HTTPStatus.OK

    def stage_quota(self, mebibytes: int = 3) -> None:
        assert self.post("/ui/mailboxes/quota", address=ANNA, quota_mib=str(mebibytes)).status_code == HTTPStatus.OK

    def review(self, change_set: int = 1) -> dict[str, str]:
        """Prepare the plan as the prepare answer does and return the fields of its confirmation.

        A plain plan is applied by the prepare request itself, so the held confirmation is read from the engine.
        """
        actor = self.world.services.auth.login(self.name, LOGIN).principal.actor
        package = self.world.services.engine.prepare(actor, change_set)
        assert package.plan is not None, package.preflight
        plan = package.plan
        base = "none" if plan.base_revision is None else str(plan.base_revision)
        return {"content_digest": plan.content_digest, "base_revision": base, "plan_id": plan.plan_id}


@pytest.fixture
def world() -> ApiWorld:
    return build_world(
        mailboxes={ANNA: 1 * MIB, "bert@example.org": None},
        users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR, "second": Role.ADMINISTRATOR},
    )


def _root(world: ApiWorld) -> Actor:
    return world.services.auth.login("root", LOGIN).principal.actor


def _item(key: str, new: object, *, old: object = None, sensitive: bool = False, item_id: int = 1) -> ChangeItemView:
    return ChangeItemView(
        id=item_id, logical_key=key, apply_class="runtime_change", old_value=old, new_value=new, sensitive=sensitive
    )


def test_views_need_a_session(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    for path in (
        "/ui/changes",
        "/ui/changes/cart",
        "/ui/changes/results",
        "/ui/changes/deviations",
    ):
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code == HTTPStatus.SEE_OTHER
        assert answer.headers["location"] == "/ui/login"


def test_one_change_is_one_operation_however_many_values_it_stores() -> None:
    items = [
        _item("domain.new.example.exists", True, item_id=1),
        _item("mailbox.postmaster@new.example.exists", True, item_id=2),
        _item("mailbox.postmaster@new.example.password_hash", "x", sensitive=True, item_id=3),
        _item("mailbox.carl@new.example.exists", True, item_id=4),
        _item("mailbox.carl@new.example.password_hash", "x", sensitive=True, item_id=5),
        _item("mailbox.carl@new.example.quota", 3 * MIB, item_id=6),
        _item("mailbox.anna@example.org.quota", 0, old=MIB, item_id=7),
        _item("alias.info@example.org.targets", ["anna@example.org"], item_id=8),
        _item("spam.greylisting.enabled", True, old=False, item_id=9),
    ]
    operations = group_changes(items, {"spam.greylisting.enabled": "Defer unknown senders."})
    assert [operation.token for operation in operations] == [
        "domain:new.example",
        "mailbox:carl@new.example",
        "mailbox:anna@example.org",
        "alias:info@example.org",
        "setting:spam.greylisting.enabled",
    ]
    assert operations[0].title == "Create domain new.example with its postmaster mailbox"
    assert [len(operation.items) for operation in operations] == [3, 3, 1, 1, 1]
    assert operations[1].title == "Create mailbox carl@new.example with password and quota"
    assert operations[2].title == f"Set quota of {ANNA} to unlimited"
    assert operations[4].detail == "Defer unknown senders."
    password = next(line for line in operations[1].lines if line.label == "Password")
    assert (password.before, password.after) == ("Not shown", "New password set")


def test_settings_are_named_readably_and_an_unknown_key_only_appears_as_technical_detail() -> None:
    items = [
        _item("services.rspamd.enabled", True, old=False, item_id=1),
        _item("services.opendmarc.enabled", False, old=True, item_id=2),
        _item("dkim.signing.engine", "opendkim", old="rspamd", item_id=3),
        _item("experimental.knob", 5, old=4, item_id=4),
    ]
    rspamd, opendmarc, dkim, unknown = group_changes(items)
    assert (rspamd.title, opendmarc.title) == ("Enable Rspamd", "Disable OpenDMARC")
    assert dkim.title == "Change DKIM signing engine"
    assert (dkim.lines[0].before, dkim.lines[0].after) == ("rspamd", "opendkim")
    assert unknown.title == "Change an advanced setting"
    assert (rspamd.technical_key, dkim.technical_key, unknown.technical_key) == ("", "", "experimental.knob")
    assert subject_title("experimental.knob") == "An advanced setting"


def test_a_postmaster_without_its_domain_stays_a_mailbox_operation() -> None:
    items = [_item("mailbox.postmaster@old.example.exists", True), _item("domain.old.example.exists", False, item_id=2)]
    assert [operation.token for operation in group_changes(items)] == [
        "mailbox:postmaster@old.example",
        "domain:old.example",
    ]


@pytest.mark.usefixtures("legacy_container_recreate")
def test_the_cart_collects_changes_from_every_area_in_one_view(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    assert browser.post("/ui/domains/add", domain="new.example", password=PASSWORD).status_code == HTTPStatus.OK
    assert (
        browser.post("/ui/mailboxes/create", address="carl@new.example", password=PASSWORD).status_code == HTTPStatus.OK
    )
    browser.stage_quota()
    assert (
        browser.post("/ui/aliases/set", source="info@example.org", kind="address", targets=ANNA).status_code
        == HTTPStatus.OK
    )
    assert (
        browser.post("/ui/antispam/settings", key="spam.greylisting.enabled", value="true").status_code == HTTPStatus.OK
    )
    assert len(world.rows("SELECT id FROM change_sets")) == 1
    page = browser.get("/ui/changes").text
    assert "5 changes staged" in page
    for expected in (
        "Create domain new.example with its postmaster mailbox",
        "Create mailbox carl@new.example with password",
        f"Set quota of {ANNA} to 3 MiB",
        "Create alias info@example.org",
        "Turn on Greylisting",
        "1 MiB",
        "3 MiB",
    ):
        assert expected in page
    assert "Turn on spam.greylisting.enabled" not in page
    assert page.count('hx-post="/ui/changes/1/prepare"') == 1
    assert "Review and apply" in page
    assert 'class="material-icons" aria-hidden="true">layers' in browser.get("/ui/dashboard").text
    assert 'aria-label="Pending changes: 5"' in browser.get("/ui/fragments/pending-changes").text
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB
    world.services.staging.stage_change(_root(world), 1, "services.rspamd.enabled", False)
    world.services.staging.stage_change(_root(world), 1, "dkim.signing.engine", "opendkim")
    page = browser.get("/ui/changes").text
    assert "Disable Rspamd" in page
    assert "Change DKIM signing engine" in page
    visible = re.sub(r"<[^>]*>", "", page)
    assert "services.rspamd.enabled" not in visible
    assert "dkim.signing.engine" not in visible


def test_staging_the_same_key_again_changes_the_one_row(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota(3)
    browser.stage_quota(7)
    page = browser.get("/ui/changes").text
    assert page.count('<th scope="row">Set quota of') == 1
    assert "7 MiB" in page and "3 MiB" not in page
    assert [item.new_value for item in world.services.staging.get_change_set(_root(world), 1).items] == [7 * MIB]


def test_passwords_never_leave_the_server_in_any_answer(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    answers = [browser.post("/ui/mailboxes/create", address="carl@example.org", password=PASSWORD)]
    answers += [browser.get(path) for path in ("/ui/changes", "/ui/changes/cart", "/ui/fragments/pending-changes")]
    fields = browser.review()
    answers.append(browser.post("/ui/changes/1/confirm", **fields))
    answers += [browser.get("/ui/changes"), browser.get("/ui/changes/results")]
    assert all(PASSWORD not in answer.text for answer in answers)
    assert "New password set" in answers[1].text
    assert "Create mailbox carl@example.org with password" in answers[-1].text
    assert all("$6$" not in answer.text for answer in answers)
    assert "carl@example.org" in world.adapter.state.mailboxes


def test_removing_one_change_removes_all_its_stored_items_and_audits_each(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.post("/ui/mailboxes/create", address="carl@example.org", password=PASSWORD)
    browser.stage_quota()
    before = len(world.rows("SELECT id FROM audit_log WHERE action = 'changeset.discard_change'"))
    answer = browser.post("/ui/changes/1/discard-items", operation="mailbox:carl@example.org")
    assert answer.status_code == HTTPStatus.OK
    assert '<th scope="row">Create mailbox carl' not in answer.text
    assert [item.logical_key for item in world.services.staging.get_change_set(_root(world), 1).items] == [QUOTA_KEY]
    audited = world.rows("SELECT result FROM audit_log WHERE action = 'changeset.discard_change'")
    assert len(audited) - before == STEPS


def test_removing_a_domain_takes_its_postmaster_with_it(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.post("/ui/domains/add", domain="new.example", password=PASSWORD)
    assert browser.post("/ui/changes/1/discard-items", operation="domain:new.example").status_code == HTTPStatus.OK
    assert world.services.staging.get_change_set(_root(world), 1).items == []


def test_the_server_decides_what_belongs_to_a_change_never_the_submitted_ids(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.post("/ui/mailboxes/create", address="carl@example.org", password=PASSWORD)
    browser.stage_quota()
    original = world.services.staging.get_change_set(_root(world), 1)
    for forged in ("mailbox:nobody@example.org", "item:1", "", "1"):
        answer = browser.post("/ui/changes/1/discard-items", operation=forged)
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    forged_ids = browser.post("/ui/changes/1/discard-items", item_id="1", item_ids="1 2", operation="")
    assert forged_ids.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.services.staging.get_change_set(_root(world), 1) == original


def test_remove_all_asks_first_and_empties_the_cart(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    page = browser.get("/ui/changes").text
    assert 'data-dialog-open="discard-change-set-1-dialog"' in page
    assert 'hx-post="/ui/changes/1/discard"' in page
    answer = browser.post("/ui/changes/1/discard")
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["HX-Redirect"] == "/ui/changes"
    assert "Nothing staged" in browser.get("/ui/changes").text
    assert 'aria-label="Pending changes: 0"' in browser.get("/ui/fragments/pending-changes").text


def test_staging_after_a_review_stays_in_the_same_cart_and_voids_the_review(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    browser.review()
    assert world.services.staging.get_change_set(_root(world), 1).status == "in_review"
    browser.stage_quota(5)
    browser.post("/ui/aliases/set", source="info@example.org", kind="address", targets=ANNA)
    assert [row["id"] for row in world.rows("SELECT id FROM change_sets")] == [1]
    assert world.services.staging.get_change_set(_root(world), 1).status == "staged"


def test_each_administrator_has_a_cart_and_the_other_ones_are_read_only(world: ApiWorld) -> None:
    root, second = Browser(world), Browser(world, "second")
    root.take_over()
    root.stage_quota(3)
    second.stage_quota(4)
    assert len(world.rows("SELECT id FROM change_sets")) == STEPS
    own = root.get("/ui/changes").text
    assert "Your changes" in own and "Staged by second" in own
    assert "Overlapping change" in own and f"Change Set #2, also staged by second. Setting: Quota of {ANNA}" in own
    assert own.count('hx-post="/ui/changes/1/discard-items"') == 1
    assert 'hx-post="/ui/changes/2/discard-items"' not in own
    assert 'data-dialog-open="discard-change-set-2-dialog"' not in own
    before = world.services.staging.get_change_set(_root(world), 2)
    for path in ("/ui/changes/2/discard-items", "/ui/changes/2/discard", "/ui/changes/2/rebase", "/ui/changes/2/split"):
        refused = root.post(path, operation="mailbox:anna@example.org")
        assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, path
        assert "another administrator" in refused.text
    assert world.services.staging.get_change_set(_root(world), 2) == before


def test_parallel_drafts_stay_visible_as_steps_and_staging_goes_into_the_newest(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    second = world.services.staging.create_change_set(_root(world)).id
    world.services.staging.stage_change(_root(world), second, "spam.greylisting.enabled", True)
    page = browser.get("/ui/changes").text
    assert "Step 1 of 2" in page and "Step 2 of 2" in page
    assert "applied in separate steps" in page
    browser.post("/ui/aliases/set", source="info@example.org", kind="address", targets=ANNA)
    assert len(world.rows("SELECT id FROM change_sets")) == STEPS
    assert {item.logical_key for item in world.services.staging.get_change_set(_root(world), second).items} == {
        "spam.greylisting.enabled",
        "alias.info@example.org.targets",
    }


def test_without_a_starting_point_the_cart_explains_the_blocker_and_offers_one_confirmed_way(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.stage_quota()
    monkeypatch.setattr(
        world.services, "activation", SimpleNamespace(starting_point_refusal=lambda _principal: "foreign_configuration")
    )
    page = browser.get("/ui/changes").text
    assert "Changes can be staged, but not applied yet" in page
    assert "holds mailboxes or aliases that the setup did not create" in page
    assert "Use the current mail server state as the starting point" in page
    refused = browser.post("/ui/changes/1/prepare")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert 'id="apply-confirm"' not in refused.text
    assert "starting point" in refused.text
    stale = browser.post("/ui/changes/starting-point", digest="0" * 64)
    assert stale.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert not world.services.drift.is_initialized()
    browser.take_over()
    assert world.services.drift.is_initialized()
    assert "not applied yet" not in browser.get("/ui/changes").text
    assert world.rows("SELECT result FROM audit_log WHERE action = 'drift.bootstrap'")


def test_an_incomplete_or_unreadable_preview_offers_no_button(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    browser = Browser(world)
    drift = world.services.drift
    preview = BaselinePreview(
        origin="bootstrap", digest="a" * 64, read_at="now", values={"k": 1}, unknown=[], complete=False
    )
    monkeypatch.setattr(drift, "preview_baseline", lambda *_args, **_kwargs: preview)
    page = browser.get("/ui/changes").text
    assert "cannot be saved yet" in page
    assert 'hx-post="/ui/changes/starting-point"' not in page
    operator = Browser(world, "operator").get("/ui/changes").text
    assert 'hx-post="/ui/changes/starting-point"' not in operator
    assert "confirm the starting point" in operator


def test_a_removal_is_shown_with_exactly_one_confirmation_and_nothing_is_applied(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    assert browser.post("/ui/mailboxes/remove", address=ANNA, confirm_address=ANNA).status_code == HTTPStatus.OK
    cart = browser.get("/ui/changes").text
    assert "data-review-trigger" in cart and "data-focus-result" in cart
    prepared = browser.post("/ui/changes/1/prepare")
    assert prepared.status_code == HTTPStatus.OK
    assert "HX-Push-Url" not in prepared.headers and "HX-Retarget" not in prepared.headers
    assert prepared.text.count('id="apply-confirm"') == 1
    assert prepared.text.count("data-focus-result") == 1
    assert prepared.text.count('type="submit"') == 1
    assert prepared.text.count("data-apply-ready") == 1
    assert "Apply 1 change" in prepared.text and "Review and apply" not in prepared.text
    for name in ("plan_id", "content_digest", "base_revision"):
        assert f'name="{name}"' in prepared.text
    assert "Technical details" in prepared.text
    assert ANNA in world.adapter.state.mailboxes
    assert 'id="apply-confirm"' not in browser.get("/ui/changes").text


def test_a_plain_plan_is_applied_by_the_one_click_with_the_prepared_digests(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    engine = world.services.engine
    seen: dict[str, Any] = {}
    real_prepare, real_apply = engine.prepare, engine.apply

    def prepare(actor: Actor, change_set_id: int) -> Any:
        seen["package"] = real_prepare(actor, change_set_id)
        return seen["package"]

    def apply(actor: Actor, change_set_id: int, confirmation: Any) -> Any:
        seen.setdefault("confirmations", []).append(confirmation)
        return real_apply(actor, change_set_id, confirmation)

    monkeypatch.setattr(engine, "prepare", prepare)
    monkeypatch.setattr(engine, "apply", apply)
    answer = browser.post("/ui/changes/1/prepare")
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["HX-Retarget"] == "#view-body" and answer.headers["HX-Reswap"] == "outerHTML"
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == 3 * MIB
    plan = seen["package"].plan
    (confirmation,) = seen["confirmations"]
    assert (confirmation.content_digest, confirmation.base_revision, confirmation.plan_id) == (
        plan.content_digest,
        plan.base_revision,
        plan.plan_id,
    )
    assert not confirmation.risk_acknowledged
    assert 'id="changes-result-1"' not in answer.text and "Nothing staged" in answer.text
    assert 'id="apply-confirm"' not in answer.text and "Apply 1 change" not in answer.text
    assert _toast(answer)["kind"] == "success"


def test_a_plan_changed_between_the_check_and_the_apply_is_refused_not_applied(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    real_prepare = world.services.engine.prepare

    def prepare_then_change(actor: Actor, change_set_id: int) -> Any:
        package = real_prepare(actor, change_set_id)
        browser.stage_quota(5)
        return package

    monkeypatch.setattr(world.services.engine, "prepare", prepare_then_change)
    answer = browser.post("/ui/changes/1/prepare")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _toast(answer)["kind"] == "error"
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB
    assert "Review and apply" in browser.get("/ui/changes").text


def test_refused_domain_removal_leaves_an_empty_cart_that_can_be_checked_and_reused(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    refused = browser.post("/ui/domains/remove", domain="unmanaged.example", confirm_domain="unmanaged.example")
    assert "domain_not_managed" in str(world.rows("SELECT result FROM audit_log"))
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Nothing staged" in browser.get("/ui/changes").text
    assert not world.services.staging.get_change_set(_root(world), 1).items
    with monkeypatch.context() as patch:

        def unavailable() -> None:
            pytest.fail("An empty draft must not probe DMS")

        patch.setattr(world.services.detector, "detect", unavailable)
        for _ in range(2):
            checked = browser.post("/ui/changes/1/prepare")
            assert checked.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
            assert "the change set contains no change" in checked.text
            assert 'id="apply-confirm"' not in checked.text
    browser.stage_quota()
    assert browser.review()["plan_id"]
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB


def test_the_confirmation_applies_the_reviewed_plan_to_the_simulation_only(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    fields = browser.review()
    answer = browser.post("/ui/changes/1/confirm", **fields)
    assert answer.status_code == HTTPStatus.OK
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == 3 * MIB
    assert "Nothing staged" in answer.text
    assert answer.text.count("data-focus-target") == 1
    assert 'tabindex="-1" data-focus-target' in answer.text
    assert _toast(answer)["kind"] == "success"
    assert "ui-notification-success" not in answer.text
    assert _toast(answer)["text"] == "1 change applied and verified."
    for hidden in ("Changes applied", "Every change was applied", "Result of the changes by", "changes-result-1"):
        assert hidden not in answer.text
    # The run stays reachable through the recent changes row: journal, run times and execution plan.
    history = answer.text[answer.text.index("Recent changes") :]
    for expected in (f"Set quota of {ANNA} to 3 MiB", "Applied", "Journal", "Execution plan"):
        assert expected in history
    page = browser.get("/ui/changes").text
    assert "Nothing staged" in page and "changes-empty-title" not in page
    assert page.count('class="panel"') == 1 and 'id="changes-history"' in page
    assert "changes-result-1" not in browser.get("/ui/changes/results").text
    audit = [row["action"] for row in world.rows("SELECT action FROM audit_log")]
    assert "apply.confirm" in audit or "apply.finalize" in audit


@pytest.mark.parametrize("tamper", ["content_digest", "base_revision", "plan_id"])
def test_a_confirmation_bound_to_another_plan_executes_nothing(world: ApiWorld, tamper: str) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    fields = browser.review()
    fields[tamper] = "1234" if tamper != "base_revision" else "99"
    answer = browser.post("/ui/changes/1/confirm", **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _toast(answer)["kind"] == "error"
    assert "ui-notification-error" not in answer.text
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB


def test_a_changed_cart_voids_the_shown_confirmation(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    fields = browser.review()
    browser.stage_quota(5)
    answer = browser.post("/ui/changes/1/confirm", **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB
    fresh = browser.review()
    assert browser.post("/ui/changes/1/confirm", **fresh).status_code == HTTPStatus.OK
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == 5 * MIB


@pytest.mark.usefixtures("legacy_container_recreate")
def test_mixed_apply_classes_are_explained_and_offered_as_two_visible_steps(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    world.services.staging.stage_change(_root(world), 1, "services.opendmarc.enabled", True)
    answer = browser.post("/ui/changes/1/prepare")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Apply in two steps" in answer.text
    assert "Step 1 applies the other changes" in answer.text
    moved = browser.post("/ui/changes/1/split")
    assert moved.status_code == HTTPStatus.OK
    assert "Step 1 of 2" in moved.text and "Step 2 of 2" in moved.text
    assert "two steps" in _toast(moved)["text"]
    assert [item.logical_key for item in world.services.staging.get_change_set(_root(world), 2).items] == [
        "services.opendmarc.enabled"
    ]
    assert [item.logical_key for item in world.services.staging.get_change_set(_root(world), 1).items] == [QUOTA_KEY]
    assert browser.post("/ui/changes/1/prepare").status_code == HTTPStatus.OK
    assert "Recreate" not in moved.text or "DMS container" in moved.text


@pytest.mark.usefixtures("legacy_container_recreate")
def test_split_rolls_back_when_removing_an_original_change_fails(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = _root(world)
    staging = world.services.staging
    for key in ("services.opendmarc.enabled", "services.rspamd.enabled"):
        staging.stage_change(actor, 1, key, True)
    original = staging.get_change_set(actor, 1)
    discard = staging.discard_change
    calls = 0

    def fail_second_removal(actor, change_set_id, item_id):
        nonlocal calls
        calls += 1
        if calls == len(original.items) - 1:
            message = "Injected failure"
            raise ValueError(message)
        discard(actor, change_set_id, item_id)

    monkeypatch.setattr(staging, "discard_change", fail_second_removal)
    assert browser.post("/ui/changes/1/split").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert staging.get_change_set(actor, 1) == original
    assert not world.rows("SELECT id FROM change_sets WHERE id = 2")


@pytest.mark.parametrize(("denied", "result"), [(False, "rejected: item_not_found"), (True, "denied")])
@pytest.mark.usefixtures("legacy_container_recreate")
def test_split_records_refusal_after_rollback(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, denied: bool, result: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = _root(world)
    staging = world.services.staging
    for key in ("services.opendmarc.enabled", "services.rspamd.enabled"):
        staging.stage_change(actor, 1, key, True)
    original = staging.get_change_set(actor, 1)
    before = world.rows("SELECT * FROM audit_log")
    discard = staging.discard_change
    calls = 0

    def refuse_second_removal(actor, change_set_id, item_id):
        nonlocal calls
        calls += 1
        if calls == len(original.items) - 1:
            discard(Actor("viewer") if denied else actor, change_set_id, item_id if denied else -1)
        else:
            discard(actor, change_set_id, item_id)

    monkeypatch.setattr(staging, "discard_change", refuse_second_removal)
    assert browser.post("/ui/changes/1/split").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert staging.get_change_set(actor, 1) == original
    assert not world.rows("SELECT id FROM change_sets WHERE id = 2")
    after = world.rows("SELECT * FROM audit_log")
    assert len(after) == len(before) + 1
    assert after[-1]["action"] == "changeset.discard_change"
    assert after[-1]["result"] == result
    assert after[-1]["change_set_id"] == 1


def test_an_overlapping_change_blocks_review_with_a_clear_message(world: ApiWorld) -> None:
    root, second = Browser(world), Browser(world, "second")
    root.take_over()
    root.stage_quota(3)
    second.stage_quota(7)
    page = root.get("/ui/changes").text
    assert "Review and apply stay blocked" in page and "wait until the other change set is completed" in page
    refused = root.post("/ui/changes/1/prepare")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "cannot be reviewed or applied yet" in _toast(refused)["text"]


def test_a_stale_base_revision_is_explained_and_offers_the_update(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = _root(world)
    world.services.drift.adopt_actual_state(actor, world.services.drift.preview_baseline(actor).digest)
    page = browser.get("/ui/changes").text
    assert "Outdated revision" in page and "Update to the latest state" in page
    assert 'hx-post="/ui/changes/1/rebase"' in page
    assert browser.post("/ui/changes/1/rebase").status_code == HTTPStatus.OK
    assert "Outdated revision" not in browser.get("/ui/changes").text


def _backup_stack(tmp_path: Path) -> tuple[Database, BackupService]:
    database = Database(tmp_path / "state.db")
    initialize_schema(database)
    config = BackupConfig(tmp_path / "backups", KeyRing(EncryptionKey.from_text(KEY_TEXT)), "0.1.0")
    return database, BackupService(database, config)


@pytest.mark.usefixtures("legacy_container_recreate")
def test_container_recreate_waits_for_the_external_apply_and_is_not_effective(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, backup = _backup_stack(tmp_path)
    world = build_world(
        {ANNA: MIB}, users={"viewer": Role.READ_ONLY}, parts=ServiceParts(backup=backup), database=database
    )
    browser = Browser(world)
    browser.take_over()
    actor = _root(world)
    world.services.staging.create_change_set(actor)
    world.services.staging.stage_change(actor, 1, "services.opendmarc.enabled", True)
    review = browser.post("/ui/changes/1/prepare")
    assert "not effective until the container is recreated" in review.text
    assert 'name="risk_acknowledged"' in review.text
    assert review.text.count('id="apply-confirm"') == 1 and "Changes applied" not in review.text
    unconfirmed = browser.post("/ui/changes/1/confirm", **browser.review())
    assert unconfirmed.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    answer = browser.post("/ui/changes/1/confirm", risk_acknowledged="1", **browser.review())
    assert answer.status_code == HTTPStatus.OK
    assert "not effective yet" in answer.text
    calls: list[str] = []
    for name in ("read_state", "run_operation"):
        original = getattr(world.services.adapter, name)
        monkeypatch.setattr(
            world.services.adapter, name, lambda *a, _n=name, _o=original, **k: (calls.append(_n), _o(*a, **k))[1]
        )
    page = browser.get("/ui/changes").text
    assert browser.get("/ui/changes/results").status_code == HTTPStatus.OK
    assert calls == []
    for expected in (
        "Saved, not effective yet",
        "still runs with the old settings",
        "Awaiting external apply",
        "Not effective yet",
        "Export variables",
        "Check running configuration",
    ):
        assert expected in page
    for promised in ("Changes applied", "Every change was applied", "<span>Verified</span>"):
        assert promised not in page
    viewer = Browser(world, "viewer").get("/ui/changes").text
    assert "Saved, not effective yet" in viewer and "Export variables" not in viewer
    assert "Check running configuration" not in viewer
    waiting = browser.post("/ui/changes/1/verify-external", reported_applied="false")
    assert waiting.status_code == HTTPStatus.OK
    toast = _toast(waiting)
    assert toast["kind"] == "warning"
    assert toast["text"] == (
        "The changes are not effective yet. Apply the export and recreate the mailserver using the instructions below."
    )
    assert "POSTFIX_" not in toast["text"]
    assert world.services.staging.get_change_set(actor, 1).status == "awaiting_external_apply"
    state = browser.client.get("/api/v1/change-sets/1/awaiting")
    assert state.status_code == HTTPStatus.OK
    assert state.json()["running_matches_export"] is False
    world.adapter.simulate_recreate()
    done = browser.post("/ui/changes/1/verify-external", reported_applied="true")
    assert "running configuration matches the export" in _toast(done)["text"]
    assert world.services.staging.get_change_set(actor, 1).status == "succeeded"
    assert "Changes applied" in browser.get("/ui/changes/results").text


def _faulty_world() -> tuple[ApiWorld, FaultyAdapter]:
    adapter = FaultyAdapter(SimulatedDmsAdapter())
    adapter.inner.state.mailboxes[ANNA] = {"password_hash": "$6$seed$hash", "quota_bytes": MIB}
    return build_world(parts=ServiceParts(adapter=adapter), users={"viewer": Role.READ_ONLY}), adapter


def _partial_apply(world: ApiWorld, adapter: FaultyAdapter) -> tuple[Browser, str]:
    """Apply two aliases of which the second one fails with one click; returns the browser and the answer."""
    browser = Browser(world)
    browser.take_over()
    for source in ("info@example.org", "sales@example.org"):
        assert browser.post("/ui/aliases/set", source=source, kind="address", targets=ANNA).status_code == HTTPStatus.OK

    def fail_the_following_alias(operation: str) -> None:
        if operation == "set-alias":
            adapter.fail.add("set-alias")

    adapter.after_run = fail_the_following_alias
    answer = browser.post("/ui/changes/1/prepare")
    adapter.after_run = None
    adapter.fail.clear()
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["HX-Retarget"] == "#view-body"
    return browser, answer.text


def test_a_partial_apply_names_every_outcome_and_the_next_step_and_repeats_nothing() -> None:
    world, adapter = _faulty_world()
    browser, answer = _partial_apply(world, adapter)
    assert world.services.staging.get_change_set(_root(world), 1).status == "partial"
    for expected in (
        "Changes partly applied",
        "Create alias info@example.org",
        "Create alias sales@example.org",
        "<span>Verified</span>",
        "Failed",
        "not repeated automatically",
        "Nothing was undone",
        "What to do next",
        'hx-post="/ui/changes/1/reverify"',
        'href="#changes-deviations"',
    ):
        assert expected in answer
    assert "Nothing staged" in answer
    executed = list(adapter.executed)
    assert "Changes partly applied" in browser.get("/ui/changes").text
    assert list(adapter.executed) == executed
    journal = len(world.rows("SELECT id FROM execution_journals"))
    checked = browser.post("/ui/changes/1/reverify")
    assert checked.status_code == HTTPStatus.OK
    assert "Nothing was executed again" in _toast(checked)["text"]
    assert "ui-notification-warning" not in checked.text.split('id="changes-results"')[0]
    assert list(adapter.executed) == executed
    added = world.rows("SELECT step FROM execution_journals ORDER BY id")[journal:]
    assert added and {row["step"] for row in added} == {"reverify"}
    assert world.services.staging.get_change_set(_root(world), 1).status == "partial"
    assert Browser(world, "viewer").get("/ui/changes").text.count('hx-post="/ui/changes/1/reverify"') == 0
    viewer = Browser(world, "viewer")
    assert viewer.post("/ui/changes/1/reverify").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert viewer.post("/ui/changes/1/verify-external", reported_applied="true").status_code == (
        HTTPStatus.UNPROCESSABLE_ENTITY
    )
    audited = world.rows("SELECT result FROM audit_log WHERE action = 'apply.reverify'")
    assert [row["result"] for row in audited].count("mismatch") == 1


def test_a_running_apply_shows_its_progress_to_every_other_tab() -> None:
    world, adapter = _faulty_world()
    runner = Browser(world)
    runner.take_over()
    for source in ("info@example.org", "sales@example.org"):
        runner.post("/ui/aliases/set", source=source, kind="address", targets=ANNA)
    fields = runner.review()
    confirming = Browser(world)
    answers: list[str] = []
    adapter.gate = "set-alias"
    thread = threading.Thread(target=lambda: answers.append(confirming.post("/ui/changes/1/confirm", **fields).text))
    thread.start()
    try:
        assert adapter.entered.wait(timeout=10)
        page = Browser(world, "viewer").get("/ui/changes/results").text
        assert "Applying changes" in page and "steps are done" in page
        rows = page[page.index("<tbody>") :]
        assert rows.count("<span>Applying</span>") == 1 and rows.count("<span>Pending</span>") == 1
        assert 'role="status"' in page
    finally:
        adapter.gate = None
        adapter.release.set()
        thread.join(timeout=20)
    assert "changes-result-1" not in answers[0] and "Recent changes" in answers[0]
    assert "Applying changes" not in Browser(world).get("/ui/changes/results").text


def test_a_partial_result_stays_in_front_until_a_later_apply_succeeded_and_then_moves_to_the_history() -> None:
    world, adapter = _faulty_world()
    browser, _ = _partial_apply(world, adapter)
    browser.stage_quota()
    unchanged = browser.get("/ui/changes/results").text
    assert "Changes partly applied" in unchanged and "Recent changes" not in unchanged
    assert browser.post("/ui/changes/2/confirm", **browser.review(2)).status_code == HTTPStatus.OK
    page = browser.get("/ui/changes/results").text
    assert page.count("Changes partly applied") == 0 and "Result of the changes by" not in page
    history = page[page.index("Recent changes") :]
    assert "Partially applied" in history and "<summary>2 changes</summary>" in history
    assert "Create alias sales@example.org" in history


def test_the_history_is_newest_first_bounded_and_skips_a_cart_that_was_only_removed(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    for number in range(HISTORY_ROWS + 2):
        reset_route_limits(world.app)  # more confirms than the 10/minute budget
        browser.stage_quota(number + 2)
        assert (
            browser.post(f"/ui/changes/{number + 1}/confirm", **browser.review(number + 1)).status_code == HTTPStatus.OK
        )
    browser.stage_quota(40)
    assert browser.post(f"/ui/changes/{HISTORY_ROWS + 3}/discard").status_code == HTTPStatus.OK
    page = browser.get("/ui/changes/results").text
    history = page[page.index("Recent changes") :]
    assert history.count("<summary>1 change</summary>") == HISTORY_ROWS
    assert "Discarded" not in history
    assert "Result of the changes by" not in page


def test_a_conflicted_set_offers_the_update_to_its_owner_only(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    world.services.database.execute("UPDATE change_sets SET status = 'conflicted' WHERE id = 1")
    page = browser.get("/ui/changes/results").text
    assert "Changes not applied" in page and "Update to the latest state" in page
    assert 'hx-post="/ui/changes/1/rebase"' in page
    other = Browser(world, "second")
    assert 'hx-post="/ui/changes/1/rebase"' not in other.get("/ui/changes/results").text
    assert other.post("/ui/changes/1/rebase").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert browser.post("/ui/changes/1/rebase").status_code == HTTPStatus.OK
    assert world.services.staging.get_change_set(_root(world), 1).status == "staged"
    assert "Review and apply" in browser.get("/ui/changes").text


def test_results_follow_the_permission_to_view(world: ApiWorld) -> None:
    admin = Browser(world)
    admin.take_over()
    admin.stage_quota()
    admin.post("/ui/changes/1/confirm", **admin.review())
    viewer = Browser(world, "viewer").get("/ui/changes").text
    assert "Changes applied" not in viewer and "Recent changes" in viewer
    assert "/reverify" not in viewer and "verify-external" not in viewer


@pytest.mark.usefixtures("legacy_container_recreate")
def test_the_cart_names_effects_notes_and_dependencies_without_changing_dms(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    assert browser.post("/ui/mailboxes/remove", address=ANNA, confirm_address=ANNA).status_code == HTTPStatus.OK
    actor = _root(world)
    world.services.staging.stage_change(actor, 1, "spam.learning.auto.enabled", True)
    world.services.staging.stage_change(actor, 1, "services.opendmarc.enabled", True)
    page = browser.get("/ui/changes").text
    assert "mail data" in page
    assert "shared global learning database" in page
    assert "The DMS container has to be recreated" in page
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB


def test_deviations_show_both_values_and_the_decisions_that_replace_nothing(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    assert "differs from the saved configuration" not in browser.get("/ui/changes").text
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    page = browser.get("/ui/changes").text
    for expected in (f"Quota of {ANNA}", "1 MiB", "99 B", "Restore", "Keep", "Use the mail server&#39;s values"):
        assert expected in page
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == DRIFTED_QUOTA


def test_restoring_a_deviation_lands_in_the_own_cart_and_keeping_needs_a_reason(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    refused = browser.post("/ui/changes/deviations/keep", key=QUOTA_KEY, reason="")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    kept = browser.post("/ui/changes/deviations/keep", key=QUOTA_KEY, reason="Intended by operations")
    assert kept.status_code == HTTPStatus.OK
    assert "Intended by operations" in kept.text
    assert _toast(kept)["kind"] == "success"
    restored = browser.post("/ui/changes/deviations/restore", keys=QUOTA_KEY)
    assert restored.status_code == HTTPStatus.OK
    triggers = json.loads(restored.headers["HX-Trigger"])
    assert triggers["pending-changed"] is True and triggers["dms-toast"]["kind"] == "success"
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == DRIFTED_QUOTA
    assert f"Set quota of {ANNA} to 1 MiB" in browser.get("/ui/changes").text
    assert len(world.rows("SELECT id FROM change_sets")) == 1


def test_adopting_the_mail_servers_values_is_bound_to_the_shown_state(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    page = browser.get("/ui/changes").text
    digest = re.search(r'hx-post="/ui/changes/deviations/adopt".*?name="digest" value="([0-9a-f]+)"', page, re.DOTALL)
    assert digest is not None
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = 5
    answer = browser.post("/ui/changes/deviations/adopt", digest=digest.group(1))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_controls_without_permission_are_not_rendered_and_actions_are_refused(world: ApiWorld) -> None:
    admin = Browser(world)
    admin.take_over()
    admin.stage_quota()
    world.adapter.state.mailboxes["bert@example.org"]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    viewer = Browser(world, "viewer")
    page = viewer.get("/ui/changes").text
    assert QUOTA_KEY.split(".")[1] in page
    for absent in ('hx-post="/ui/changes/1/prepare"', "/discard-items", "deviations/restore", "deviations/adopt"):
        assert absent not in page
    assert "Review and apply" not in page
    for path in (
        "/ui/changes/1/prepare",
        "/ui/changes/1/discard-items",
        "/ui/changes/deviations/restore",
        "/ui/changes/deviations/adopt",
        "/ui/changes/deviations/keep",
    ):
        refused = viewer.post(
            path, operation="mailbox:anna@example.org", keys=QUOTA_KEY, digest="0", key=QUOTA_KEY, reason="x"
        )
        assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, path
    operator = Browser(world, "operator")
    own = operator.get("/ui/changes").text
    assert "Review and apply" not in own and "reviews and applies" in own
    operator.stage_quota(9)
    assert operator.post("/ui/changes/1/prepare").status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert (
        operator.post("/ui/changes/1/discard-items", operation=f"mailbox:{ANNA}").status_code
        == HTTPStatus.UNPROCESSABLE_ENTITY
    )


def test_the_templates_have_no_inline_script_style_or_external_reference() -> None:
    for name in BODIES:
        source = (TEMPLATES / f"{name}.html").read_text(encoding="utf-8")
        assert not re.search(r"<script\b", source, re.IGNORECASE)
        assert not re.search(r"<style\b|\sstyle\s*=", source, re.IGNORECASE)
        assert not re.search(r"https?://", source)


def test_the_changes_view_refreshes_only_from_events_never_on_a_timer(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    triggers = []
    for path in ("/ui/changes", "/ui/changes/cart", "/ui/changes/results", "/ui/changes/deviations"):
        text = browser.get(path).text
        triggers += re.findall(r'hx-trigger="([^"]*)"', text)
    assert triggers
    for trigger in triggers:
        assert "every" not in trigger and "load" not in trigger
        assert all(part.strip().startswith(("dms-", "pending-changed")) for part in trigger.split(","))
    assert "setInterval" not in browser.get("/ui/changes").text
    layout = TEMPLATES.parent / "layout"
    for source in [*(TEMPLATES / f"{name}.html" for name in BODIES), layout / "page.html", layout / "pending.html"]:
        text = source.read_text(encoding="utf-8")
        assert not re.search(r"hx-trigger=\"[^\"]*\bevery\b|setInterval|dms-live-poll", text), source.name


EVENT_NAMES = {"changes.pending", "apply.progress", "drift.changed", "dashboard.changed"}


def _hints(world: ApiWorld, action: Callable[[], object]) -> set[str]:
    """The invalidation hint names that one user action publishes."""
    names: list[str] = []
    world.services.notifications.bind(names.append)
    action()
    return set(names)


def test_every_change_action_publishes_its_invalidation_hint_with_names_only(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    assert "changes.pending" in _hints(world, browser.stage_quota)
    assert "changes.pending" in _hints(
        world, lambda: browser.post("/ui/mailboxes/create", address="carl@example.org", password=PASSWORD)
    )
    token = group_changes(world.services.staging.get_change_set(_root(world), 1).items)[0].token
    assert "changes.pending" in _hints(world, lambda: browser.post("/ui/changes/1/discard-items", operation=token))
    browser.stage_quota()
    seen = _hints(world, lambda: browser.post("/ui/changes/1/prepare"))
    assert {"apply.progress", "changes.pending"} <= seen
    assert "apply.progress" in _hints(world, lambda: browser.post("/ui/changes/1/reverify"))
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    assert "drift.changed" in _hints(
        world, lambda: browser.post("/ui/changes/deviations/keep", key=QUOTA_KEY, reason="Intended")
    )
    assert "changes.pending" in _hints(world, lambda: browser.post("/ui/changes/deviations/restore", keys=QUOTA_KEY))
    assert "changes.pending" in _hints(world, lambda: browser.post("/ui/changes/2/discard"))
    everything = _hints(world, lambda: [browser.stage_quota(), browser.post("/ui/changes/2/prepare")])
    assert everything <= EVENT_NAMES
    assert all(PASSWORD not in name and "@" not in name for name in everything)


def test_history_of_reads_the_journal_without_executing_anything(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    browser.post("/ui/changes/1/confirm", **browser.review())
    history = world.services.engine.history_of(_root(world), 1)
    assert history.status == "succeeded"
    assert history.run_state == "finished"
    assert history.plan is not None
    assert [step.status for step in history.steps] == ["verified"] * len(history.plan.steps)
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == 3 * MIB


def test_the_bell_is_a_counter_and_a_direct_link_to_the_cart(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    empty = browser.get("/ui/fragments/pending-changes").text
    assert 'href="/ui/changes"' in empty and "notification-badge" not in empty
    browser.stage_quota(2)
    menu = browser.get("/ui/fragments/pending-changes").text
    assert 'href="/ui/changes"' in menu
    assert 'aria-label="Pending changes: 1"' in menu
    assert '<span class="notification-badge" aria-hidden="true">1</span>' in menu
    for gone in ("<details", "Staged · not applied yet", "pending-popover", "hx-post", "<button"):
        assert gone not in menu


def test_the_navigation_has_one_entry_for_changes(world: ApiWorld) -> None:
    page = Browser(world).get("/ui/dashboard").text
    assert re.findall(r'<a[^>]*href="/ui/changes"[^>]*>\s*<span class="material-icons"[^>]*>layers', page)
    assert "Changes</p>" not in page
    for gone in ("Configuration Review", "Apply Status", "Configuration Drift", 'href="/ui/apply-status"'):
        assert gone not in page


def test_the_abolished_review_drift_and_plan_routes_are_gone(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    for path in (
        "/ui/changes/1",
        "/ui/changes/1/diff",
        "/ui/changes/1/apply",
        "/ui/changes/1/progress",
        "/ui/apply-status",
        "/ui/apply",
        "/ui/drift",
    ):
        assert browser.client.get(path, follow_redirects=False).status_code == HTTPStatus.NOT_FOUND, path
    for path in ("/ui/changes/1/plan", "/ui/changes/1/discard-item", "/ui/drift/initialize", "/ui/drift/restore"):
        assert browser.post(path).status_code in {HTTPStatus.NOT_FOUND, HTTPStatus.METHOD_NOT_ALLOWED}, path


def _toast(response: Any) -> dict[str, str]:
    return json.loads(response.headers["HX-Trigger"])["dms-toast"]


def test_management_restore_needs_reauthentication_and_takes_a_safety_backup(tmp_path: Path) -> None:
    database, backup = _backup_stack(tmp_path)
    browser = Browser(build_world({ANNA: MIB}, parts=ServiceParts(backup=backup), database=database))
    assert "created and verified" in _toast(browser.post("/ui/system/backup"))["text"]
    file = next(path.name for path in (tmp_path / "backups").glob("*.dmsbak"))
    page = browser.get("/ui/system").text
    assert "I confirm that the current management data is replaced." not in page
    unproven = _toast(browser.post("/ui/system/backup/restore", file=file))
    assert "Confirm this action with your current password." in unproven["text"]
    padded = _toast(browser.post("/ui/system/backup/restore", file=file, reauth_password=f" {LOGIN} "))
    assert "restored" not in padded["text"]
    restored = _toast(browser.post("/ui/system/backup/restore", file=file, reauth_password=LOGIN))
    assert "restored" in restored["text"]
    assert len(list((tmp_path / "backups").glob("*.dmsbak"))) == SAFETY_PLUS_ORIGINAL


def test_a_restore_with_a_failed_metric_part_is_shown_as_partial_not_as_restored(tmp_path: Path) -> None:
    database, backup = _backup_stack(tmp_path)
    backup.attach_metrics(MetricStore(tmp_path / "tsdb"))
    browser = Browser(build_world({ANNA: MIB}, parts=ServiceParts(backup=backup), database=database))
    browser.post("/ui/system/backup")
    artifact = next((tmp_path / "backups").glob("*.dmsbak"))
    sidecar = artifact.with_name(artifact.name + ".tsdb")
    sidecar.write_bytes(sidecar.read_bytes()[:-5] + b"xxxxx")
    response = browser.post("/ui/system/backup/restore", file=artifact.name, reauth_password=LOGIN)
    assert response.status_code == HTTPStatus.OK
    toast = _toast(response)
    assert toast["kind"] == "warning"
    assert "ui-notification-warning" not in response.text
    assert toast["text"] == (
        "Management data was restored, but the metrics data was not. All sessions ended; sign in again."
    )
    assert "metrics:" not in toast["text"]
    assert "safety backup" not in toast["text"]
    protocol = next((tmp_path / "backups").glob("restore-protocol-*.json"))
    record = json.loads(protocol.read_text(encoding="utf-8"))
    assert record["result"] == "partial"
    assert any(note.startswith("metrics:") for note in record["notes"])


SEVERAL_HUNDRED = 400


def test_removing_a_domain_with_several_hundred_objects_stages_and_plans_them_all_in_the_right_order() -> None:
    world = build_world(mailboxes={f"m{index:04d}@big.example": None for index in range(SEVERAL_HUNDRED)} | {ANNA: MIB})
    for index in range(SEVERAL_HUNDRED // 4):
        world.adapter.state.aliases[("address", f"a{index:04d}@big.example")] = [f"m{index:04d}@big.example"]
    world.services.drift.refresh_snapshot()
    browser = Browser(world)
    browser.take_over()
    answer = browser.post("/ui/domains/remove", domain="big.example", confirm_domain="big.example")
    assert answer.status_code == HTTPStatus.OK
    items = world.services.staging.get_change_set(_root(world), 1).items
    assert len(items) == SEVERAL_HUNDRED + SEVERAL_HUNDRED // 4 + 1
    cart = browser.get("/ui/changes").text
    assert f"m{SEVERAL_HUNDRED - 1:04d}@big.example" in cart
    package = world.services.engine.prepare(_root(world), 1)
    assert package.plan is not None, package
    steps = [step.operation for step in package.plan.steps]
    assert steps == ["delete-alias"] * (SEVERAL_HUNDRED // 4) + ["delete-mailbox"] * SEVERAL_HUNDRED


NOT_CONNECTED = {
    "not_connected": (
        ReadinessFacts(adapter_selected=True, dms_reachable=False, version_confirmed=True),
        "Mail server not connected",
        "Unavailable",
    ),
    "version_checking": (
        ReadinessFacts(adapter_selected=True, version_confirmed=False, version_lock="checking"),
        "Mail server version not confirmed",
        "Analyzing",
    ),
    "version_not_confirmed": (
        ReadinessFacts(adapter_selected=True, version_confirmed=False, version_lock="behavior_mismatch"),
        "Mail server version not confirmed",
        "Unknown",
    ),
    "no_adapter": (ReadinessFacts(adapter_selected=False), "No adapter for this mail server", "Failed"),
}
NOTICE_ID = "changes-connection-notice"


def _disconnect(world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str) -> tuple[str, str, str]:
    facts, title, badge = NOT_CONNECTED[case]
    signal = connection(facts)
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    monkeypatch.setattr(world.services.staging, "_connection", lambda: signal)
    return signal.reason, title, badge


def _button(page: str, label: str) -> str:
    """The opening tag and content of the first button or form submit that carries the label."""
    pieces = page.split("<button")[1:]
    return next(piece.split("</button>")[0] for piece in pieces if label in piece.split("</button>")[0])


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_the_cart_shows_the_shared_notice_first_and_disables_review_and_update_with_the_reason(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = _root(world)
    world.services.drift.adopt_actual_state(actor, world.services.drift.preview_baseline(actor).digest)
    reason, title, badge = _disconnect(world, monkeypatch, case)
    for path in ("/ui/changes", "/ui/changes/cart"):
        page = browser.get(path).text
        notice = page.split(f'id="{NOTICE_ID}"', 1)[1].split("</section>")[0]
        assert title in notice and badge in notice and reason in notice
        assert page.index(NOTICE_ID) < page.index("Your changes")
        for label in ("Review and apply", "Update to the latest state"):
            button = _button(page, label)
            assert " disabled" in button and f'aria-describedby="{NOTICE_ID}"' in button
    assert NOTICE_ID not in browser.get("/ui/changes/deviations").text


def test_the_cart_has_no_notice_and_enabled_controls_while_the_dms_is_connected(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    page = browser.get("/ui/changes").text
    assert NOTICE_ID not in page
    assert " disabled" not in _button(page, "Review and apply")
    assert "aria-describedby" not in _button(page, "Review and apply")


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_results_and_deviations_disable_their_controls_with_the_reason(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    database = world.services.database
    _disconnect(world, monkeypatch, case)
    for status, labels in (
        ("conflicted", ("Update to the latest state",)),
        ("failed", ("Check again",)),
        ("awaiting_external_apply", ("Check running configuration",)),
    ):
        database.execute("UPDATE change_sets SET status = ? WHERE id = 1", (status,))
        page = browser.get("/ui/changes/results").text
        for label in labels:
            button = _button(page, label)
            assert " disabled" in button and f'aria-describedby="{NOTICE_ID}"' in button, status
    assert NOTICE_ID in browser.get("/ui/changes").text


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_the_server_refuses_review_apply_update_and_checks_without_a_connection(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    fields = browser.review()
    before = world.services.staging.get_change_set(_root(world), 1).status
    _disconnect(world, monkeypatch, case)
    requests = (
        ("/ui/changes/1/prepare", {}),
        ("/ui/changes/1/confirm", fields),
        ("/ui/changes/1/rebase", {}),
        ("/ui/changes/1/reverify", {}),
        ("/ui/changes/1/verify-external", {"reported_applied": "true"}),
    )
    for path, form in requests:
        answer = browser.post(path, **form)
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, path
        assert _toast(answer)["text"] == ERROR_TEXT["dms_not_connected"], path
    assert world.services.staging.get_change_set(_root(world), 1).status == before
    assert not world.rows("SELECT id FROM execution_journals")


def test_a_confirmation_rendered_after_the_connection_dropped_is_disabled_with_the_reason(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    assert browser.post("/ui/mailboxes/remove", address=ANNA, confirm_address=ANNA).status_code == HTTPStatus.OK
    down = connection(NOT_CONNECTED["not_connected"][0])
    up = connection(ReadinessFacts(adapter_selected=True, dms_reachable=True, version_confirmed=True))
    state = {"signal": up}
    monkeypatch.setattr(world.services, "dms_connection", lambda: down)
    monkeypatch.setattr(world.services.staging, "_connection", lambda: state["signal"])
    prepare = world.services.engine.prepare

    def prepare_then_drop(*args: Any, **kwargs: Any) -> Any:
        package = prepare(*args, **kwargs)
        state["signal"] = down
        return package

    monkeypatch.setattr(world.services.engine, "prepare", prepare_then_drop)
    review = browser.post("/ui/changes/1/prepare")
    assert review.status_code == HTTPStatus.OK
    button = _button(review.text, "Apply 1 change")
    assert " disabled" in button and f'aria-describedby="{NOTICE_ID}"' in button


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_the_baseline_without_a_connection_is_the_analyzing_badge_and_no_read_error(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    preview = BaselinePreview(
        origin="bootstrap", digest="a" * 64, read_at="now", values={"k": 1}, unknown=[], complete=False
    )
    monkeypatch.setattr(world.services.drift, "preview_baseline", lambda *_args, **_kwargs: preview)
    _disconnect(world, monkeypatch, case)
    page = browser.get("/ui/changes").text
    section = page.split('id="changes-starting-point"', 1)[1].split("</section>")[0]
    assert "data-pending-page" in section and "Analyzing" in section
    for old in ("Not ready to save", "cannot be saved yet", "could not be read completely", "is being read"):
        assert old not in section
    assert 'hx-post="/ui/changes/starting-point"' not in page


def test_an_unreadable_baseline_without_a_connection_is_also_only_the_badge(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise DriftError("actual_unreadable", "The mail server could not be read.")

    monkeypatch.setattr(world.services.drift, "preview_baseline", unreadable)
    _disconnect(world, monkeypatch, "not_connected")
    section = Browser(world).get("/ui/changes").text.split('id="changes-starting-point"', 1)[1].split("</section>")[0]
    assert "data-pending-page" in section and "Not ready to save" not in section


def test_a_genuine_read_error_of_a_connected_dms_keeps_the_read_error_text(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview = BaselinePreview(
        origin="bootstrap", digest="a" * 64, read_at="now", values={"k": 1}, unknown=[], complete=False
    )
    monkeypatch.setattr(world.services.drift, "preview_baseline", lambda *_args, **_kwargs: preview)
    page = Browser(world).get("/ui/changes").text
    section = page.split('id="changes-starting-point"', 1)[1].split("</section>")[0]
    assert "Not ready to save" in section and "could not be read completely" in section
    assert "data-pending-page" not in section and NOTICE_ID not in page


def _wait_for_the_mail_server(world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """Both signals: the page one for the notice and the staging one that derives the blocked state."""
    signal = connection(NOT_CONNECTED[case][0])
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    monkeypatch.setattr(world.services.staging, "_connection", lambda: signal)


WAITING = "Waiting for the mail server"


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_a_staged_set_is_marked_as_waiting_for_the_mail_server_with_one_status_word(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    assert WAITING not in browser.get("/ui/changes").text
    _wait_for_the_mail_server(world, monkeypatch, case)
    for path in ("/ui/changes", "/ui/changes/cart"):
        page = browser.get(path).text
        marker = page.split('id="changes-set-1-waiting"', 1)[1].split("</p>")[0]
        assert WAITING in marker and "Unavailable" in marker
        assert page.count(WAITING) == 1
    assert world.services.staging.get_change_set(_root(world), 1).status == "staged"


def test_a_set_with_only_manager_owned_changes_is_not_marked_as_waiting(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    root = _root(world)
    owned = world.services.staging.create_change_set(root)
    world.services.staging.stage_change(root, owned.id, KEY_METRICS_RAW_DAYS, RAW_DAYS)
    _wait_for_the_mail_server(world, monkeypatch, "not_connected")
    assert WAITING not in browser.get("/ui/changes").text


def test_a_manager_owned_set_keeps_review_and_apply_usable_while_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    root = _root(world)
    owned = world.services.staging.create_change_set(root)
    world.services.staging.stage_change(root, owned.id, KEY_METRICS_RAW_DAYS, RAW_DAYS)
    _wait_for_the_mail_server(world, monkeypatch, "not_connected")
    page = browser.get("/ui/changes").text
    assert NOTICE_ID in page
    assert " disabled" not in _button(page, "Review and apply")
    answer = browser.post(f"/ui/changes/{owned.id}/prepare")
    assert "dms_not_connected" not in answer.text and answer.status_code == HTTPStatus.OK


def test_another_administrators_waiting_set_is_shown_read_only_with_the_marker(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, second = Browser(world), Browser(world, "second")
    root.take_over()
    second.stage_quota(4)
    _wait_for_the_mail_server(world, monkeypatch, "not_connected")
    page = root.get("/ui/changes").text
    assert "Staged by second" in page and WAITING in page
    assert 'hx-post="/ui/changes/1/discard-items"' not in page
    assert 'data-dialog-open="discard-change-set-1-dialog"' not in page


def _audit_results(world: ApiWorld, action: str) -> list[str]:
    rows = world.rows("SELECT action, result FROM audit_log ORDER BY id")
    return [row["result"] for row in rows if row["action"] == action]


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_a_waiting_own_set_offers_check_again_disabled_with_the_reason_and_discard(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    _wait_for_the_mail_server(world, monkeypatch, case)
    for path in ("/ui/changes", "/ui/changes/cart"):
        page = browser.get(path).text
        button = next(part for part in page.split("<button") if 'hx-post="/ui/changes/1/recheck"' in part)
        button = button.split(">")[0]
        assert "disabled" in button and f'aria-describedby="{NOTICE_ID}"' in button
        assert 'aria-label="Check again: ' in button
        assert 'data-dialog-open="discard-change-set-1-dialog"' in page and ">Discard<" in page
        assert 'hx-post="/ui/changes/1/discard"' in page


def test_check_again_in_the_gui_revalidates_a_connected_set_and_never_applies(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    answer = browser.post("/ui/changes/1/recheck")
    assert answer.status_code == HTTPStatus.OK
    assert _toast(answer)["kind"] == "success"
    assert world.services.staging.get_change_set(_root(world), 1).status == "staged"
    assert not world.rows("SELECT id FROM execution_journals")
    button = _button(browser.get("/ui/changes").text, "Check again")
    assert 'hx-post="/ui/changes/1/recheck"' in button and " disabled" not in button


@pytest.mark.parametrize("case", NOT_CONNECTED)
def test_check_again_in_the_gui_is_refused_while_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    _wait_for_the_mail_server(world, monkeypatch, case)
    answer = browser.post("/ui/changes/1/recheck")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _toast(answer)["kind"] == "error"
    assert world.services.staging.get_change_set(_root(world), 1).status == "staged"
    assert _audit_results(world, "changeset.recheck") == ["rejected: dms_not_connected"]


def test_a_waiting_set_is_discarded_in_the_gui_while_the_dms_is_not_connected(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    _wait_for_the_mail_server(world, monkeypatch, "not_connected")
    answer = browser.post("/ui/changes/1/discard")
    assert answer.status_code == HTTPStatus.OK
    assert world.services.staging.get_change_set(_root(world), 1).status == "discarded"
    assert WAITING not in browser.get("/ui/changes").text
    assert _audit_results(world, "changeset.discard") == ["success"]


def test_another_administrators_waiting_set_shows_neither_check_again_nor_discard(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, second = Browser(world), Browser(world, "second")
    root.take_over()
    second.stage_quota(4)
    _wait_for_the_mail_server(world, monkeypatch, "not_connected")
    page = root.get("/ui/changes").text
    assert WAITING in page and "recheck" not in page and ">Discard<" not in page and "Check again" not in page
