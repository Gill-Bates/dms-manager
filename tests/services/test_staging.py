#!/usr/bin/env python3
#
# tests/services/test_staging.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Staging service: Property 3 (staging never changes DMS), restart, diff, stale base revision, permissions, audit."""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from http import HTTPStatus
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from passlib.hash import sha512_crypt

from app.adapters.base import OperationCall, OperationResult
from app.adapters.contract import OPERATION_READ_START_SETTINGS, OperationStatus, ResetMarker, StartSettingReading
from app.adapters.simulated import SimulatedDmsAdapter
from app.api.v1.errors import status_for_code
from app.audit.service import AuditLog
from app.auth.roles import Role
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditLogRepository, ChangeSetRepository, DesiredStateRepository
from app.db.sqlite.schema import CHANGE_ITEM_KINDS, CHANGE_SET_STATUSES, initialize_schema
from app.schemas.domain import ValueSource
from app.services import staging as staging_module
from app.services.actual_state import overlay_applied
from app.services.notifications import ChangeNotifications
from app.services.ports import Actor, AuditWriteError, PermissionDeniedError
from app.services.readiness import DmsConnection, ReadinessFacts, connection
from app.services.staging import (
    CONFLICT_DEPENDENCY,
    CONFLICT_OVERLAP,
    CONFLICT_STALE,
    DMS_NOT_CONNECTED,
    MASKED_TEXT,
    STATUS_IN_REVIEW,
    STATUS_LABELS,
    STATUS_STAGED,
    VALIDATION_INVALID,
    VALIDATION_VALID,
    StagingError,
    StagingOptions,
    StagingService,
)
from app.settings.registry import KEY_MAILBOX_QUOTA, KEY_METRICS_RAW_DAYS, default_registry, logical_key
from tests.services.doubles import (
    ADMIN,
    AuditThenFail,
    FailingAudit,
    RealSecurity,
    ScriptedPermissions,
    build_staging,
    fresh_database,
    seed_mailboxes,
)
from tests.strategies import keys_for, values_for

PHRASE = "Correct horse battery staple 1"
STAGED_CHANGES = 7
SECOND_REVISION = 2
NEW_QUOTA = 200
RAW_DAYS = 30
EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
REGISTRY = default_registry()
STORED_ROWS = ("SELECT * FROM change_items", "SELECT * FROM change_sets", "SELECT * FROM audit_log")


@pytest.fixture
def adapter() -> SimulatedDmsAdapter:
    simulated = SimulatedDmsAdapter()
    seed_mailboxes(simulated, ["anna@example.org", "bob@example.org"])
    return simulated


@pytest.fixture
def db() -> Database:
    return fresh_database()


@pytest.fixture
def service(db: Database, adapter: SimulatedDmsAdapter) -> StagingService:
    return build_staging(db, adapter)


def audit_rows(database: Database) -> list[dict[str, object]]:
    return AuditLogRepository(database).query()


def test_atomic_refusal_does_not_reference_a_reused_change_set_id(
    tmp_path: Path, adapter: SimulatedDmsAdapter, request: pytest.FixtureRequest
) -> None:
    database = Database(tmp_path / "state.db")
    request.addfinalizer(database.close)
    initialize_schema(database)
    other_database = Database(tmp_path / "state.db", busy_timeout_ms=0)
    request.addfinalizer(other_database.close)
    other = build_staging(other_database, adapter)
    audit = AuditLog(database)
    calls = 0
    reused_id = None

    class CompetingAudit:
        def record(self, event):
            nonlocal calls, reused_id
            if event.result == "rejected: unmanaged_setting":
                calls += 1
                if calls > 1:
                    try:
                        reused_id = other.create_change_set(ADMIN).id
                    except sqlite3.OperationalError as error:
                        assert "locked" in str(error)
            audit.record(event)

    service = build_staging(database, adapter, audit=CompetingAudit())
    with pytest.raises(StagingError), service.atomic_changes():
        transient_id = service.create_change_set(ADMIN).id
        service.stage_change(ADMIN, transient_id, "unknown.setting", True)
    if reused_id is None:
        reused_id = other.create_change_set(ADMIN).id
    assert reused_id == transient_id
    refusal = next(row for row in audit_rows(database) if row["result"] == "rejected: unmanaged_setting")
    assert refusal["change_set_id"] is None


# Property 3: staging never changes DMS

STEPS = st.lists(
    st.sampled_from(["stage", "edit", "discard_item", "discard_all", "operation", "password"]), max_size=14
)
STAGEABLE = [definition for definition in REGISTRY.definitions if not definition.sensitive]


@EXAMPLES
@given(steps=STEPS, data=st.data())
def test_property_3_staging_edit_and_discard_never_change_the_simulated_dms(
    steps: list[str], data: st.DataObject
) -> None:
    adapter = SimulatedDmsAdapter()
    seed_mailboxes(adapter, ["anna@example.org", "bob@example.org"])
    database = fresh_database()
    service = build_staging(database, adapter)
    try:
        before = adapter.state.snapshot()
        change_set = service.create_change_set(ADMIN)
        service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
        assert len(service.get_change_set(ADMIN, change_set.id).items) == 1
        assert adapter.state.snapshot() == before
        for step in steps:
            try:
                if step == "stage":
                    definition = data.draw(st.sampled_from(STAGEABLE))
                    service.stage_change(
                        ADMIN, change_set.id, data.draw(keys_for(definition)), data.draw(values_for(definition))
                    )
                elif step == "edit" and (items := service.get_change_set(ADMIN, change_set.id).items):
                    item = data.draw(st.sampled_from(items))
                    definition, _ = REGISTRY.lookup(item.logical_key)
                    if not definition.sensitive:
                        service.edit_change(ADMIN, change_set.id, item.id, data.draw(values_for(definition)))
                elif step == "discard_item" and (items := service.get_change_set(ADMIN, change_set.id).items):
                    service.discard_change(ADMIN, change_set.id, data.draw(st.sampled_from(items)).id)
                elif step == "discard_all":
                    service.discard_change_set(ADMIN, change_set.id)
                    change_set = service.create_change_set(ADMIN)
                elif step == "operation":
                    with pytest.raises(StagingError):
                        service.stage_operation(
                            ADMIN, change_set.id, data.draw(st.sampled_from(["train-spam", "create-mailbox"]))
                        )
                elif step == "password":
                    service.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
            except StagingError:
                pass
            assert adapter.state.snapshot() == before
        service.discard_change_set(ADMIN, change_set.id)
        assert adapter.state.snapshot() == before
    finally:
        database.close()


def test_staging_reads_dms_only_through_read_operations(service: StagingService, adapter: SimulatedDmsAdapter) -> None:
    change_set = service.create_change_set(ADMIN)
    adapter.executed.clear()
    service.stage_change(ADMIN, change_set.id, "mailbox.carl@example.org.exists", True)
    service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    assert set(adapter.executed) <= {"list-mailboxes", "list-aliases", OPERATION_READ_START_SETTINGS}


# Registry validation, Operational_Actions, secrets


