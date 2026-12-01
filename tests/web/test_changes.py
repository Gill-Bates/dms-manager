#!/usr/bin/env python3
#
# tests/web/test_changes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Configuration Review, Apply Status and Configuration Drift: review, apply, drift and reconciliation flow."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth.roles import Role
from app.container import ServiceParts
from app.db.sqlite.connection import Database
from app.db.sqlite.migrations import migrate
from app.metrics.tsdb import MetricStore
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupService
from app.services.drift import TRIGGER_VIEW
from app.services.ports import Actor
from tests.api.support import LOGIN, ORIGIN, ApiWorld, SignedInBrowser, build_world
from tests.conftest import KEY_TEXT
from tests.services.doubles import NoBackup

ANNA = "anna@example.org"
QUOTA_KEY = f"mailbox.{ANNA}.quota"
MIB = 1024 * 1024
DRIFTED_QUOTA = 99
SAFETY_PLUS_ORIGINAL = 2
TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates" / "web"
BODIES = ("changes_body", "review_body", "apply_body", "drift_body")


class Browser(SignedInBrowser):
    """The signed-in browser of the change-set tests."""

    def take_over(self) -> None:
        """The initial takeover of the Actual_State through the drift view."""
        digest = re.search(r'name="digest" value="([0-9a-f]+)"', self.get("/ui/drift").text)
        assert digest is not None
        assert self.post("/ui/drift/initialize", digest=digest.group(1)).status_code == HTTPStatus.OK

    def stage_quota(self, mebibytes: int = 3) -> None:
        assert self.post("/ui/mailboxes/quota", address=ANNA, quota_mib=str(mebibytes)).status_code == HTTPStatus.OK

    def load_plan(self, change_set: int = 1) -> dict[str, str]:
        answer = self.post(f"/ui/changes/{change_set}/plan")
        assert answer.status_code == HTTPStatus.OK
        fields = {}
        for name in ("content_digest", "base_revision", "plan_id"):
            found = re.search(rf'name="{name}" value="([^"]*)"', answer.text)
            assert found is not None, name
            fields[name] = found.group(1)
        return fields


@pytest.fixture
def world() -> ApiWorld:
    return build_world(
        mailboxes={ANNA: 1 * MIB, "bert@example.org": None},
        users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR},
    )


def test_views_need_a_session(world: ApiWorld) -> None:
    client = TestClient(world.app, base_url=ORIGIN)
    for path in ("/ui/changes", "/ui/changes/1", "/ui/changes/1/apply", "/ui/apply-status", "/ui/drift"):
        answer = client.get(path, follow_redirects=False)
        assert answer.status_code == HTTPStatus.SEE_OTHER
        assert answer.headers["location"] == "/ui/login"


