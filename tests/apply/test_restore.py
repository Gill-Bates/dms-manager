#!/usr/bin/env python3
#
# tests/apply/test_restore.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Restoring a Configuration_Snapshot and the external verification permission (Requirement 14.8, 45.11)."""

from __future__ import annotations

import hashlib
import json

import pytest

from app.apply.model import ApplyError
from app.db.sqlite.repositories import ConfigSnapshotRepository
from app.services.ports import Actor, PermissionDeniedError
from tests.apply.support import build_world
from tests.services.doubles import ADMIN

NOT_JSON = b"anna@example.org|{SHA512-CRYPT}hash\n"


def _add(world, file: str, content: bytes) -> int:
    change_set = world.stage({"mailbox.anna@example.org.quota": 100})
    return ConfigSnapshotRepository(world.database).add(
        change_set, file, content, hashlib.sha256(content).hexdigest(), encrypted=False
    )


@pytest.mark.parametrize(
    ("file", "content", "code"),
    [
        ("postfix-accounts.cf", NOT_JSON, "snapshot_not_restorable"),
        ("configuration-state.json", NOT_JSON, "snapshot_damaged"),
        ("configuration-state.json", b'{"schema": 1}', "snapshot_damaged"),
        ("configuration-state.json", b'{"schema": 99, "values": {}, "unknown": []}', "snapshot_damaged"),
        ("configuration-state.json", b'{"schema": 1, "values": {}, "unknown": "abc"}', "snapshot_damaged"),
        ("configuration-state.json", b'{"schema": 1, "values": {}, "unknown": [1]}', "snapshot_damaged"),
    ],
)
def test_foreign_or_malformed_snapshot_is_refused_with_a_controlled_error(file: str, content: bytes, code: str) -> None:
    world = build_world()
    world.initialize()
    with pytest.raises(ApplyError) as raised:
        world.engine.restore_snapshot(ADMIN, _add(world, file, content))
    assert raised.value.code == code


@pytest.mark.parametrize("file", ["postfix-accounts.cf", "configuration-state.json"])
def test_a_snapshot_of_a_file_that_did_not_exist_is_not_restorable_and_not_damaged(file: str) -> None:
    world = build_world()
    world.initialize()
    change_set = world.stage({"mailbox.anna@example.org.quota": 100})
    snapshot = ConfigSnapshotRepository(world.database).add(change_set, file, b"", "absent", encrypted=False)
    with pytest.raises(ApplyError) as raised:
        world.engine.restore_snapshot(ADMIN, snapshot)
    assert raised.value.code == "snapshot_not_restorable"


def test_regular_snapshot_of_an_apply_can_be_restored() -> None:
    world = build_world()
    world.initialize()
    outcome = world.apply({"mailbox.anna@example.org.quota": 100})
    snapshot = ConfigSnapshotRepository(world.database).for_change_set(outcome.change_set_id)[0]
    result = world.engine.restore_snapshot(ADMIN, int(snapshot["id"]))
    assert result.change_set is not None


def test_external_verification_without_permission_is_refused_before_anything_else() -> None:
    world = build_world()
    with pytest.raises(PermissionDeniedError):
        world.engine.verify_external_apply(1, actor=Actor("nobody", "10.0.0.2"))


def test_restore_names_the_address_of_a_missing_mailbox_even_with_dots_plus_and_percent() -> None:
    address = "a.b+c%d@example.org"
    world = build_world()
    world.initialize()
    content = json.dumps({"schema": 1, "values": {f"mailbox.{address}.exists": True}, "unknown": []}).encode()
    snapshot = _add(world, "configuration-state.json", content)

    result = world.engine.restore_snapshot(ADMIN, snapshot)

    assert result.needs_password == [address]