def test_a_setting_outside_the_registry_is_rejected(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    with pytest.raises(StagingError) as caught:
        service.stage_change(ADMIN, change_set.id, "spam.unknown.enabled", True)
    assert caught.value.code == "unmanaged_setting"
    assert service.get_change_set(ADMIN, change_set.id).items == []


def test_a_persisted_setting_missing_from_the_registry_is_redacted_and_blocks_the_change_set(
    service: StagingService, db: Database
) -> None:
    change_set = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    db.execute(
        "UPDATE change_items SET logical_key = ?, old_value = ?, new_value = ? WHERE id = ?",
        ("removed.secret", '"old-secret"', '"new-secret"', item.id),
    )

    view = service.get_change_set(ADMIN, change_set.id)
    listed = service.list_change_sets(ADMIN)[0]

    for result in (view, listed):
        assert result.blocked is True
        assert len(result.items) == 1
        unknown = result.items[0]
        assert unknown.logical_key == "removed.secret"
        assert unknown.sensitive is True
        assert unknown.old_value is None
        assert unknown.new_value is None
        assert unknown.apply_class == "unsupported"
    (diff,) = service.diff(ADMIN, change_set.id)
    assert diff.logical_key == "removed.secret"
    assert diff.sensitive is True
    assert diff.old_value is None
    assert diff.new_value is None
    assert "old-secret" not in diff.text
    assert "new-secret" not in diff.text


def test_a_value_of_the_wrong_type_is_rejected(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    with pytest.raises(StagingError) as caught:
        service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", "yes")
    assert caught.value.code == "invalid_value"


def test_an_operational_action_is_rejected_and_nothing_is_staged(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    for name in ("train-spam", "delete-queue-entries"):
        with pytest.raises(StagingError) as caught:
            service.stage_operation(ADMIN, change_set.id, name)
        assert caught.value.code == "operational_action"
    with pytest.raises(StagingError) as unknown:
        service.stage_operation(ADMIN, change_set.id, "run-shell")
    assert unknown.value.code == "unknown_operation"
    with pytest.raises(StagingError) as direct:
        service.stage_operation(ADMIN, change_set.id, "create-mailbox")
    assert direct.value.code == "operation_not_stageable"
    assert service.get_change_set(ADMIN, change_set.id).items == []


def test_a_password_hash_cannot_be_staged_directly(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    with pytest.raises(StagingError) as caught:
        service.stage_change(ADMIN, change_set.id, "mailbox.anna@example.org.password_hash", "$6$x$y")
    assert caught.value.code == "sensitive_setting"


def test_a_password_is_checked_against_the_policy_and_the_mailbox_must_exist(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    with pytest.raises(StagingError) as weak:
        service.stage_password(ADMIN, change_set.id, "anna@example.org", "short")
    assert weak.value.code == "password_policy"
    assert "short" not in weak.value.message
    with pytest.raises(StagingError) as missing:
        service.stage_password(ADMIN, change_set.id, "nobody@example.org", PHRASE)
    assert missing.value.code == "mailbox_not_found"


def test_only_the_target_hash_is_stored_and_no_output_shows_it(
    service: StagingService, db: Database, adapter: SimulatedDmsAdapter
) -> None:
    untouched = adapter.state.snapshot()
    change_set = service.create_change_set(ADMIN)
    item = service.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
    stored = db.query_one("SELECT new_value FROM change_items WHERE id = ?", (item.id,))
    assert stored is not None
    target_hash = json.loads(stored["new_value"])
    assert target_hash.startswith("$6$")
    assert sha512_crypt.verify(PHRASE, target_hash)
    outputs = [
        service.get_change_set(ADMIN, change_set.id).model_dump_json(),
        json.dumps([entry.model_dump() for entry in service.diff(ADMIN, change_set.id)]),
        json.dumps([state.model_dump() for state in service.setting_states(ADMIN, item.logical_key)]),
        item.model_dump_json(),
        json.dumps([dict(row) for row in db.query_all("SELECT * FROM audit_log")]),
    ]
    for output in outputs:
        assert target_hash not in output
        assert PHRASE not in output
    for query in STORED_ROWS:
        for row in db.query_all(query):
            assert PHRASE not in json.dumps(dict(row), default=str)
    assert [entry.text for entry in service.diff(ADMIN, change_set.id)] == [
        f"mailbox.anna@example.org.password_hash: {MASKED_TEXT}"
    ]
    assert adapter.state.snapshot() == untouched


def test_staging_a_password_again_replaces_the_hash(service: StagingService, db: Database) -> None:
    change_set = service.create_change_set(ADMIN)
    first = service.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
    second = service.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE + "!")
    assert first.id == second.id
    assert len(service.get_change_set(ADMIN, change_set.id).items) == 1
    stored = db.query_one("SELECT new_value FROM change_items WHERE id = ?", (second.id,))
    assert stored is not None
    replaced = json.loads(stored["new_value"])
    assert sha512_crypt.verify(PHRASE + "!", replaced)
    assert not sha512_crypt.verify(PHRASE, replaced)
    outputs = [
        json.dumps([dict(row) for row in db.query_all("SELECT * FROM audit_log")]),
        json.dumps([entry.model_dump() for entry in service.diff(ADMIN, change_set.id)]),
        service.get_change_set(ADMIN, change_set.id).model_dump_json(),
    ]
    assert all(replaced not in text and PHRASE not in text and PHRASE + "!" not in text for text in outputs)


# Restart, diff, stale base revision


def test_change_sets_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    adapter = SimulatedDmsAdapter()
    seed_mailboxes(adapter, ["anna@example.org"])
    first_db = Database(path)
    initialize_schema(first_db)
    first = build_staging(first_db, adapter)
    change_set = first.create_change_set(ADMIN)
    first.stage_change(ADMIN, change_set.id, "mailbox.anna@example.org.quota", 4096)
    first.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    first.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
    before = first.get_change_set(ADMIN, change_set.id)
    first_db.close()
    second_db = Database(path)
    initialize_schema(second_db)
    second = build_staging(second_db, adapter)
    after = second.get_change_set(ADMIN, change_set.id)
    assert after == before
    assert [view.id for view in second.list_change_sets(ADMIN)] == [change_set.id]
    second_db.close()


def test_newest_keeps_the_last_change_sets_of_the_selected_statuses(service: StagingService) -> None:
    ids = [service.create_change_set(ADMIN).id for _ in range(3)]
    service.discard_change_set(ADMIN, ids[1])
    assert [view.id for view in service.list_change_sets(ADMIN, newest=2)] == ids[1:]
    assert [view.id for view in service.list_change_sets(ADMIN, ("staged",), newest=1)] == [ids[2]]
    assert [view.id for view in service.list_change_sets(ADMIN, newest=10)] == ids


def test_the_diff_shows_old_and_new_values_and_the_kind_of_change(
    service: StagingService, adapter: SimulatedDmsAdapter
) -> None:
    adapter.state.aliases[("address", "info@example.org")] = ["anna@example.org"]
    adapter.state.aliases[("address", "old@example.org")] = ["bob@example.org"]
    change_set = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, change_set.id, "mailbox.anna@example.org.quota", 1024)
    service.stage_change(ADMIN, change_set.id, "mailbox.carl@example.org.exists", True)
    service.stage_change(ADMIN, change_set.id, "mailbox.bob@example.org.exists", False)
    service.stage_change(ADMIN, change_set.id, "alias.info@example.org.targets", ["bob@example.org"])
    service.stage_change(ADMIN, change_set.id, "alias.sales@example.org.targets", ["anna@example.org"])
    service.stage_change(ADMIN, change_set.id, "alias.old@example.org.targets", [])
    service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    entries = {entry.logical_key: entry for entry in service.diff(ADMIN, change_set.id)}
    assert (
        entries["mailbox.anna@example.org.quota"].old_value,
        entries["mailbox.anna@example.org.quota"].new_value,
    ) == (
        0,
        1024,
    )
    assert entries["mailbox.carl@example.org.exists"].change == "added"
    assert entries["mailbox.bob@example.org.exists"].change == "removed"
    assert entries["alias.info@example.org.targets"].change == "changed"
    assert entries["alias.info@example.org.targets"].old_value == ["anna@example.org"]
    assert entries["alias.sales@example.org.targets"].change == "added"
    assert entries["alias.old@example.org.targets"].change == "removed"
    greylisting = entries["spam.greylisting.enabled"]
    assert (greylisting.old_value, greylisting.new_value) == (None, True)
    assert greylisting.text == "spam.greylisting.enabled: unknown → true"
    assert len(entries) == STAGED_CHANGES


def test_an_unknown_actual_value_is_shown_as_unknown_not_invented(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, change_set.id, "spam.learning.auto.enabled", True)
    (entry,) = service.diff(ADMIN, change_set.id)
    assert entry.old_value is None
    assert entry.text == "spam.learning.auto.enabled: unknown → true"


def test_a_stale_base_revision_is_a_conflict_until_the_change_set_is_rebased(
    service: StagingService, db: Database
) -> None:
    desired = DesiredStateRepository(db)
    change_set = service.create_change_set(ADMIN)
    assert change_set.base_revision is None
    assert service.conflicts(ADMIN, change_set.id) == []
    desired.append("bootstrap", "admin", {"values": {"spam.greylisting.enabled": True}})
    conflicts = service.conflicts(ADMIN, change_set.id)
    assert [conflict.kind for conflict in conflicts] == [CONFLICT_STALE]
    rebased = service.rebase_change_set(ADMIN, change_set.id)
    assert rebased.base_revision == 1
    assert service.conflicts(ADMIN, change_set.id) == []
    desired.append("adopt", "admin", {"values": {}}, base_revision=1)
    assert [c.kind for c in service.conflicts(ADMIN, change_set.id)] == [CONFLICT_STALE]
    assert service.create_change_set(ADMIN).base_revision == SECOND_REVISION


def test_parallel_change_sets_conflict_over_overlapping_keys_and_shared_dependencies(service: StagingService) -> None:
    first = service.create_change_set(ADMIN)
    second = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, first.id, "spam.greylisting.enabled", False)
    service.stage_change(ADMIN, second.id, "spam.greylisting.enabled", True)
    kinds = {(c.kind, c.key, c.other_change_set_id) for c in service.conflicts(ADMIN, first.id)}
    assert (CONFLICT_OVERLAP, "spam.greylisting.enabled", second.id) in kinds
    third = service.create_change_set(ADMIN)
    fourth = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, third.id, "forwarding.srs.exclude_domains", ["example.net"])
    service.stage_change(ADMIN, fourth.id, "forwarding.srs.enabled", True)
    shared = service.conflicts(ADMIN, third.id)
    assert any(c.kind == CONFLICT_DEPENDENCY and c.other_change_set_id == fourth.id for c in shared)
    service.discard_change_set(ADMIN, fourth.id)
    assert not [c for c in service.conflicts(ADMIN, third.id) if c.other_change_set_id == fourth.id]


def test_review_is_refused_while_a_conflict_is_unresolved_and_allowed_after_resolution(service: StagingService) -> None:
    first = service.create_change_set(ADMIN)
    second = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, first.id, "spam.greylisting.enabled", False)
    item = service.stage_change(ADMIN, second.id, "spam.greylisting.enabled", True)
    (conflict,) = service.conflicts(ADMIN, first.id)
    assert (conflict.other_creator, conflict.related_key) == (second.creator, None)
    assert "True" not in conflict.detail
    with pytest.raises(StagingError) as refused:
        service.transition(ADMIN, first.id, STATUS_IN_REVIEW)
    assert refused.value.code == "unresolved_conflicts"
    assert refused.value.detail["conflicts"] == [
        {
            "kind": CONFLICT_OVERLAP,
            "key": "spam.greylisting.enabled",
            "related_key": None,
            "other_change_set_id": second.id,
        }
    ]
    assert service.get_change_set(ADMIN, first.id).status == STATUS_STAGED
    service.discard_change(ADMIN, second.id, item.id)
    assert service.transition(ADMIN, first.id, STATUS_IN_REVIEW).status == STATUS_IN_REVIEW


