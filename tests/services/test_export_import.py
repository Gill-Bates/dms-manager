#!/usr/bin/env python3
#
# Source file tests/services/test_export_import.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Property 8 and the rules of export and import (Requirements 28.5, 28.6)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.adapters.contract import OPERATIONS
from app.adapters.simulated import SimulatedDmsAdapter
from app.apply.model import CODE_MISSING_CREDENTIAL
from app.audit.service import AuditLog
from app.auth.roles import Role
from app.auth.service import AuthError, AuthErrorCode, Principal
from app.container import ServiceParts, Services, build_in_memory_services
from app.schemas.domain import AliasKind
from app.services.dms_views import DmsViewService, View
from app.services.export_import import (
    AliasEntry,
    DmsObjects,
    ExportDocument,
    MailboxEntry,
    ManagementData,
    TransferError,
    alias_target_key,
    domain_key,
    mailbox_key,
)
from app.services.ports import Actor, PermissionDeniedError
from app.services.staging import StagingError
from tests.api.support import LOGIN, fast_options

EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
DOMAINS = ("alpha.example.org", "beta.example.org", "gamma.example.org")
MAILBOX_NAMES = ("anna", "bob", "carol", "dave", "erin")
ALIAS_NAMES = ("sales", "info", "support", "team")
EXTERNAL = "partner@elsewhere.example.net"
REGEXES = (r"^help\..*@alpha\.example\.org$", r"^list-[0-9]+@beta\.example\.org$")
MAX_QUOTA = 10**9
ROOT = Actor("root", "10.0.0.1")
CHANGE_SETS = "SELECT * FROM change_sets"
SNAPSHOTS = "SELECT * FROM desired_state_snapshots"
AUDIT = "SELECT action, result FROM audit_log ORDER BY id"
STAGED_LOGIN = "A long enough passphrase 1"
WRONG_LOGIN = "not the right one!"


@dataclass
class Setup:
    services: Services
    adapter: SimulatedDmsAdapter
    admin: Principal

    @property
    def actor(self) -> Actor:
        return self.admin.actor


def build(users: Iterable[tuple[str, Role]] = ()) -> Setup:
    adapter = SimulatedDmsAdapter()
    services = build_in_memory_services(ServiceParts(adapter=adapter), fast_options())
    services.auth.create_initial_administrator("root", LOGIN)
    admin = services.auth.login("root", LOGIN, source_ip="10.0.0.1").principal
    for name, role in users:
        services.auth.create_user(admin, name, LOGIN, role, reauth_password=LOGIN)
    services.drift.refresh_snapshot()
    return Setup(services, adapter, admin)


CONFIGURATION_OPERATIONS = {op.name for op in OPERATIONS if op.classification.value == "configuration"}


def written(adapter: SimulatedDmsAdapter) -> list[str]:
    """The configuration operations the adapter executed."""
    return [name for name in adapter.executed if name in CONFIGURATION_OPERATIONS]


def rows(setup: Setup, query: str) -> list[dict[str, Any]]:
    return [dict(row) for row in setup.services.database.query_all(query)]


# Property 8: export/import round trip of the management data


@st.composite
def export_documents(draw: st.DrawFn) -> ExportDocument:
    """A document an export of a consistent mail server could produce: no alias loops, no address twice."""
    boxes = draw(st.lists(st.tuples(st.sampled_from(DOMAINS), st.sampled_from(MAILBOX_NAMES)), unique=True, max_size=8))
    addresses = [f"{name}@{domain}" for domain, name in boxes]
    mailboxes = [
        MailboxEntry(address=address, quota_bytes=draw(st.none() | st.integers(min_value=1, max_value=MAX_QUOTA)))
        for address in addresses
    ]
    targets = (
        st.lists(st.sampled_from([*addresses, EXTERNAL]), min_size=1, max_size=3, unique=True) if addresses else None
    )
    aliases: list[AliasEntry] = []
    if targets is not None:
        sources = draw(
            st.lists(st.tuples(st.sampled_from(DOMAINS), st.sampled_from(ALIAS_NAMES)), unique=True, max_size=4)
        )
        aliases = [AliasEntry(source=f"{name}@{domain}", targets=draw(targets)) for domain, name in sources]
        for pattern in draw(st.lists(st.sampled_from(REGEXES), unique=True, max_size=2)):
            aliases.append(AliasEntry(source=pattern, kind=AliasKind.REGEX, targets=draw(targets)))
    domains = {address.rsplit("@", 1)[1] for address in addresses} | {
        alias.source.rsplit("@", 1)[1] for alias in aliases if alias.kind.value != "regex"
    }
    return ExportDocument(dms_objects=DmsObjects(domains=sorted(domains), mailboxes=mailboxes, aliases=aliases))