def test_review_shows_old_and_new_value_class_and_dependencies_without_changing_dms(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    page = browser.get("/ui/changes/1").text
    for expected in (QUOTA_KEY, "1 MiB", "3 MiB", "runtime_change", "Runtime change; no restart", "Technical details"):
        assert expected in page
    assert "Before" in page
    assert "After" in page
    assert "Compare the current and proposed configuration." not in page
    assert 'hx-post="/ui/changes/1/prepare"' in page
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB


def test_preflight_before_the_takeover_is_refused_with_its_reason(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.stage_quota()
    answer = browser.post("/ui/changes/1/prepare")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert answer.headers["X-UI-Fragment"] == "1"
    assert "HX-Push-Url" not in answer.headers
    assert 'id="apply-confirm"' not in answer.text
    assert "Adopt the actual state" in answer.text
    assert 'role="alert"' in answer.text


def test_the_confirmation_exists_only_after_the_complete_plan_is_shown(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    prepared = browser.post("/ui/changes/1/prepare")
    assert prepared.status_code == HTTPStatus.OK
    assert prepared.headers["HX-Push-Url"] == "/ui/changes/1/apply"
    assert 'id="apply-confirm"' in prepared.text
    assert 'name="plan_id"' in prepared.text
    assert 'name="plan_read"' in prepared.text
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB
    before = browser.get("/ui/changes/1/apply").text
    assert "Load plan" in before
    assert "Confirm apply" not in before
    plan = browser.post("/ui/changes/1/plan").text
    assert "set-quota" in plan or "Execution plan" in plan
    assert 'name="plan_read"' in plan
    assert "Confirm apply" in plan


def test_apply_needs_the_read_confirmation_and_then_changes_only_the_simulation(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    browser.post("/ui/changes/1/prepare")
    fields = browser.load_plan()
    refused = browser.post("/ui/changes/1/confirm", **fields)
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "read the complete execution plan" in refused.text
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB
    negative = browser.post("/ui/changes/1/confirm", plan_read="false", **fields)
    assert negative.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB
    answer = browser.post("/ui/changes/1/confirm", plan_read="1", **fields)
    assert answer.status_code == HTTPStatus.OK
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == 3 * MIB
    assert "Simulated" not in answer.text
    assert browser.get("/ui/changes/1/apply").text.count("DMS offline") == 1
    status = browser.get("/ui/changes/1/apply").text
    assert "Applied" in status
    assert "Verified" in status
    progress = browser.get("/ui/changes/1/progress")
    assert progress.status_code == HTTPStatus.OK
    assert "Applied" in progress.text
    assert "Verified" in progress.text
    assert "Confirm apply" not in progress.text
    assert 'name="plan_read"' not in progress.text
    assert "Staged changes" not in browser.get("/ui/fragments/pending-changes").text


def test_a_changed_change_set_voids_the_shown_confirmation(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    browser.post("/ui/changes/1/prepare")
    fields = browser.load_plan()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    item = world.services.staging.get_change_set(actor, 1).items[0]
    world.services.staging.edit_change(actor, 1, item.id, 5 * MIB)
    answer = browser.post("/ui/changes/1/confirm", plan_read="1", **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == MIB


def test_mixed_apply_classes_name_the_classes_and_offer_a_split(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    world.services.staging.stage_change(actor, 1, "services.clamav.enabled", True)
    answer = browser.post("/ui/changes/1/prepare")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Mixed apply classes" in answer.text
    assert "Split change set" in answer.text
    assert "container_recreate" in answer.text
    moved = browser.post("/ui/changes/1/split")
    assert moved.status_code == HTTPStatus.OK
    assert "change set 2" in moved.text
    assert [item.logical_key for item in world.services.staging.get_change_set(actor, 2).items] == [
        "services.clamav.enabled"
    ]
    assert [item.logical_key for item in world.services.staging.get_change_set(actor, 1).items] == [QUOTA_KEY]
    assert browser.post("/ui/changes/1/prepare").status_code == HTTPStatus.OK


def test_split_rolls_back_when_removing_an_original_change_fails(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    staging = world.services.staging
    for key in ("services.clamav.enabled", "services.rspamd.enabled"):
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
def test_split_records_refusal_after_rollback(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, denied: bool, result: str
) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    staging = world.services.staging
    for key in ("services.clamav.enabled", "services.rspamd.enabled"):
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


def _backup_stack(tmp_path: Path) -> tuple[Database, BackupService]:
    database = Database(tmp_path / "state.db")
    migrate(database, NoBackup())
    config = BackupConfig(tmp_path / "backups", KeyRing(EncryptionKey.from_text(KEY_TEXT)), "0.1.0")
    return database, BackupService(database, config)


def test_container_recreate_waits_for_the_external_apply_and_is_not_effective(tmp_path: Path) -> None:
    database, backup = _backup_stack(tmp_path)
    world = build_world(
        {ANNA: MIB}, users={"viewer": Role.READ_ONLY}, parts=ServiceParts(backup=backup), database=database
    )
    browser = Browser(world)
    browser.take_over()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    world.services.staging.create_change_set(actor)
    world.services.staging.stage_change(actor, 1, "services.clamav.enabled", True)
    browser.post("/ui/changes/1/prepare")
    fields = browser.load_plan()
    browser.post("/ui/changes/1/confirm", plan_read="1", risk_acknowledged="1", **fields)
    status = browser.get("/ui/changes/1/apply").text
    assert "Awaiting external apply" in status
    assert "not effective yet" in status
    browser.post("/ui/changes/1/verify-external", reported_applied="false")
    assert "Awaiting external apply" in browser.get("/ui/changes/1/apply").text
    assert "Export variables" in status
    assert "Verify" in status
    assert "Export variables" not in Browser(world, "viewer").get("/ui/changes/1/apply").text
    listing = browser.get("/ui/apply-status").text
    assert "Awaiting external apply" in listing
    assert 'href="/ui/changes/1/apply"' in listing
    pending = browser.get("/ui/fragments/pending-changes").text
    assert "Awaiting external apply" in pending
    assert "not effective yet" in pending


def test_review_names_the_mail_data_note_and_the_global_learning_database(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    assert browser.post("/ui/mailboxes/remove", address=ANNA, confirm_address=ANNA).status_code == HTTPStatus.OK
    assert "mail data" in browser.get("/ui/changes/1").text
    actor = world.services.auth.login("root", LOGIN).principal.actor
    second = world.services.staging.create_change_set(actor).id
    world.services.staging.stage_change(actor, second, "spam.learning.auto.enabled", True)
    assert "shared global learning database" in browser.get(f"/ui/changes/{second}").text


def test_drift_shows_both_values_and_the_three_reconciliation_options(world: ApiWorld) -> None:
    browser = Browser(world)
    assert "Save the current configuration" in browser.get("/ui/drift").text
    browser.take_over()
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    page = browser.get("/ui/drift").text
    assert QUOTA_KEY in page
    assert "Desired" in page and "Actual" in page
    assert "Restore desired state" in page
    assert "Keep drift" in page
    assert "Adopt actual state" in page
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == DRIFTED_QUOTA


def test_keep_restore_and_adopt_are_decisions_that_replace_nothing_silently(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    world.services.drift.check(TRIGGER_VIEW)
    kept = browser.post("/ui/drift/keep", key=QUOTA_KEY, reason="Absicht des Betriebs")
    assert kept.status_code == HTTPStatus.OK
    assert "Absicht des Betriebs" in kept.text
    refused = browser.post("/ui/drift/keep", key=QUOTA_KEY, reason="")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    restored = browser.post("/ui/drift/restore", keys=QUOTA_KEY)
    assert restored.status_code == HTTPStatus.OK
    assert restored.headers["HX-Trigger"] == "pending-changed"
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == DRIFTED_QUOTA
    assert QUOTA_KEY in browser.get("/ui/changes/1").text


def test_adopt_binds_the_confirmation_to_the_shown_state(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = DRIFTED_QUOTA
    page = browser.get("/ui/drift").text
    digest = re.search(r'hx-post="/ui/drift/adopt".*?name="digest" value="([0-9a-f]+)"', page, re.DOTALL)
    assert digest is not None
    world.adapter.state.mailboxes[ANNA]["quota_bytes"] = 5
    answer = browser.post("/ui/drift/adopt", digest=digest.group(1))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_controls_without_permission_are_not_rendered_and_actions_are_refused(world: ApiWorld) -> None:
    admin = Browser(world)
    admin.take_over()
    admin.stage_quota()
    viewer = Browser(world, "viewer")
    review = viewer.get("/ui/changes/1").text
    assert 'hx-post="/ui/changes/1/prepare"' not in review
    assert QUOTA_KEY in review
    assert "Restore desired state" not in viewer.get("/ui/drift").text
    refused = viewer.post("/ui/changes/1/prepare")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Not authorized" in refused.text
    assert viewer.post("/ui/drift/restore", keys=QUOTA_KEY).status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_the_new_templates_have_no_inline_script_style_or_external_reference() -> None:
    for name in BODIES:
        source = (TEMPLATES / f"{name}.html").read_text(encoding="utf-8")
        assert not re.search(r"<script\b", source, re.IGNORECASE)
        assert not re.search(r"<style\b|\sstyle\s*=", source, re.IGNORECASE)
        assert not re.search(r"https?://", source)


def test_history_of_reads_the_journal_without_executing_anything(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    browser.post("/ui/changes/1/prepare")
    fields = browser.load_plan()
    browser.post("/ui/changes/1/confirm", plan_read="1", **fields)
    actor = world.services.auth.login("root", LOGIN).principal.actor
    history = world.services.engine.history_of(actor, 1)
    assert history.status == "succeeded"
    assert history.run_state == "finished"
    assert history.plan is not None
    assert [step.status for step in history.steps] == ["verified"] * len(history.plan.steps)
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == 3 * MIB


def test_management_restore_needs_the_confirmation_and_takes_a_safety_backup(tmp_path: Path) -> None:
    database, backup = _backup_stack(tmp_path)
    browser = Browser(build_world({ANNA: MIB}, parts=ServiceParts(backup=backup), database=database))
    assert "created and verified" in browser.post("/ui/system/backup").text
    file = next(path.name for path in (tmp_path / "backups").glob("*.dmsbak"))
    refused = browser.post("/ui/system/backup/restore", file=file).text
    assert "confirm" in refused.lower()
    for negative in ("false", "0", "off"):
        denied = browser.post("/ui/system/backup/restore", file=file, confirmed=negative, reauth_password=LOGIN).text
        assert "confirm" in denied.lower()
        assert "restored" not in denied
    unproven = browser.post("/ui/system/backup/restore", file=file, confirmed="1").text
    assert "Confirm this action with your current password." in unproven
    padded = browser.post("/ui/system/backup/restore", file=file, confirmed="1", reauth_password=f" {LOGIN} ").text
    assert "restored" not in padded
    restored = browser.post("/ui/system/backup/restore", file=file, confirmed="1", reauth_password=LOGIN).text
    assert "restored" in restored
    assert len(list((tmp_path / "backups").glob("*.dmsbak"))) == SAFETY_PLUS_ORIGINAL


def test_a_restore_with_a_failed_metric_part_is_shown_as_partial_not_as_restored(tmp_path: Path) -> None:
    database, backup = _backup_stack(tmp_path)
    backup.attach_metrics(MetricStore(tmp_path / "tsdb"))
    browser = Browser(build_world({ANNA: MIB}, parts=ServiceParts(backup=backup), database=database))
    browser.post("/ui/system/backup")
    artifact = next((tmp_path / "backups").glob("*.dmsbak"))
    sidecar = artifact.with_name(artifact.name + ".tsdb")
    sidecar.write_bytes(sidecar.read_bytes()[:-5] + b"xxxxx")
    notice = browser.post("/ui/system/backup/restore", file=artifact.name, confirmed="1", reauth_password=LOGIN).text
    assert "restored only in part" in notice
    assert "metrics:" in notice
    assert "(result partial" in notice
    assert "restored (result restored" not in notice


def _write_marker(directory: Path, state: str = "complete") -> None:
    marker = {
        "state": state, "hostname": "mail.mail-test.org", "domain": "mail-test.org", "tls_mode": "self-signed",
        "address": "postmaster@mail-test.org", "accounts_sha256": "a", "cert_sha256": "b", "key_sha256": "c",
        "provisioned_at": "2026-11-28T10:00:00+00:00", "version": 1,
    }  # fmt: skip
    (directory / ".dms-manager-provisioning.json").write_text(json.dumps(marker))


def test_drift_page_shows_the_first_start_states(
    world: ApiWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_MANAGER_DMS_CONFIG_DIR", str(tmp_path))
    browser = Browser(world)
    bare = browser.get("/ui/drift").text
    assert "Initial adoption pending" in bare
    assert "No provisioning marker" in bare
    _write_marker(tmp_path)
    prepared = browser.get("/ui/drift").text
    assert "DMS prepared automatically" in prepared
    assert 'datetime="2026-11-28T10:00:00Z"' in prepared
    browser.take_over()
    confirmed = browser.get("/ui/drift").text
    assert "Initial adoption confirmed" in confirmed
    assert "Initial adoption pending" not in confirmed
    assert list(tmp_path.iterdir()) == [tmp_path / ".dms-manager-provisioning.json"]


def test_pending_menu_is_status_and_navigation_only(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    empty = browser.get("/ui/fragments/pending-changes").text
    assert "No staged changes." in empty
    assert 'class="ui-button ' not in empty
    browser.stage_quota(2)
    menu = browser.get("/ui/fragments/pending-changes").text
    assert f"Set quota of {ANNA} to 2 MiB" in menu
    assert QUOTA_KEY not in menu
    assert "Staged · not applied yet" in menu
    assert menu.count('class="ui-button ') == 1
    assert 'href="/ui/changes/1">Review changes</a>' in menu
    assert 'href="/ui/changes">All changes</a>' in menu
    for gone in ("Configuration diff", "Discard", ">Apply<", "hx-post"):
        assert gone not in menu


def test_pending_menu_caps_the_list_and_points_many_change_sets_to_the_overview(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    first = world.services.staging.create_change_set(actor).id
    for index in range(7):
        world.services.staging.stage_change(actor, first, f"domain.d{index}.example.exists", True)
    assert "and 2 more" in browser.get("/ui/fragments/pending-changes").text
    second = world.services.staging.create_change_set(actor).id
    world.services.staging.stage_change(actor, second, "services.clamav.enabled", True)
    menu = browser.get("/ui/fragments/pending-changes").text
    assert 'href="/ui/changes">Review changes</a>' in menu
    assert "Change set 1" in menu


def test_diff_address_redirects_to_the_review(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    answer = browser.client.get("/ui/changes/1/diff", follow_redirects=False)
    assert answer.status_code == HTTPStatus.SEE_OTHER
    assert answer.headers["location"] == "/ui/changes/1#diff"


def test_discard_lives_on_the_review_page_behind_a_confirmation(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.take_over()
    browser.stage_quota()
    review = browser.get("/ui/changes/1").text
    assert "Continue to apply" in review or 'hx-post="/ui/changes/1/prepare"' in review
    assert 'data-dialog-open="discard-change-set-dialog"' in review
    assert 'hx-post="/ui/changes/1/discard"' in review
    answer = browser.post("/ui/changes/1/discard")
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["HX-Redirect"] == "/ui/changes"
    assert "No staged changes." in browser.get("/ui/fragments/pending-changes").text