def test_an_actor_without_view_permission_sees_only_conflict_kinds_and_counts() -> None:
    database = fresh_database()
    grants = {"applier": frozenset({"changeset.apply"})}
    service = build_staging(database, permissions=ScriptedPermissions(grants))
    applier = Actor("applier")
    first = service.create_change_set(ADMIN)
    second = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, first.id, "spam.greylisting.enabled", False)
    service.stage_change(ADMIN, second.id, "spam.greylisting.enabled", True)
    with pytest.raises(StagingError) as refused:
        service.transition(applier, first.id, STATUS_IN_REVIEW)
    assert refused.value.detail == {"conflicts": [{"kind": CONFLICT_OVERLAP, "count": 1}]}
    with pytest.raises(StagingError) as admin_refused:
        service.transition(ADMIN, first.id, STATUS_IN_REVIEW)
    assert admin_refused.value.detail["conflicts"][0]["other_change_set_id"] == second.id


def test_a_mailbox_change_and_its_removal_in_other_change_sets_conflict(service: StagingService) -> None:
    first = service.create_change_set(ADMIN)
    second = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, first.id, "mailbox.anna@example.org.quota", 10)
    service.stage_change(ADMIN, second.id, "mailbox.anna@example.org.exists", False)
    assert any(c.kind == CONFLICT_DEPENDENCY for c in service.conflicts(ADMIN, first.id))


def test_an_alias_target_and_the_removal_of_that_mailbox_conflict(service: StagingService) -> None:
    removal = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, removal.id, "mailbox.anna@example.org.exists", False)
    for key in ("alias.sales@example.org.targets", "regex-alias./^sales-.*@example\\.org$/.targets"):
        alias = service.create_change_set(ADMIN)
        service.stage_change(ADMIN, alias.id, key, ["anna@example.org"])
        assert any(
            c.kind == CONFLICT_DEPENDENCY and c.other_change_set_id == removal.id
            for c in service.conflicts(ADMIN, alias.id)
        )


def test_dependencies_report_a_violated_setting_dependency(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, change_set.id, "forwarding.srs.exclude_domains", ["example.net"])
    (dependency,) = service.dependencies(ADMIN, change_set.id)
    assert (dependency.key, dependency.requires_key, dependency.satisfied) == (
        "forwarding.srs.exclude_domains",
        "forwarding.srs.enabled",
        False,
    )
    assert service.get_change_set(ADMIN, change_set.id).validation_status == VALIDATION_INVALID
    service.stage_change(ADMIN, change_set.id, "forwarding.srs.enabled", True)
    assert service.dependencies(ADMIN, change_set.id)[0].satisfied is True
    assert service.get_change_set(ADMIN, change_set.id).validation_status == VALIDATION_VALID