@EXAMPLES
@given(document=export_documents())
def test_property_8_the_exported_import_plan_holds_the_same_data_and_dms_stays_unchanged(
    document: ExportDocument,
) -> None:
    setup = build()
    before = setup.adapter.state.snapshot()
    snapshots = rows(setup, SNAPSHOTS)

    plan = setup.services.transfer.import_dms_objects(setup.actor, document)

    assert plan.rejected == {}
    assert plan.document == document.normalized()
    assert ExportDocument.model_validate_json(plan.document.model_dump_json()) == plan.document
    assert setup.adapter.state.snapshot() == before
    assert rows(setup, SNAPSHOTS) == snapshots
    new_mailboxes = {box.address for box in (document.dms_objects or DmsObjects()).mailboxes}
    assert {item.address for item in plan.open_prerequisites} == new_mailboxes
    assert plan.apply_blocked is bool(new_mailboxes)
    exported = json.dumps(plan.document.model_dump(mode="json"))
    assert set(plan.document.model_dump()) == {"format", "format_version", "dms_objects", "management_data"}
    assert "$6$" not in exported
    assert "password" not in exported.casefold()


@EXAMPLES
@given(document=export_documents())
def test_property_8_an_exported_server_imports_into_an_empty_one_with_the_same_content(
    document: ExportDocument,
) -> None:
    source = build()
    objects = document.dms_objects or DmsObjects()
    for box in objects.mailboxes:
        source.adapter.state.mailboxes[box.address] = {"password_hash": "$6$seed$hash", "quota_bytes": box.quota_bytes}
    for alias in objects.aliases:
        source.adapter.state.aliases[(alias.kind.value, alias.source)] = list(alias.targets)

    exported = source.services.transfer.export_document(source.actor)
    target = build()
    plan = target.services.transfer.import_dms_objects(target.actor, exported)

    assert plan.document == exported
    assert exported == document.normalized()


def one_mailbox(address: str = "carol@alpha.example.org", quota: int | None = 2048) -> ExportDocument:
    return ExportDocument(dms_objects=DmsObjects(mailboxes=[MailboxEntry(address=address, quota_bytes=quota)]))


def test_an_import_creates_a_persistent_change_set_with_a_preview_and_changes_nothing_else() -> None:
    setup = build()
    before = setup.adapter.state.snapshot()

    plan = setup.services.transfer.import_dms_objects(setup.actor, one_mailbox())

    assert [(item.key, item.change) for item in plan.changes] == [
        ("mailbox.carol@alpha.example.org.exists", "added"),
        ("mailbox.carol@alpha.example.org.quota", "added"),
    ]
    stored = setup.services.staging.get_change_set(setup.actor, plan.change_set_id or 0)
    assert stored.status == "staged"
    assert {item.logical_key for item in stored.items} == {item.key for item in plan.changes}
    assert setup.adapter.state.snapshot() == before
    assert rows(setup, SNAPSHOTS) == []
    assert written(setup.adapter) == []


def test_a_new_mailbox_stays_blocked_until_a_password_is_staged() -> None:
    setup = build()
    setup.services.drift.confirm_initialization(setup.actor, setup.services.drift.preview_baseline(setup.actor).digest)
    plan = setup.services.transfer.import_dms_objects(setup.actor, one_mailbox(quota=None))
    change_set = plan.change_set_id or 0

    blocked = setup.services.engine.prepare(setup.actor, change_set)

    assert blocked.ready is False
    assert CODE_MISSING_CREDENTIAL in (blocked.preflight.codes() if blocked.preflight else set())
    assert plan.open_prerequisites[0].kind == "mailbox_password"
    assert written(setup.adapter) == []

    setup.services.staging.stage_password(setup.actor, change_set, "carol@alpha.example.org", STAGED_LOGIN)
    released = setup.services.engine.prepare(setup.actor, change_set)
    assert CODE_MISSING_CREDENTIAL not in (released.preflight.codes() if released.preflight else set())