# Lifecycle, editing, discarding


def test_editing_a_reviewed_change_set_voids_the_review_and_changes_the_digest(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, change_set.id, "mailbox.anna@example.org.quota", 100)
    service.transition(ADMIN, change_set.id, "in_review")
    reviewed = service.get_change_set(ADMIN, change_set.id)
    assert reviewed.status == "in_review"
    service.edit_change(ADMIN, change_set.id, item.id, NEW_QUOTA)
    edited = service.get_change_set(ADMIN, change_set.id)
    assert edited.status == "staged"
    assert edited.content_digest != reviewed.content_digest
    assert edited.items[0].new_value == NEW_QUOTA


def test_the_item_kinds_match_the_schema_constraint() -> None:
    assert {kind.value for kind in staging_module.ChangeItemKind} == set(CHANGE_ITEM_KINDS)


def test_the_item_kind_reaches_the_view_and_the_confirmation_digest(service: StagingService, db: Database) -> None:
    change_set = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, change_set.id, "mailbox.anna@example.org.quota", 100)
    staged = service.get_change_set(ADMIN, change_set.id)
    assert item.kind == staging_module.ChangeItemKind.SET
    assert staged.items[0].kind == "set"

    db.execute("UPDATE change_items SET kind = 'reset' WHERE id = ?", (item.id,))

    reset = service.get_change_set(ADMIN, change_set.id)
    assert reset.items[0].kind == "reset"
    assert reset.content_digest != staged.content_digest


def test_discarding_one_change_or_the_whole_set_touches_only_the_staging_area(
    service: StagingService, adapter: SimulatedDmsAdapter
) -> None:
    before = adapter.state.snapshot()
    change_set = service.create_change_set(ADMIN)
    first = service.stage_change(ADMIN, change_set.id, "mailbox.anna@example.org.quota", 100)
    service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    service.discard_change(ADMIN, change_set.id, first.id)
    assert [item.logical_key for item in service.get_change_set(ADMIN, change_set.id).items] == [
        "spam.greylisting.enabled"
    ]
    discarded = service.discard_change_set(ADMIN, change_set.id)
    assert discarded.status == "discarded"
    assert adapter.state.snapshot() == before
    with pytest.raises(StagingError) as caught:
        service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    assert caught.value.code == "status_conflict"


def test_the_same_key_cannot_be_staged_twice_and_an_item_belongs_to_one_set(service: StagingService) -> None:
    first = service.create_change_set(ADMIN)
    second = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, first.id, "spam.greylisting.enabled", False)
    with pytest.raises(StagingError) as twice:
        service.stage_change(ADMIN, first.id, "spam.greylisting.enabled", True)
    assert twice.value.code == "already_staged"
    with pytest.raises(StagingError) as foreign:
        service.edit_change(ADMIN, second.id, item.id, True)
    assert foreign.value.code == "item_not_found"


def test_only_lifecycle_transitions_are_possible(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    with pytest.raises(StagingError) as skipped:
        service.transition(ADMIN, change_set.id, "succeeded")
    assert skipped.value.code == "invalid_transition"
    service.transition(ADMIN, change_set.id, "in_review")
    assert service.transition(ADMIN, change_set.id, "staged").status == "staged"


def test_an_empty_change_set_cannot_be_moved_into_an_execution_status(service: StagingService) -> None:
    change_set = service.create_change_set(ADMIN)
    service.transition(ADMIN, change_set.id, "in_review")
    with pytest.raises(StagingError) as caught:
        service.transition(ADMIN, change_set.id, "applying")
    assert caught.value.code == "transition_reserved"
    assert service.get_change_set(ADMIN, change_set.id).status == "in_review"


@pytest.mark.parametrize("target", ["succeeded", "partial", "failed"])
def test_the_result_statuses_are_reserved_for_the_apply_engine(
    service: StagingService, db: Database, target: str
) -> None:
    change_set = service.create_change_set(ADMIN)
    db.execute("UPDATE change_sets SET status = 'applying' WHERE id = ?", (change_set.id,))
    with pytest.raises(StagingError) as caught:
        service.transition(ADMIN, change_set.id, target)
    assert caught.value.code == "transition_reserved"
    assert service.get_change_set(ADMIN, change_set.id).status == "applying"


def test_every_status_of_the_schema_has_a_label_and_the_other_way_round() -> None:
    assert set(STATUS_LABELS) == set(CHANGE_SET_STATUSES)
    assert staging_module.STATUS_STAGED in CHANGE_SET_STATUSES


def test_setting_states_name_the_last_approved_value_and_the_staged_one(service: StagingService, db: Database) -> None:
    DesiredStateRepository(db).append("bootstrap", "admin", {"values": {"spam.greylisting.enabled": True}})
    change_set = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    states = {(s.label, s.change_set_id): s.value for s in service.setting_states(ADMIN, "spam.greylisting.enabled")}
    assert states == {("last approved", None): True, ("staged", change_set.id): False}


# Permissions and audit


def test_a_missing_permission_stops_the_action_and_is_audited() -> None:
    database = fresh_database()
    RealSecurity(database, {"viewer": Role.READ_ONLY})
    service = build_staging(database)
    viewer = Actor("viewer", "10.0.0.9")
    with pytest.raises(PermissionDeniedError):
        service.create_change_set(viewer)
    assert service.list_change_sets(viewer) == []
    (row,) = audit_rows(database)
    assert (row["actor"], row["action"], row["result"], row["source_ip"]) == (
        "viewer",
        "changeset.create",
        "denied",
        "10.0.0.9",
    )
    with pytest.raises(PermissionDeniedError):
        build_staging(database).list_change_sets(Actor("blind"))


def test_every_action_is_audited_with_actor_target_and_change_set(service: StagingService, db: Database) -> None:
    change_set = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    service.edit_change(ADMIN, change_set.id, item.id, True)
    service.discard_change(ADMIN, change_set.id, item.id)
    service.discard_change_set(ADMIN, change_set.id)
    rows = audit_rows(db)
    assert [row["action"] for row in rows] == [
        "changeset.create",
        "changeset.stage",
        "changeset.edit",
        "changeset.discard_change",
        "changeset.discard",
    ]
    assert {row["change_set_id"] for row in rows} == {change_set.id}
    assert {row["result"] for row in rows} == {"success"}
    assert rows[1]["target"] == "spam.greylisting.enabled"
    assert all(row["actor"] == "admin" and row["source_ip"] == "10.0.0.1" for row in rows)


def test_a_rejected_request_is_audited_with_its_reason(service: StagingService, db: Database) -> None:
    change_set = service.create_change_set(ADMIN)
    with pytest.raises(StagingError):
        service.stage_change(ADMIN, change_set.id, "spam.unknown.enabled", True)
    with pytest.raises(StagingError):
        service.stage_operation(ADMIN, change_set.id, "train-spam")
    with pytest.raises(StagingError):
        service.stage_change(ADMIN, 999, "spam.greylisting.enabled", True)
    results = [row["result"] for row in audit_rows(db)[1:]]
    assert results == [
        "rejected: unmanaged_setting",
        "rejected: operational_action",
        "rejected: change_set_not_found",
    ]


def test_when_the_audit_entry_cannot_be_written_the_action_is_aborted(adapter: SimulatedDmsAdapter) -> None:
    database = fresh_database()
    working = build_staging(database, adapter)
    change_set = working.create_change_set(ADMIN)
    broken = build_staging(database, adapter, audit=FailingAudit())
    with pytest.raises(AuditWriteError):
        broken.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    with pytest.raises(AuditWriteError):
        broken.create_change_set(ADMIN)
    assert working.get_change_set(ADMIN, change_set.id).items == []
    assert len(working.list_change_sets(ADMIN)) == 1


def test_the_real_audit_log_stores_one_entry_for_a_created_change_set(adapter: SimulatedDmsAdapter) -> None:
    database = fresh_database()
    service = build_staging(database, adapter, audit=AuditLog(database))
    service.create_change_set(ADMIN)
    assert len(audit_rows(database)) == 1


def test_a_failure_after_the_audit_entry_rolls_back_the_entry_and_the_change(adapter: SimulatedDmsAdapter) -> None:
    database = fresh_database()
    working = build_staging(database, adapter)
    change_set = working.create_change_set(ADMIN)
    audited = len(audit_rows(database))
    broken = build_staging(database, adapter, audit=AuditThenFail(database))
    with pytest.raises(AuditWriteError):
        broken.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    with pytest.raises(AuditWriteError):
        broken.create_change_set(ADMIN)
    assert len(audit_rows(database)) == audited
    assert working.get_change_set(ADMIN, change_set.id).items == []
    assert len(working.list_change_sets(ADMIN)) == 1


def test_a_remembered_password_exists_only_for_a_committed_stage(adapter: SimulatedDmsAdapter) -> None:
    database = fresh_database()
    remembered: list[tuple[str, str, str]] = []
    options = StagingOptions(remember_password=lambda *args: remembered.append(args))
    change_set = build_staging(database, adapter).create_change_set(ADMIN)
    broken = build_staging(database, adapter, audit=AuditThenFail(database), options=options)
    with pytest.raises(AuditWriteError):
        broken.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
    assert remembered == []
    build_staging(database, adapter, options=options).stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
    assert [(address, plain) for address, _, plain in remembered] == [("anna@example.org", PHRASE)]


def test_a_grouped_stage_defers_password_and_notifications_until_the_outer_commit(
    adapter: SimulatedDmsAdapter,
) -> None:
    database = fresh_database()
    remembered: list[tuple[str, str, str]] = []
    notified: list[int] = []
    options = StagingOptions(
        remember_password=lambda *args: remembered.append(args), changed=lambda: notified.append(1)
    )
    service = build_staging(database, adapter, options=options)
    change_set = service.create_change_set(ADMIN)
    notified.clear()
    with pytest.raises(RuntimeError, match="late failure"), service.atomic_changes():
        service.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
        message = "late failure"
        raise RuntimeError(message)
    assert (remembered, notified) == ([], [])
    with service.atomic_changes():
        service.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE)
        assert (remembered, notified) == ([], [])
    assert [plain for _, _, plain in remembered] == [PHRASE]
    assert notified == [1]


def test_a_failing_change_publisher_does_not_fail_the_committed_action_and_later_publishers_run(
    adapter: SimulatedDmsAdapter, caplog: pytest.LogCaptureFixture
) -> None:
    delivered: list[str] = []
    notifications = ChangeNotifications()

    def publisher(name: str) -> None:
        if name == "first":
            message = "bad event"
            raise ValueError(message)
        delivered.append(name)

    notifications.bind(publisher)
    options = StagingOptions(changed=lambda: notifications.emit("first", "second"))
    service = build_staging(fresh_database(), adapter, options=options)
    with caplog.at_level("ERROR"):
        change_set = service.create_change_set(ADMIN)
    assert change_set.id
    assert delivered == ["second"]
    assert "Live event delivery failed" in caplog.text


def test_an_unknown_identity_holds_no_permission_for_any_action() -> None:
    database = fresh_database()
    service = build_staging(database)
    change_set = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)
    stranger = Actor("stranger", "10.0.0.66")
    refused = [
        lambda: service.create_change_set(stranger),
        lambda: service.stage_change(stranger, change_set.id, "spam.greylisting.enabled", True),
        lambda: service.edit_change(stranger, change_set.id, item.id, True),
        lambda: service.get_change_set(stranger, change_set.id),
        lambda: service.rebase_change_set(stranger, change_set.id),
        lambda: service.transition(stranger, change_set.id, "in_review"),
    ]
    for action in refused:
        with pytest.raises(PermissionDeniedError):
            action()
    view = service.get_change_set(ADMIN, change_set.id)
    assert (view.status, [(i.id, i.new_value) for i in view.items]) == (
        staging_module.STATUS_STAGED,
        [(item.id, False)],
    )


def test_the_permission_is_checked_inside_the_write_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    database = fresh_database()
    depth: list[int] = [0]
    seen: list[tuple[str, str, int]] = []
    original = database.transaction

    @contextlib.contextmanager
    def counted() -> Iterator[object]:
        with original() as connection:
            depth[0] += 1
            try:
                yield connection
            finally:
                depth[0] -= 1

    class RecordingChecker:
        # A check outside BEGIN IMMEDIATE would miss a revocation committed before the write.
        def require(self, actor: Actor, permission: str) -> None:
            seen.append((actor.name, permission, depth[0]))

    monkeypatch.setattr(database, "transaction", counted)
    service = build_staging(database, permissions=RecordingChecker())
    service.create_change_set(ADMIN)
    assert [entry[2] for entry in seen] == [1]


# Reset of a start setting (Requirement 4.7)

SIZE_KEY = "mail.message_size_limit"
SIZE_VALUE = 52_428_800


class StartFileAdapter(SimulatedDmsAdapter):
    """Answers read-start-settings from ``files``; no entry reads as a missing value file, None as unreadable."""

    def __init__(self) -> None:
        super().__init__()
        self.files: dict[str, tuple[int | None, ValueSource] | None] = {}

    def run_operation(self, call: OperationCall) -> OperationResult:
        if call.operation != OPERATION_READ_START_SETTINGS:
            return super().run_operation(call)
        readings = []
        for key in call.parameters["keys"]:
            stored = self.files.get(key, (None, ValueSource.NEVER_SET))
            if stored is None:
                readings.append(StartSettingReading(key=key, state="unknown", error="unreadable"))
            else:
                readings.append(StartSettingReading(key=key, state="known", value=stored[0], value_source=stored[1]))
        return OperationResult(
            operation=call.operation, status=OperationStatus.SUCCEEDED, duration_ms=0, data=readings, simulated=True
        )


def rejection_code(call: Callable[[], object]) -> str:
    with pytest.raises(StagingError) as error:
        call()
    return error.value.code