def test_existing_objects_are_read_again_and_only_differences_are_staged() -> None:
    setup = build()
    setup.adapter.state.mailboxes["carol@alpha.example.org"] = {"password_hash": "$6$x$y", "quota_bytes": 1024}
    setup.services.drift.refresh_snapshot()

    changed = setup.services.transfer.import_dms_objects(setup.actor, one_mailbox(quota=2048))
    same = setup.services.transfer.import_dms_objects(setup.actor, one_mailbox(quota=1024))

    assert [(item.key, item.change) for item in changed.changes] == [
        ("mailbox.carol@alpha.example.org.quota", "changed")
    ]
    assert changed.open_prerequisites == []
    assert changed.apply_blocked is False
    assert same.change_set_id is None
    assert same.changes == []
    assert same.document == one_mailbox(quota=1024).normalized()
    assert len(rows(setup, CHANGE_SETS)) == 1


def test_a_refused_key_leaves_no_key_of_its_object_in_the_change_set(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = build()
    staging = setup.services.staging
    original = staging.stage_change

    def refuse_quota(actor: Actor, change_set_id: int, key: str, value: object) -> Any:
        if key.endswith(".quota"):
            raise StagingError("refused", "quota refused")
        return original(actor, change_set_id, key, value)

    monkeypatch.setattr(staging, "stage_change", refuse_quota)
    plan = setup.services.transfer.import_dms_objects(setup.actor, one_mailbox(quota=2048))

    assert plan.rejected == {"mailbox.carol@alpha.example.org.quota": "quota refused"}
    assert plan.changes == []
    assert plan.change_set_id is None
    assert rows(setup, "SELECT * FROM change_items") == []


def test_an_empty_domain_is_imported_as_a_manager_entity() -> None:
    setup = build()
    document = ExportDocument(dms_objects=DmsObjects(domains=["empty.example.org"]))

    plan = setup.services.transfer.import_dms_objects(setup.actor, document)

    assert plan.rejected == {}
    stored = setup.services.staging.get_change_set(setup.actor, plan.change_set_id or 0)
    assert [item.logical_key for item in stored.items] == ["domain.empty.example.org.exists"]


def test_a_missing_import_permission_prevents_any_change() -> None:
    setup = build([("viewer", Role.READ_ONLY)])
    viewer = Actor("viewer")

    with pytest.raises(PermissionDeniedError):
        setup.services.transfer.import_dms_objects(viewer, one_mailbox())

    assert rows(setup, CHANGE_SETS) == []
    assert setup.adapter.state.snapshot()["configuration"]["mailboxes"] == {}


def test_a_duplicate_entry_makes_the_document_invalid() -> None:
    with pytest.raises(ValidationError):
        DmsObjects(mailboxes=[MailboxEntry(address="a@alpha.example.org"), MailboxEntry(address="a@alpha.example.org")])
    with pytest.raises(ValidationError):
        ExportDocument.model_validate({"format": "other", "format_version": 1})
    with pytest.raises(ValidationError):
        ExportDocument.model_validate(
            {"dms_objects": {"mailboxes": [{"address": "a@alpha.example.org", "password": "x"}]}}
        )


def test_the_export_carries_no_password_and_keeps_the_two_parts_apart() -> None:
    setup = build()
    setup.adapter.state.mailboxes["anna@alpha.example.org"] = {"password_hash": "$6$secret$hash", "quota_bytes": 5}

    dms_only = setup.services.transfer.export_document(setup.actor)
    both = setup.services.transfer.export_document(setup.actor, include_management=True)

    assert dms_only.management_data is None
    assert both.management_data is not None
    assert both.management_data.role_permissions["operator"] == sorted(
        setup.services.auth.permissions_of(Role.OPERATOR)
    )
    assert "$6$" not in both.model_dump_json()
    assert "secret" not in both.model_dump_json()


def test_stale_dms_data_is_neither_exported_nor_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = build()
    real = DmsViewService.domains
    stale = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(DmsViewService, "domains", lambda self, actor: View(real(self, actor).status, [], stale))
    with pytest.raises(TransferError) as exported:
        setup.services.transfer.export_document(setup.actor)
    with pytest.raises(TransferError) as imported:
        setup.services.transfer.import_dms_objects(setup.actor, ExportDocument(dms_objects=DmsObjects()))
    assert exported.value.code == imported.value.code == "dms_data_stale"


def test_the_management_data_of_the_export_needs_the_settings_permission() -> None:
    setup = build([("clerk", Role.OPERATOR)])

    with pytest.raises(PermissionDeniedError):
        setup.services.transfer.export_document(Actor("clerk"), include_management=True)

    assert setup.services.transfer.export_document(Actor("clerk")).management_data is None


def test_exports_and_imports_are_audited() -> None:
    setup = build()

    setup.services.transfer.export_document(setup.actor)
    setup.services.transfer.import_dms_objects(setup.actor, one_mailbox())

    actions = [row["action"] for row in rows(setup, AUDIT)]
    assert "export.create" in actions
    assert "import.preview" in actions


READ_ONLY_ROLE = Role.READ_ONLY
READ_AND_STAGE = ["config.stage", "config.view"]
SESSION_MINUTES = 90


def management(permissions: list[str] | None = None, minutes: int | None = None) -> ManagementData:
    roles = {} if permissions is None else {READ_ONLY_ROLE.value: permissions}
    return ManagementData(role_permissions=roles, session_lifetime_minutes=minutes)


def test_roles_and_settings_take_the_regular_re_authentication_path() -> None:
    setup = build()
    before = setup.services.auth.permissions_of(READ_ONLY_ROLE)

    with pytest.raises(AuthError) as missing:
        setup.services.transfer.import_management_data(setup.admin, management(READ_AND_STAGE, SESSION_MINUTES))
    with pytest.raises(AuthError) as wrong:
        setup.services.transfer.import_management_data(
            setup.admin, management(READ_AND_STAGE, SESSION_MINUTES), reauth_password=WRONG_LOGIN
        )

    assert missing.value.code is AuthErrorCode.REAUTH_REQUIRED
    assert wrong.value.code is AuthErrorCode.REAUTH_FAILED
    assert setup.services.auth.permissions_of(READ_ONLY_ROLE) == before
    result = setup.services.transfer.import_management_data(
        setup.admin, management(READ_AND_STAGE, SESSION_MINUTES), reauth_password=LOGIN
    )
    assert result.changed == ["role:read_only", "setting:session.lifetime_minutes"]
    assert setup.services.auth.permissions_of(READ_ONLY_ROLE) == frozenset(READ_AND_STAGE)
    assert rows(setup, CHANGE_SETS) == []


def test_importing_the_same_management_data_again_changes_nothing() -> None:
    setup = build()
    data = management(READ_AND_STAGE, SESSION_MINUTES)
    setup.services.transfer.import_management_data(setup.admin, data, reauth_password=LOGIN)

    again = setup.services.transfer.import_management_data(setup.admin, data)

    assert again.changed == []


def test_a_missing_permission_stops_the_management_import_without_any_change() -> None:
    setup = build([("clerk", Role.OPERATOR)])
    clerk = setup.services.auth.login("clerk", LOGIN).principal
    before = setup.services.auth.permissions_of(READ_ONLY_ROLE)

    with pytest.raises(PermissionDeniedError):
        setup.services.transfer.import_management_data(clerk, management(READ_AND_STAGE, 60), reauth_password=LOGIN)

    assert setup.services.auth.permissions_of(READ_ONLY_ROLE) == before


@pytest.mark.parametrize(
    "data",
    [
        ManagementData(role_permissions={"administrator": ["config.view"]}),
        ManagementData(role_permissions={"nobody": ["config.view"]}),
        ManagementData(role_permissions={"read_only": ["users.manage"]}),
    ],
    ids=["not-configurable", "unknown-role", "not-assignable"],
)
def test_an_invalid_role_entry_is_refused_before_anything_is_applied(data: ManagementData) -> None:
    setup = build()
    before = setup.services.auth.permissions_of(READ_ONLY_ROLE)

    with pytest.raises(TransferError):
        setup.services.transfer.import_management_data(setup.admin, data, reauth_password=LOGIN)

    assert setup.services.auth.permissions_of(READ_ONLY_ROLE) == before


def test_an_invalid_session_lifetime_leaves_a_valid_role_change_unapplied() -> None:
    setup = build()
    before = setup.services.auth.permissions_of(READ_ONLY_ROLE)

    with pytest.raises(AuthError) as refused:
        setup.services.transfer.import_management_data(
            setup.admin, management(READ_AND_STAGE, 1), reauth_password=LOGIN
        )

    assert refused.value.code is AuthErrorCode.INVALID_INPUT
    assert setup.services.auth.permissions_of(READ_ONLY_ROLE) == before
    assert "role.set_permissions" not in [row["action"] for row in rows(setup, AUDIT)]


def test_a_failing_audit_write_takes_back_every_management_change(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = build()
    before = setup.services.auth.permissions_of(READ_ONLY_ROLE)
    original = AuditLog.record

    def record(self: AuditLog, event: Any) -> Any:
        if event.action == "setting.set" and event.result == "success":
            message = "audit store unavailable"
            raise RuntimeError(message)
        return original(self, event)

    monkeypatch.setattr(AuditLog, "record", record)
    with pytest.raises(RuntimeError):
        setup.services.transfer.import_management_data(
            setup.admin, management(READ_AND_STAGE, SESSION_MINUTES), reauth_password=LOGIN
        )

    assert setup.services.auth.permissions_of(READ_ONLY_ROLE) == before
    assert rows(setup, "SELECT key FROM settings_values WHERE key = 'session.lifetime_minutes'") == []
    assert "role.set_permissions" not in [row["action"] for row in rows(setup, AUDIT)]


class _RealLikeAdapter(SimulatedDmsAdapter):
    """Reports its version lock like a real adapter; otherwise the connection stays pending."""

    @staticmethod
    def version_lock_reason() -> None:
        return None


def build_with_lifecycle(first_object_in_change_set: bool) -> Setup:
    adapter = _RealLikeAdapter()
    adapter.simulated = first_object_in_change_set
    services = build_in_memory_services(ServiceParts(adapter=adapter), fast_options())
    services.auth.create_initial_administrator("root", LOGIN)
    admin = services.auth.login("root", LOGIN, source_ip="10.0.0.1").principal
    services.drift.refresh_snapshot()
    return Setup(services, adapter, admin)


def test_the_staged_logical_keys_keep_their_persisted_form() -> None:
    regex = r"^help\..*@alpha\.example\.org$"
    assert domain_key("alpha.example.org") == "domain.alpha.example.org.exists"
    assert mailbox_key("anna@alpha.example.org", "exists") == "mailbox.anna@alpha.example.org.exists"
    assert mailbox_key("anna@alpha.example.org", "quota") == "mailbox.anna@alpha.example.org.quota"
    plain = AliasEntry(source="sales@alpha.example.org", kind=AliasKind.ADDRESS, targets=["anna@alpha.example.org"])
    assert alias_target_key(plain) == "alias.sales@alpha.example.org.targets"
    pattern = AliasEntry(source=regex, kind=AliasKind.REGEX, targets=["anna@alpha.example.org"])
    assert alias_target_key(pattern) == f"regex-alias.{regex}.targets"


@pytest.mark.parametrize("first_object", [True, False], ids=["first-object", "explicit-domain"])
@pytest.mark.parametrize(
    "objects",
    [
        DmsObjects(mailboxes=[MailboxEntry(address="carol@new.example.org")]),
        DmsObjects(domains=["new.example.org"], mailboxes=[MailboxEntry(address="carol@new.example.org")]),
        DmsObjects(aliases=[AliasEntry(source="info@new.example.org", kind=AliasKind.ADDRESS, targets=[EXTERNAL])]),
        DmsObjects(domains=["new.example.org"]),
    ],
    ids=["mailbox", "listed-domain-and-mailbox", "alias", "empty-domain"],
)
def test_objects_in_a_new_domain_are_staged_under_both_domain_lifecycles(
    first_object: bool, objects: DmsObjects
) -> None:
    setup = build_with_lifecycle(first_object)

    plan = setup.services.transfer.import_dms_objects(setup.actor, ExportDocument(dms_objects=objects))

    assert plan.rejected == {}
    staged = {item.key for item in plan.changes}
    assert {f"mailbox.{box.address}.exists" for box in objects.mailboxes} <= staged
    assert {alias_target_key(alias) for alias in objects.aliases} <= staged
    implied = bool(objects.mailboxes or objects.aliases)
    assert ("domain.new.example.org.exists" in staged) is (not first_object or not implied)