def test_a_reset_is_its_own_item_kind_with_the_stored_value_as_old_value(db: Database) -> None:
    adapter = StartFileAdapter()
    adapter.files[SIZE_KEY] = (SIZE_VALUE, ValueSource.USER_OVERRIDE)
    service = build_staging(db, adapter)
    change_set = service.create_change_set(ADMIN)

    item = service.stage_reset(ADMIN, change_set.id, SIZE_KEY)

    assert (item.kind, item.old_value, item.new_value, item.apply_class) == (
        staging_module.ChangeItemKind.RESET,
        SIZE_VALUE,
        None,
        "mail_server_restart",
    )
    [entry] = service.diff(ADMIN, change_set.id)
    assert (entry.change, entry.text) == (staging_module.CHANGE_RESET, f"{SIZE_KEY}: Reset to DMS default")
    stored = ChangeSetRepository(db).items(change_set.id)
    assert overlay_applied({SIZE_KEY: SIZE_VALUE, "spam.greylisting.enabled": True}, stored, REGISTRY) == {
        "spam.greylisting.enabled": True
    }
    assert rejection_code(lambda: service.stage_reset(ADMIN, change_set.id, SIZE_KEY)) == "already_staged"
    assert (
        rejection_code(lambda: service.edit_change(ADMIN, change_set.id, item.id, SIZE_VALUE)) == "reset_not_editable"
    )


def test_a_value_change_still_rejects_null_and_a_staged_value_blocks_a_reset(db: Database) -> None:
    adapter = StartFileAdapter()
    adapter.files[SIZE_KEY] = (SIZE_VALUE, ValueSource.USER_OVERRIDE)
    service = build_staging(db, adapter)
    change_set = service.create_change_set(ADMIN)

    assert rejection_code(lambda: service.stage_change(ADMIN, change_set.id, SIZE_KEY, None)) == "invalid_value"
    service.stage_change(ADMIN, change_set.id, SIZE_KEY, 1_000_000)
    assert rejection_code(lambda: service.stage_reset(ADMIN, change_set.id, SIZE_KEY)) == "already_staged"


def test_a_reset_is_limited_to_start_settings_and_never_to_profile_fixed_ones(db: Database) -> None:
    adapter = StartFileAdapter()
    adapter.files[SIZE_KEY] = (SIZE_VALUE, ValueSource.PROFILE_FIXED)
    service = build_staging(db, adapter)
    change_set = service.create_change_set(ADMIN)

    assert rejection_code(lambda: service.stage_reset(ADMIN, change_set.id, "mailbox.anna@example.org.quota")) == (
        "reset_not_supported"
    )
    assert rejection_code(lambda: service.stage_reset(ADMIN, change_set.id, SIZE_KEY)) == "profile_fixed_setting"
    assert status_for_code("profile_fixed_setting", HTTPStatus.UNPROCESSABLE_ENTITY) == HTTPStatus.UNPROCESSABLE_ENTITY
    assert service.get_change_set(ADMIN, change_set.id).items == []


def test_a_reset_is_unchanged_only_with_confirmed_absence_and_nothing_else_staged(db: Database) -> None:
    adapter = StartFileAdapter()
    service = build_staging(db, adapter)
    first = service.create_change_set(ADMIN)
    assert rejection_code(lambda: service.stage_reset(ADMIN, first.id, SIZE_KEY)) == "unchanged"

    adapter.files[SIZE_KEY] = None
    assert service.stage_reset(ADMIN, first.id, SIZE_KEY).old_value is None
    service.discard_change(ADMIN, first.id, service.get_change_set(ADMIN, first.id).items[0].id)

    adapter.files.pop(SIZE_KEY)
    other = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, other.id, SIZE_KEY, SIZE_VALUE)
    service.stage_reset(ADMIN, first.id, SIZE_KEY)
    assert staging_module.CONFLICT_OVERLAP in {conflict.kind for conflict in service.conflicts(ADMIN, first.id)}


DMS_DEFAULT_SIZE = 10_240_000
READ_ONLY_OPERATIONS = {"list-mailboxes", "list-aliases", OPERATION_READ_START_SETTINGS}


@EXAMPLES
@given(steps=st.lists(st.sampled_from(["set", "default", "reset"]), max_size=8), data=st.data())
def test_property_3_set_default_and_reset_follow_the_value_file(steps: list[str], data: st.DataObject) -> None:
    adapter = SimulatedDmsAdapter()
    database = fresh_database()
    service = build_staging(database, adapter)
    stored: int | None = None
    try:
        for step in ["start", *steps]:
            if step == "set":
                stored = data.draw(st.integers(1, 10**8).filter(lambda size: size != DMS_DEFAULT_SIZE))
            elif step == "default":
                stored = DMS_DEFAULT_SIZE
            if step in {"set", "default"}:
                before = adapter.state.snapshot()
                change_set = service.create_change_set(ADMIN)
                staged = service.stage_change(ADMIN, change_set.id, SIZE_KEY, stored)
                assert (staged.kind, staged.new_value) == (staging_module.ChangeItemKind.SET, stored)
                assert adapter.state.snapshot() == before
                service.discard_change_set(ADMIN, change_set.id)
            if step == "reset":
                before = adapter.state.snapshot()
                adapter.executed.clear()
                change_set = service.create_change_set(ADMIN)
                if stored is None:
                    with pytest.raises(StagingError) as unchanged:
                        service.stage_reset(ADMIN, change_set.id, SIZE_KEY)
                    assert unchanged.value.code == "unchanged"
                    assert adapter.state.snapshot() == before
                    assert set(adapter.executed) <= READ_ONLY_OPERATIONS
                else:
                    item = service.stage_reset(ADMIN, change_set.id, SIZE_KEY)
                    assert item.old_value == stored
                    assert adapter.state.snapshot() == before
                service.discard_change_set(ADMIN, change_set.id)
            if step == "reset" and stored is not None:
                adapter.start.write(adapter.start.prepare_write({SIZE_KEY: ResetMarker(reset=True)}))
                stored = None
            elif step in {"set", "default"}:
                adapter.start.write(adapter.start.prepare_write({SIZE_KEY: stored}))
            [reading] = adapter.start.read([SIZE_KEY])
            expected = (
                (None, ValueSource.NEVER_SET)
                if stored is None
                else (stored, ValueSource.EXPLICIT_DEFAULT if stored == DMS_DEFAULT_SIZE else ValueSource.USER_OVERRIDE)
            )
            assert (reading.state, reading.value, reading.value_source) == ("known", *expected)
            assert (stored is None) == ("POSTFIX_MESSAGE_SIZE_LIMIT" not in adapter.state.start_values)
    finally:
        database.close()


def test_a_recorded_override_keeps_a_reset_of_a_missing_file_staged(db: Database) -> None:
    DesiredStateRepository(db).append("bootstrap", "admin", {"values": {SIZE_KEY: SIZE_VALUE}})
    service = build_staging(db, StartFileAdapter())
    change_set = service.create_change_set(ADMIN)

    item = service.stage_reset(ADMIN, change_set.id, SIZE_KEY)

    assert (item.kind, item.old_value) == (staging_module.ChangeItemKind.RESET, None)


@pytest.mark.parametrize(
    ("key", "code"),
    [
        ("services.rspamd.enabled", "profile_fixed_setting"),
        ("services.imap.enabled", "profile_fixed_setting"),
        ("services.fail2ban.enabled", "unsupported_setting"),
        ("services.opendkim.enabled", "unsupported_setting"),
        ("dkim.signing.engine", "unsupported_setting"),
    ],
)
def test_a_fixed_or_unsupported_setting_is_refused_with_its_reason_and_nothing_is_staged(
    service: StagingService, key: str, code: str
) -> None:
    change_set = service.create_change_set(ADMIN)
    value = "opendkim" if key == "dkim.signing.engine" else True
    with pytest.raises(StagingError) as caught:
        service.stage_change(ADMIN, change_set.id, key, value)
    assert caught.value.code == code
    assert key in caught.value.message
    with pytest.raises(StagingError) as reset:
        service.stage_reset(ADMIN, change_set.id, key)
    assert reset.value.code == code
    assert service.get_change_set(ADMIN, change_set.id).items == []


@pytest.mark.parametrize("key", ["services.clamav.enabled", "services.pop3.enabled", "services.managesieve.enabled"])
def test_a_changeable_service_switch_is_staged_like_any_start_setting(service: StagingService, key: str) -> None:
    change_set = service.create_change_set(ADMIN)
    item = service.stage_change(ADMIN, change_set.id, key, True)
    assert (item.logical_key, item.apply_class) == (key, "mail_server_restart")


def test_change_set_state_changes_are_logged_at_info_without_values(
    service: StagingService, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.services.staging"):
        change_set = service.create_change_set(ADMIN)
        service.stage_change(ADMIN, change_set.id, "mailbox.carl@example.org.exists", True)
        service.discard_change_set(ADMIN, change_set.id)
    lines = [record.getMessage() for record in caplog.records]
    assert lines == [f"staging create change_set_id={change_set.id}", f"staging discard change_set_id={change_set.id}"]
    assert all("carl@example.org" not in line for line in lines)


def _signal(*, reachable: bool, version: bool = True, adapter: bool = True) -> Callable[[], DmsConnection]:
    facts = ReadinessFacts(
        adapter_selected=adapter, dms_pending=False, dms_reachable=reachable, version_confirmed=version
    )
    return lambda: connection(facts)


def _guarded(db: Database, adapter: SimulatedDmsAdapter, signal: Callable[[], DmsConnection]) -> StagingService:
    return build_staging(db, adapter, options=StagingOptions(connection=signal))


@pytest.mark.parametrize(
    "signal",
    [
        _signal(reachable=False),
        _signal(reachable=True, version=False),
        _signal(reachable=True, adapter=False),
    ],
    ids=["not-connected", "version-not-confirmed", "no-adapter"],
)
def test_nothing_that_is_written_to_dms_is_staged_while_the_dms_is_not_connected(
    db: Database, adapter: SimulatedDmsAdapter, signal: Callable[[], DmsConnection]
) -> None:
    guarded = _guarded(db, adapter, signal)
    change_set = guarded.create_change_set(ADMIN)
    reason = signal().reason
    quota = logical_key(KEY_MAILBOX_QUOTA, "anna@example.org")
    refused = (
        lambda: guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True),
        lambda: guarded.stage_change(ADMIN, change_set.id, quota, NEW_QUOTA),
        lambda: guarded.stage_reset(ADMIN, change_set.id, "spam.greylisting.enabled"),
        lambda: guarded.stage_password(ADMIN, change_set.id, "anna@example.org", PHRASE),
        lambda: guarded.stage_domain_removal(ADMIN, change_set.id, "example.org"),
    )
    for action in refused:
        with pytest.raises(StagingError) as caught:
            action()
        assert (caught.value.code, caught.value.message) == (DMS_NOT_CONNECTED, reason)
    assert guarded.get_change_set(ADMIN, change_set.id).items == []
    assert {row["result"] for row in audit_rows(db)[1:]} == {f"rejected: {DMS_NOT_CONNECTED}"}


def test_a_staged_change_cannot_be_edited_while_the_dms_is_not_connected(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    state = {"up": True}

    def signal() -> DmsConnection:
        return _signal(reachable=state["up"])()

    guarded = _guarded(db, adapter, signal)
    change_set = guarded.create_change_set(ADMIN)
    item = guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    state["up"] = False
    with pytest.raises(StagingError) as caught:
        guarded.edit_change(ADMIN, change_set.id, item.id, False)
    assert caught.value.code == DMS_NOT_CONNECTED
    guarded.discard_change(ADMIN, change_set.id, item.id)
    assert guarded.get_change_set(ADMIN, change_set.id).items == []


def test_manager_owned_settings_are_staged_while_the_dms_is_not_connected(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    guarded = _guarded(db, adapter, _signal(reachable=False))
    change_set = guarded.create_change_set(ADMIN)
    staged = guarded.stage_change(ADMIN, change_set.id, KEY_METRICS_RAW_DAYS, RAW_DAYS)
    assert staged.new_value == RAW_DAYS


def test_staging_is_unchanged_while_the_dms_is_connected(db: Database, adapter: SimulatedDmsAdapter) -> None:
    guarded = _guarded(db, adapter, _signal(reachable=True))
    change_set = guarded.create_change_set(ADMIN)
    staged = guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    assert staged.new_value is True


class _Switch:
    """A connection signal the test flips between answers."""

    def __init__(self, signal: Callable[[], DmsConnection]) -> None:
        self.signal = signal

    def __call__(self) -> DmsConnection:
        return self.signal()


@pytest.mark.parametrize(
    ("signal", "blocked"),
    [
        (_signal(reachable=True), False),
        (_signal(reachable=False), True),
        (_signal(reachable=True, version=False), True),
    ],
    ids=["connected", "not-connected", "version-not-confirmed"],
)
def test_a_staged_set_with_a_dms_change_waits_exactly_while_the_dms_is_not_connected(
    db: Database, adapter: SimulatedDmsAdapter, signal: Callable[[], DmsConnection], blocked: bool
) -> None:
    switch = _Switch(_signal(reachable=True))
    guarded = _guarded(db, adapter, switch)
    change_set = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    switch.signal = signal
    assert guarded.get_change_set(ADMIN, change_set.id).blocked is blocked
    assert [view.blocked for view in guarded.list_change_sets(ADMIN)] == [blocked]
    assert guarded.get_change_set(ADMIN, change_set.id).status == STATUS_STAGED


def test_a_set_with_only_manager_owned_changes_never_waits(db: Database, adapter: SimulatedDmsAdapter) -> None:
    switch = _Switch(_signal(reachable=True))
    guarded = _guarded(db, adapter, switch)
    only_manager = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, only_manager.id, KEY_METRICS_RAW_DAYS, RAW_DAYS)
    mixed = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, mixed.id, KEY_METRICS_RAW_DAYS, RAW_DAYS)
    guarded.stage_change(ADMIN, mixed.id, "spam.greylisting.enabled", True)
    switch.signal = _signal(reachable=False)
    assert guarded.get_change_set(ADMIN, only_manager.id).blocked is False
    assert guarded.get_change_set(ADMIN, mixed.id).blocked is True


def test_blocked_follows_the_signal_when_a_different_dms_replaces_the_previous_one(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    switch = _Switch(_signal(reachable=True))
    guarded = _guarded(db, adapter, switch)
    change_set = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    switch.signal = _signal(reachable=True, version=False)
    assert guarded.get_change_set(ADMIN, change_set.id).blocked is True
    switch.signal = _signal(reachable=True)
    assert guarded.get_change_set(ADMIN, change_set.id).blocked is False


def test_an_unguarded_service_never_blocks_and_a_guarded_one_refuses_prepare_and_apply_while_waiting(
    db: Database, adapter: SimulatedDmsAdapter, service: StagingService
) -> None:
    plain = service.create_change_set(ADMIN)
    service.stage_change(ADMIN, plain.id, "spam.greylisting.enabled", True)
    assert service.get_change_set(ADMIN, plain.id).blocked is False
    switch = _Switch(_signal(reachable=True))
    guarded = _guarded(db, adapter, switch)
    change_set = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    guarded.require_not_blocked(change_set.id)
    switch.signal = _signal(reachable=False)
    with pytest.raises(StagingError) as caught:
        guarded.require_not_blocked(change_set.id)
    assert caught.value.code == DMS_NOT_CONNECTED
    guarded.discard_change_set(ADMIN, change_set.id)
    guarded.require_not_blocked(change_set.id)
    assert guarded.get_change_set(ADMIN, change_set.id).blocked is False


def _waiting_set(db: Database, adapter: SimulatedDmsAdapter) -> tuple[StagingService, _Switch, int]:
    switch = _Switch(_signal(reachable=True))
    guarded = _guarded(db, adapter, switch)
    change_set = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", True)
    return guarded, switch, change_set.id


def test_rebase_is_refused_for_a_waiting_set_but_not_for_a_manager_owned_one(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    guarded, switch, identifier = _waiting_set(db, adapter)
    owned = guarded.create_change_set(ADMIN)
    guarded.stage_change(ADMIN, owned.id, KEY_METRICS_RAW_DAYS, RAW_DAYS)
    switch.signal = _signal(reachable=False)
    with pytest.raises(StagingError) as caught:
        guarded.rebase_change_set(ADMIN, identifier)
    assert caught.value.code == DMS_NOT_CONNECTED
    assert (audit_rows(db)[-1]["action"], audit_rows(db)[-1]["result"]) == (
        "changeset.rebase",
        f"rejected: {DMS_NOT_CONNECTED}",
    )
    assert guarded.rebase_change_set(ADMIN, owned.id).status == STATUS_STAGED
    with pytest.raises(StagingError) as unconnected:
        guarded.require_connected()
    assert unconnected.value.code == DMS_NOT_CONNECTED
    switch.signal = _signal(reachable=True)
    guarded.require_connected()
    assert guarded.rebase_change_set(ADMIN, identifier).status == STATUS_STAGED


def test_check_again_revalidates_a_connected_set_audits_it_and_never_applies(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    guarded, _switch, identifier = _waiting_set(db, adapter)
    guarded.edit_change(ADMIN, identifier, guarded.get_change_set(ADMIN, identifier).items[0].id, False)
    adapter.executed.clear()
    result = guarded.recheck_change_set(ADMIN, identifier)
    assert (result.valid, result.applied, result.change_set.validation_status) == (True, False, "valid")
    assert result.change_set.status == STATUS_STAGED
    assert set(adapter.executed) <= {"list-mailboxes", "list-aliases", OPERATION_READ_START_SETTINGS}
    last = audit_rows(db)[-1]
    assert (last["action"], last["result"], last["change_set_id"], last["actor"]) == (
        "changeset.recheck",
        "success",
        identifier,
        "admin",
    )


def test_check_again_voids_a_review_so_the_set_must_be_reviewed_again(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    guarded, _switch, identifier = _waiting_set(db, adapter)
    guarded.transition(ADMIN, identifier, STATUS_IN_REVIEW)
    assert guarded.recheck_change_set(ADMIN, identifier).change_set.status == STATUS_STAGED


@pytest.mark.parametrize(
    "signal",
    [
        _signal(reachable=False),
        _signal(reachable=True, version=False),
        _signal(reachable=True, adapter=False),
    ],
    ids=["not-connected", "version-not-confirmed", "no-adapter"],
)
def test_check_again_is_refused_while_the_dms_is_not_connected_and_is_audited(
    db: Database, adapter: SimulatedDmsAdapter, signal: Callable[[], DmsConnection]
) -> None:
    guarded, switch, identifier = _waiting_set(db, adapter)
    switch.signal = signal
    before = guarded.get_change_set(ADMIN, identifier)
    adapter.executed.clear()
    with pytest.raises(StagingError) as caught:
        guarded.recheck_change_set(ADMIN, identifier)
    assert (caught.value.code, caught.value.message) == (DMS_NOT_CONNECTED, signal().reason)
    assert adapter.executed == []
    after = guarded.get_change_set(ADMIN, identifier)
    assert (after.status, after.updated_at, after.items) == (before.status, before.updated_at, before.items)
    last = audit_rows(db)[-1]
    assert (last["action"], last["result"]) == ("changeset.recheck", f"rejected: {DMS_NOT_CONNECTED}")


def test_check_again_refuses_an_unknown_and_a_closed_set(db: Database, adapter: SimulatedDmsAdapter) -> None:
    guarded, _switch, identifier = _waiting_set(db, adapter)
    assert rejection_code(lambda: guarded.recheck_change_set(ADMIN, 999)) == "change_set_not_found"
    guarded.discard_change_set(ADMIN, identifier)
    assert rejection_code(lambda: guarded.recheck_change_set(ADMIN, identifier)) == "status_conflict"
    assert [row["result"] for row in audit_rows(db)[-3:]] == [
        "rejected: change_set_not_found",
        "success",
        "rejected: status_conflict",
    ]


def test_check_again_and_discard_need_the_staging_permission_and_a_denial_is_audited() -> None:
    database = fresh_database()
    RealSecurity(database, {"viewer": Role.READ_ONLY})
    service = build_staging(database)
    change_set = service.create_change_set(ADMIN)
    viewer = Actor("viewer", "10.0.0.9")
    for action in (service.recheck_change_set, service.discard_change_set):
        with pytest.raises(PermissionDeniedError):
            action(viewer, change_set.id)
    assert service.get_change_set(ADMIN, change_set.id).status == STATUS_STAGED
    assert [(row["action"], row["result"]) for row in audit_rows(database)[-2:]] == [
        ("changeset.recheck", "denied"),
        ("changeset.discard", "denied"),
    ]


def test_a_waiting_set_is_discarded_without_a_connection_and_the_discard_is_audited(
    db: Database, adapter: SimulatedDmsAdapter
) -> None:
    guarded, switch, identifier = _waiting_set(db, adapter)
    switch.signal = _signal(reachable=False)
    adapter.executed.clear()
    view = guarded.discard_change_set(ADMIN, identifier)
    assert (view.status, view.blocked) == ("discarded", False)
    assert adapter.executed == []
    last = audit_rows(db)[-1]
    assert (last["action"], last["result"], last["change_set_id"]) == ("changeset.discard", "success", identifier)
