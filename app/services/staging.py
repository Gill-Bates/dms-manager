#!/usr/bin/env python3
#
# app/services/staging.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Staging service: Change_Sets, staged changes, Configuration_Diff, dependencies and conflicts (Requirement 42).

Staging changes only the Management_Application_State. DMS is read through the adapter and never
written (42.1, 42.7). Every action checks its permission through the PermissionChecker and is audited
in the same transaction as the change, so an audit failure aborts the action (26.6). A password is hashed
at once and only the target hash is stored; the diff shows only the fact of the change (27.2, 27.3).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import (
    OPERATION_READ_START_SETTINGS,
    Classification,
    OperationStatus,
    Role,
    StartSettingReading,
    UnknownOperationError,
    operation,
)
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import (
    AuditEvent,
    ChangeSetRepository,
    DesiredStateRepository,
    Record,
    utc_now,
)
from app.schemas.domain import AliasKind, ObservationState, SettingScalar, ValueSource, alias_kind_of
from app.services.domain_removal import DomainRemovalPlan, plan_domain_removals
from app.services.mail_objects import (
    MAIL_OBJECT_TEMPLATES,
    AdapterInventoryProvider,
    DomainLifecycle,
    InventoryUnavailableError,
    Issue,
    MailObjectInventory,
    MailObjectValidator,
    PasswordPolicy,
    StagedChange,
)
from app.services.ports import (
    Actor,
    AuditSink,
    PasswordHasher,
    PermissionChecker,
    PermissionDeniedError,
)
from app.services.readiness import DmsConnection
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    MANAGER_INTERNAL_KEYS,
    STAGE_PERMISSION,
    ApplyClass,
    SettingDefinition,
    SettingsRegistry,
    SettingValueError,
    UnknownSettingError,
    logical_key,
    template_value,
)

logger = logging.getLogger(__name__)
# Change set state changes worth one INFO line; staging a single value stays in the audit trail only.
_LOGGED_ACTIONS = frozenset({"changeset.create", "changeset.discard", "changeset.rebase", "changeset.transition"})

PERMISSION_STAGE = STAGE_PERMISSION
POSTMASTER = "postmaster"
PERMISSION_VIEW = "config.view"
PERMISSION_APPLY = "changeset.apply"

STATUS_STAGED = "staged"
STATUS_IN_REVIEW = "in_review"
STATUS_APPLYING = "applying"
STATUS_AWAITING_EXTERNAL = "awaiting_external_apply"
STATUS_SUCCEEDED = "succeeded"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_CONFLICTED = "conflicted"
STATUS_DISCARDED = "discarded"

STATUS_LABELS = {
    STATUS_STAGED: "staged",
    STATUS_IN_REVIEW: "in review",
    STATUS_APPLYING: "applying",
    STATUS_AWAITING_EXTERNAL: "awaiting external apply",
    STATUS_SUCCEEDED: "applied",
    STATUS_PARTIAL: "partially applied",
    STATUS_FAILED: "failed",
    STATUS_CONFLICTED: "conflicted",
    STATUS_DISCARDED: "discarded",
}
LABEL_LAST_APPROVED = "last approved"

# Transitions of the Change_Set lifecycle (design D.3). A reviewed set is discarded through "staged".
TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_STAGED: frozenset({STATUS_IN_REVIEW, STATUS_DISCARDED}),
    STATUS_IN_REVIEW: frozenset({STATUS_STAGED, STATUS_APPLYING}),
    STATUS_APPLYING: frozenset(
        {STATUS_SUCCEEDED, STATUS_PARTIAL, STATUS_FAILED, STATUS_CONFLICTED, STATUS_AWAITING_EXTERNAL}
    ),
    STATUS_AWAITING_EXTERNAL: frozenset(
        {STATUS_SUCCEEDED, STATUS_PARTIAL, STATUS_FAILED, STATUS_CONFLICTED, STATUS_DISCARDED}
    ),
    STATUS_CONFLICTED: frozenset({STATUS_STAGED}),
}
EDITABLE_STATUSES = frozenset({STATUS_STAGED, STATUS_IN_REVIEW})
# Only the Apply_Engine reaches these: they follow from execution, verification and the Desired_State_Snapshot.
ENGINE_ONLY_STATUSES = frozenset(
    {STATUS_APPLYING, STATUS_AWAITING_EXTERNAL, STATUS_SUCCEEDED, STATUS_PARTIAL, STATUS_FAILED, STATUS_CONFLICTED}
)
OPEN_STATUSES = frozenset({STATUS_STAGED, STATUS_IN_REVIEW, STATUS_APPLYING, STATUS_AWAITING_EXTERNAL})

VALIDATION_OPEN = "open"
VALIDATION_VALID = "valid"
VALIDATION_INVALID = "invalid"

MASKED_TEXT = "Password changed"
CHANGE_CREATED = "added"
CHANGE_CHANGED = "changed"
CHANGE_REMOVED = "removed"
CHANGE_RESET = "reset"
UNKNOWN_TEXT = "unknown"
RESET_TEXT = "Reset to DMS default"

DMS_NOT_CONNECTED = "dms_not_connected"

CONFLICT_STALE = "stale_base_revision"
CONFLICT_OVERLAP = "overlapping_key"
CONFLICT_DEPENDENCY = "shared_dependency"

_EXISTENCE_KEYS = frozenset({KEY_MAILBOX_EXISTS, KEY_DOMAIN_EXISTS})
_ALIAS_KEYS = frozenset({KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS})


class StagingError(Exception):
    """A staging request is rejected; ``code`` is stable, ``message`` is for the user."""

    def __init__(self, code: str, message: str, detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


class ChangeItemKind(StrEnum):
    """Whether an item sets a value or resets the setting to the DMS default (Requirement 4.7)."""

    SET = "set"
    RESET = "reset"


class ChangeItemView(BaseModel):
    """A staged change as shown to users; a sensitive value is never part of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    logical_key: str
    apply_class: str
    kind: ChangeItemKind = ChangeItemKind.SET
    old_value: Any = None
    new_value: Any = None
    sensitive: bool = False


class ChangeSetView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    creator: str
    created_at: str
    updated_at: str
    base_revision: int | None
    status: str
    status_label: str
    validation_status: str
    result: str | None
    journal_id: str | None
    content_digest: str
    items: list[ChangeItemView]
    # Derived from the connection signal on every read; never stored.
    blocked: bool = False


class RecheckResult(BaseModel):
    """The outcome of Check again: the change set after re-validation; nothing was applied."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    change_set: ChangeSetView
    valid: bool
    applied: bool = False


class DiffEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    logical_key: str
    change: str
    old_value: Any = None
    new_value: Any = None
    sensitive: bool = False
    text: str


class DependencyView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    requires_key: str
    satisfied: bool
    reason: str


class ConflictView(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    key: str | None = None
    related_key: str | None = None
    other_change_set_id: int | None = None
    other_creator: str | None = None
    detail: str


class SettingState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    change_set_id: int | None = None
    value: Any = None


@dataclass(frozen=True)
class StagingDependencies:
    """The collaborators of the service; the Auth_Module and Audit_Log bind ``permissions`` and ``audit``."""

    database: Database
    registry: SettingsRegistry
    adapter: DmsAdapter
    permissions: PermissionChecker
    audit: AuditSink
    hasher: PasswordHasher


@dataclass(frozen=True)
class StagingOptions:
    """Settings that default to the conservative answer where the gate proved nothing."""

    policy: PasswordPolicy = field(default_factory=PasswordPolicy)
    lifecycle: DomainLifecycle = field(default_factory=DomainLifecycle)
    confirmed_catch_all_self_entries: bool = False
    inventory: Callable[[], MailObjectInventory] | None = None
    clock: Callable[[], datetime] = utc_now
    changed: Callable[[], None] = lambda: None
    remember_password: Callable[[str, str, str], None] | None = None
    # None leaves staging unguarded; the container always passes the connection signal.
    connection: Callable[[], DmsConnection] | None = None


@dataclass
class _Action:
    """An action with the permission it needs and what its audit entry refers to."""

    name: str
    permission: str
    change_set_id: int | None = None
    target: str | None = None


def content_digest(base_revision: int | None, items: Iterable[Record]) -> str:
    """Digest of the Change_Set content; an Apply confirmation is bound to it (Requirement 43.21)."""
    material = [base_revision, sorted((item["logical_key"], item["kind"], item["new_value"]) for item in items)]
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _is_blocked(status: str, items: Iterable[Record], connection: DmsConnection | None) -> bool:
    """An open set with a DMS-backed change waits while the DMS is not connected; manager-owned keys never wait."""
    if connection is None or connection.connected or status not in EDITABLE_STATUSES | {STATUS_CONFLICTED}:
        return False
    return any(item["logical_key"] not in MANAGER_INTERNAL_KEYS for item in items)


class StagingService:
    """Creates and edits Change_Sets in the staging area."""

    def __init__(self, dependencies: StagingDependencies, options: StagingOptions | None = None) -> None:
        options = options or StagingOptions()
        self._db = dependencies.database
        self._registry = dependencies.registry
        self._adapter = dependencies.adapter
        self._permissions = dependencies.permissions
        self._audit = dependencies.audit
        self._hasher = dependencies.hasher
        self._changed = options.changed
        self._remember_password = options.remember_password
        self._connection = options.connection
        self._deferred = threading.local()
        self._scope = threading.local()
        self._policy = options.policy
        self._lifecycle = options.lifecycle
        self._validator = MailObjectValidator(
            dependencies.registry,
            lifecycle=self._lifecycle,
            confirmed_catch_all_self_entries=options.confirmed_catch_all_self_entries,
        )
        self._inventory = options.inventory or AdapterInventoryProvider(dependencies.adapter)
        self._change_sets = ChangeSetRepository(dependencies.database, options.clock)
        self._desired = DesiredStateRepository(dependencies.database, options.clock)

    def create_change_set(self, actor: Actor) -> ChangeSetView:
        """Open an empty Change_Set on the latest Desired_State revision."""
        action = _Action("changeset.create", PERMISSION_STAGE)

        def work() -> ChangeSetView:
            identifier = self._change_sets.create(actor.name, self._latest_revision())
            action.change_set_id = identifier
            return self._view(identifier)

        return self._act(actor, action, work)

    @contextmanager
    def atomic_changes(self) -> Iterator[None]:
        """Group staging actions while retaining the audit entry for a refused action.

        Notifications and in-memory password copies wait for the commit of the outermost group and are
        dropped when it fails.
        """
        outermost = getattr(self._deferred, "effects", None) is None
        if outermost:
            self._deferred.effects = []
        failure = None
        try:
            with self._db.transaction():
                try:
                    with self._db.transaction():
                        yield
                except (PermissionDeniedError, StagingError) as error:
                    refusal = getattr(error, "staging_refusal", None)
                    if refusal is not None:
                        self._audit_refusal(*refusal)
                    failure = error
        finally:
            effects = self._deferred.effects
            if outermost:
                self._deferred.effects = None
        if failure is not None:
            raise failure
        if outermost:
            for effect in effects:
                effect()

    def _after_commit(self, effect: Callable[[], None]) -> None:
        effects = getattr(self._deferred, "effects", None)
        if effects is None:
            effect()
        else:
            effects.append(effect)

    def stage_change(self, actor: Actor, change_set_id: int, key: str, value: object) -> ChangeItemView:
        """Stage one change of a Logical_Key (Requirement 42.1, 42.5, 39.13)."""

        def work() -> ChangeItemView:
            change_set = self._editable(change_set_id)
            definition = self._definition(key, actor)
            self._require_connection(definition)
            self._reject_restricted(definition)
            self._reject_direct_secret(definition)
            checked = self._checked(definition, key, value)
            items = self._items(change_set_id)
            self._reject_duplicate(items, key, resetting=False)
            self._validate_structure(items, StagedChange(key, checked))
            item_id = self._change_sets.add_item(
                change_set_id, key, self._current_value(key, definition), checked, definition.apply_class.value
            )
            self._after_edit(change_set)
            return self._item_view(self._required_item(item_id), definition)

        return self._act(actor, _Action("changeset.stage", PERMISSION_STAGE, change_set_id, key), work)

    def stage_reset(self, actor: Actor, change_set_id: int, key: str) -> ChangeItemView:
        """Stage the removal of a start setting's value file, so DMS falls back to its own default (Requirement 4.7)."""

        def work() -> ChangeItemView:
            change_set = self._editable(change_set_id)
            definition = self._definition(key, actor)
            self._require_connection(definition)
            self._reject_restricted(definition)
            if definition.apply_class is not ApplyClass.MAIL_SERVER_RECREATE:
                raise StagingError("reset_not_supported", f"{key} has no stored value that a reset could remove")
            self._reject_direct_secret(definition)
            self._reject_duplicate(self._items(change_set_id), key, resetting=True)
            written = self._read_written(key)
            if written is not None and written.value_source is ValueSource.PROFILE_FIXED:
                raise StagingError("profile_fixed_setting", f"{key} is fixed by the setup and cannot be reset")
            if self._already_default(key, written, change_set_id):
                raise StagingError("unchanged", f"{key} already uses the DMS default")
            old_value = None if written is None else written.value
            item_id = self._change_sets.add_reset_item(change_set_id, key, old_value, definition.apply_class.value)
            self._after_edit(change_set)
            return self._item_view(self._required_item(item_id), definition)

        return self._act(actor, _Action("changeset.reset", PERMISSION_STAGE, change_set_id, key), work)

    def stage_password(self, actor: Actor, change_set_id: int, address: str, password: str) -> ChangeItemView:
        """Stage a password change: policy check, then only the target hash is stored (Requirement 17.4, 27.2)."""
        key = logical_key(KEY_MAILBOX_CREDENTIAL, address)

        def work() -> ChangeItemView:
            change_set = self._editable(change_set_id)
            definition = self._definition(key, actor)
            self._require_connection(definition)
            problems = self._policy.problems(address, password)
            if problems:
                raise StagingError("password_policy", "; ".join(problems), {"problems": problems})
            items = self._items(change_set_id)
            self._validate_structure([i for i in items if i["logical_key"] != key], StagedChange(key, "x"))
            target_hash = self._hasher.hash(password)
            existing = next((item for item in items if item["logical_key"] == key), None)
            if existing is None:
                item_id = self._change_sets.add_item(
                    change_set_id, key, None, target_hash, definition.apply_class.value
                )
            else:
                item_id = int(existing["id"])
                self._change_sets.update_item(item_id, target_hash)
            self._after_edit(change_set)
            remembered.append((address, target_hash, password))
            return self._item_view(self._required_item(item_id), definition)

        remembered: list[tuple[str, str, str]] = []
        view = self._act(actor, _Action("changeset.stage_password", PERMISSION_STAGE, change_set_id, key), work)
        # Remembered only after the commit, so a rollback leaves no plaintext behind.
        if self._remember_password is not None:
            self._after_commit(lambda: self._remember_password(*remembered[-1]))
        return view

    def stage_operation(self, actor: Actor, change_set_id: int, operation_name: str) -> None:
        """An Operational_Action never belongs in a Change_Set (Requirement 42.11); always rejected."""

        def work() -> None:
            self._load(change_set_id)
            try:
                definition = operation(operation_name)
            except UnknownOperationError:
                raise StagingError("unknown_operation", f"{operation_name} is not an approved operation") from None
            if definition.classification is Classification.OPERATIONAL_ACTION:
                message = f"{operation_name} is an Operational_Action and cannot be added to a change set"
                raise StagingError("operational_action", message)
            raise StagingError("operation_not_stageable", "changes are staged exclusively through logical keys")

        self._act(actor, _Action("changeset.stage_operation", PERMISSION_STAGE, change_set_id, operation_name), work)

    def edit_change(self, actor: Actor, change_set_id: int, item_id: int, value: object) -> ChangeItemView:
        """Edit the new value of one staged change; an approved plan becomes invalid (Requirement 42.6)."""
        action = _Action("changeset.edit", PERMISSION_STAGE, change_set_id)

        def work() -> ChangeItemView:
            change_set = self._editable(change_set_id)
            item = self._item_of(change_set_id, item_id)
            action.target = item["logical_key"]
            definition = self._definition(item["logical_key"], actor)
            self._require_connection(definition)
            self._reject_restricted(definition)
            self._reject_direct_secret(definition)
            if item["kind"] == ChangeItemKind.RESET:
                raise StagingError("reset_not_editable", "a reset has no value; discard it and stage a value instead")
            checked = self._checked(definition, item["logical_key"], value)
            others = [other for other in self._items(change_set_id) if other["id"] != item_id]
            self._validate_structure(others, StagedChange(item["logical_key"], checked))
            self._change_sets.update_item(item_id, checked)
            self._after_edit(change_set)
            return self._item_view(self._required_item(item_id), definition)

        return self._act(actor, action, work)

    def discard_change(self, actor: Actor, change_set_id: int, item_id: int) -> None:
        """Remove one staged change; only the staging area changes (Requirement 42.7)."""
        action = _Action("changeset.discard_change", PERMISSION_STAGE, change_set_id)

        def work() -> None:
            change_set = self._editable(change_set_id)
            item = self._item_of(change_set_id, item_id)
            action.target = item["logical_key"]
            self._change_sets.delete_item(item_id)
            for companion in self._postmaster_companions(change_set_id, item):
                self._change_sets.delete_item(int(companion["id"]))
            self._after_edit(change_set)

        self._act(actor, action, work)

    def preview_domain_removals(self, actor: Actor, domains: Iterable[str]) -> dict[str, DomainRemovalPlan]:
        """What removing each domain takes with it, judged on the actor's own open change set."""
        self._permissions.require(actor, PERMISSION_VIEW)
        own = [
            record
            for record in self._change_sets.list_all()
            if record["creator"] == actor.name and record["status"] in EDITABLE_STATUSES
        ]
        items = self._items(int(max(own, key=lambda record: int(record["id"]))["id"])) if own else []
        return plan_domain_removals(domains, self._read_inventory(), self._staged(items), self._registry)

    def stage_domain_removal(self, actor: Actor, change_set_id: int, domain: str) -> DomainRemovalPlan:
        """Stage the removal of a domain with all its mailboxes and address or catch-all aliases in one step.

        The set is derived from the Actual_State and the staged changes, never from the caller. Staged
        creations inside the domain are discarded, and either everything is staged or nothing.
        """
        action = _Action("changeset.stage_domain_removal", PERMISSION_STAGE, change_set_id, domain)

        def work() -> DomainRemovalPlan:
            change_set = self._editable(change_set_id)
            self._require_connection()
            items = self._items(change_set_id)
            inventory = self._read_inventory()
            staged = self._staged(items)
            domain_key = logical_key(KEY_DOMAIN_EXISTS, domain)
            if not any(change.key == domain_key and change.value is True for change in staged) and (
                domain not in inventory.domains()
            ):
                raise StagingError("domain_not_managed", f"domain {domain} is not managed")
            plan = plan_domain_removals([domain], inventory, staged, self._registry)[domain]
            by_key = {item["logical_key"]: item for item in items}
            touched = self._stage_cascade(actor, change_set_id, inventory, plan, by_key)
            domain_item = by_key.get(domain_key)
            if domain_item is not None and domain_item["new_value"] is True:
                self._change_sets.delete_item(int(domain_item["id"]))
            elif domain_item is None and (domain in inventory.domains() or domain in self.manager_domains()):
                self._add_removal(actor, change_set_id, domain_key, True, False)
                touched.add(domain_key)
            for issue in self._validator.validate(inventory, self._staged(self._items(change_set_id))):
                if touched & set(issue.keys):
                    raise StagingError(issue.code.value, issue.message, dict(issue.detail))
            self._after_edit(change_set)
            return plan

        return self._act(actor, action, work)

    def _add_removal(self, actor: Actor, change_set_id: int, key: str, old: object, new: object) -> None:
        definition = self._definition(key, actor)
        self._change_sets.add_item(change_set_id, key, old, new, definition.apply_class.value)

    def _stage_cascade(
        self,
        actor: Actor,
        change_set_id: int,
        inventory: MailObjectInventory,
        plan: DomainRemovalPlan,
        by_key: dict[str, Record],
    ) -> set[str]:
        """Write the removals of the mailboxes and aliases of ``plan``; returns the keys it touched."""
        touched: set[str] = set()
        for address in plan.mailboxes:
            for template in (KEY_MAILBOX_QUOTA, KEY_MAILBOX_CREDENTIAL):
                attribute = by_key.get(logical_key(template, address))
                if attribute is not None:
                    self._change_sets.delete_item(int(attribute["id"]))
            key = logical_key(KEY_MAILBOX_EXISTS, address)
            touched.add(key)
            existing = by_key.get(key)
            if address not in inventory.mailboxes:
                if existing is not None:
                    self._change_sets.delete_item(int(existing["id"]))
            elif existing is None:
                self._add_removal(actor, change_set_id, key, True, False)
        for source in plan.aliases:
            key = logical_key(KEY_ALIAS_TARGETS, source)
            touched.add(key)
            existing = by_key.get(key)
            published = inventory.aliases.get((alias_kind_of(source), source))
            if published is None:
                if existing is not None:
                    self._change_sets.delete_item(int(existing["id"]))
            elif existing is None:
                self._add_removal(actor, change_set_id, key, list(published), [])
            else:
                self._change_sets.update_item(int(existing["id"]), [])
        return touched

    def _postmaster_companions(self, change_set_id: int, item: Record) -> list[Record]:
        """The staged postmaster creation that only exists because the discarded domain creation needed it."""
        domain = template_value(KEY_DOMAIN_EXISTS, item["logical_key"])
        if domain is None or item["new_value"] is not True:
            return []
        items = self._items(change_set_id)
        creation = logical_key(KEY_MAILBOX_EXISTS, f"{POSTMASTER}@{domain}")
        if not any(i["logical_key"] == creation and i["new_value"] is True for i in items):
            return []
        prefix = creation.removesuffix("exists")
        return [i for i in items if i["logical_key"].startswith(prefix)]

    def discard_change_set(self, actor: Actor, change_set_id: int) -> ChangeSetView:
        """Discard a whole Change_Set; one in AwaitingExternalApply needs the apply permission (Requirement 42.14)."""

        def work() -> ChangeSetView:
            change_set = self._load(change_set_id)
            status = change_set["status"]
            if status == STATUS_AWAITING_EXTERNAL:
                self._permissions.require(actor, PERMISSION_APPLY)
            elif status == STATUS_IN_REVIEW:
                self._change_sets.set_status(change_set_id, STATUS_STAGED)
            elif status != STATUS_STAGED:
                raise StagingError("status_conflict", f"a change set in status {STATUS_LABELS[status]} is kept")
            self._change_sets.set_status(change_set_id, STATUS_DISCARDED)
            return self._view(change_set_id)

        return self._act(actor, _Action("changeset.discard", PERMISSION_STAGE, change_set_id), work)

    def recheck_change_set(self, actor: Actor, change_set_id: int) -> RecheckResult:
        """Check again: re-validate an open set against the real state; it never applies and needs a connected DMS."""

        def work() -> RecheckResult:
            change_set = self._editable(change_set_id)
            if self._connection is not None:
                signal = self._connection()
                if not signal.connected:
                    raise StagingError(DMS_NOT_CONNECTED, signal.reason, {"state": signal.state.value})
            if any(self._is_mail_object(item["logical_key"]) for item in self._items(change_set_id)):
                self._read_inventory()
            self._after_edit(change_set)
            view = self._view(change_set_id)
            return RecheckResult(change_set=view, valid=view.validation_status == VALIDATION_VALID)

        return self._act(actor, _Action("changeset.recheck", PERMISSION_STAGE, change_set_id), work)

    def rebase_change_set(self, actor: Actor, change_set_id: int) -> ChangeSetView:
        """Move a Change_Set to the latest Desired_State revision; a confirmation is void afterwards (43.2)."""

        def work() -> ChangeSetView:
            change_set = self._load(change_set_id)
            if change_set["status"] not in EDITABLE_STATUSES | {STATUS_CONFLICTED}:
                raise StagingError("status_conflict", "the change set cannot be adjusted in this status")
            self._refuse_if_blocked(change_set)
            self._change_sets.set_base_revision(change_set_id, self._latest_revision())
            # The old values are re-read, so the next Apply compares against the state the user has now seen.
            for item in self._items(change_set_id):
                definition, _ = self._registry.lookup(item["logical_key"])
                self._change_sets.set_old_value(int(item["id"]), self._current_value(item["logical_key"], definition))
            self._change_sets.set_status(change_set_id, STATUS_STAGED)
            self._revalidate(change_set_id)
            return self._view(change_set_id)

        return self._act(actor, _Action("changeset.rebase", PERMISSION_STAGE, change_set_id), work)

    def transition(
        self,
        actor: Actor,
        change_set_id: int,
        new_status: str,
        *,
        result: str | None = None,
        journal_id: str | None = None,
    ) -> ChangeSetView:
        """Move a Change_Set between the editing statuses; execution statuses belong to the Apply_Engine."""

        def work() -> ChangeSetView:
            change_set = self._load(change_set_id)
            if new_status not in TRANSITIONS.get(change_set["status"], frozenset()):
                message = f"transition from {change_set['status']} to {new_status} is not allowed"
                raise StagingError("invalid_transition", message)
            if new_status in ENGINE_ONLY_STATUSES:
                raise StagingError("transition_reserved", f"only the apply engine sets {new_status}")
            if new_status == STATUS_IN_REVIEW:
                self.require_no_conflicts(actor, change_set_id)
            self._change_sets.set_status(change_set_id, new_status, result=result, journal_id=journal_id)
            return self._view(change_set_id)

        return self._act(actor, _Action("changeset.transition", PERMISSION_APPLY, change_set_id, new_status), work)

    def require_not_blocked(self, change_set_id: int) -> None:
        """Refuse prepare and apply of a change set that waits for the mail server; a no-op without a signal."""
        self._refuse_if_blocked(self._load(change_set_id))

    def require_connected(self) -> None:
        """Refuse an action that reads the mail server by nature while it is not connected; a no-op without a signal."""
        if self._connection is None:
            return
        signal = self._connection()
        if not signal.connected:
            raise StagingError(DMS_NOT_CONNECTED, signal.reason, {"state": signal.state.value})

    def _refuse_if_blocked(self, record: Record) -> None:
        if self._connection is None:
            return
        signal = self._connection()
        if _is_blocked(record["status"], self._items(int(record["id"])), signal):
            raise StagingError(DMS_NOT_CONNECTED, signal.reason, {"state": signal.state.value})

    def get_change_set(self, actor: Actor, change_set_id: int) -> ChangeSetView:
        self._permissions.require(actor, PERMISSION_VIEW)
        return self._view(change_set_id)

    def list_change_sets(
        self, actor: Actor, statuses: Iterable[str] | None = None, *, newest: int | None = None
    ) -> list[ChangeSetView]:
        """The change sets in creation order; the query applies ``statuses`` and keeps only the ``newest`` ones."""
        self._permissions.require(actor, PERMISSION_VIEW)
        records = self._change_sets.list_filtered(statuses, newest=newest)
        items = self._change_sets.items_of(int(record["id"]) for record in records)
        connection = None if self._connection is None else self._connection()
        return [self._view_of(record, items[int(record["id"])], connection) for record in records]

    def diff(self, actor: Actor, change_set_id: int) -> list[DiffEntry]:
        """The complete Configuration_Diff; a password shows only the fact of the change (Requirement 27.3)."""
        self._permissions.require(actor, PERMISSION_VIEW)
        self._load(change_set_id)
        return [self._diff_entry(item) for item in self._items(change_set_id)]

    def dependencies(self, actor: Actor, change_set_id: int) -> list[DependencyView]:
        """Dependencies of the staged settings on other settings, evaluated on the Candidate_State."""
        self._permissions.require(actor, PERMISSION_VIEW)
        self._load(change_set_id)
        items = self._items(change_set_id)
        effective = self._effective_values(items)
        views = []
        for item in items:
            definition, _ = self._registry.lookup(item["logical_key"])
            for dependency in definition.dependencies:
                if not dependency.when.holds(effective.get(dependency.when.key)):
                    continue
                satisfied = dependency.requires.holds(effective.get(dependency.requires.key))
                views.append(
                    DependencyView(
                        key=item["logical_key"],
                        requires_key=dependency.requires.key,
                        satisfied=satisfied,
                        reason=dependency.reason,
                    )
                )
        return views

    def conflicts(self, actor: Actor, change_set_id: int) -> list[ConflictView]:
        """Conflicts by base revision, overlapping keys and shared dependencies (Requirement 42.9).

        Results name keys and change set ids, never setting values. The other creator is shown
        because ``config.view``, required here, also exposes every change set's creator.
        """
        self._permissions.require(actor, PERMISSION_VIEW)
        return self._conflicts_of(change_set_id)

    def require_no_conflicts(self, actor: Actor, change_set_id: int, *, kinds: frozenset[str] | None = None) -> None:
        """Refuse a change set with unresolved conflicts of the given kinds (all kinds by default).

        An actor without ``config.view`` learns only the kinds and counts, never other change sets or keys.
        """
        found = [c for c in self._conflicts_of(change_set_id) if kinds is None or c.kind in kinds]
        if not found:
            return
        try:
            self._permissions.require(actor, PERMISSION_VIEW)
        except PermissionDeniedError:
            counts = Counter(c.kind for c in found)
            detail: dict[str, Any] = {"conflicts": [{"kind": kind, "count": counts[kind]} for kind in sorted(counts)]}
        else:
            detail = {
                "conflicts": [
                    c.model_dump(include={"kind", "key", "related_key", "other_change_set_id"}) for c in found
                ]
            }
        raise StagingError(
            "unresolved_conflicts",
            "the change set has unresolved conflicts; edit or remove the conflicting changes first",
            detail,
        )

    def _conflicts_of(self, change_set_id: int) -> list[ConflictView]:
        change_set = self._load(change_set_id)
        found = []
        current = self._latest_revision()
        if change_set["base_revision"] != current:
            found.append(
                ConflictView(
                    kind=CONFLICT_STALE,
                    detail=f"base revision {change_set['base_revision']} is outdated; current is {current}",
                )
            )
        own_items = self._items(change_set_id)
        own_tokens = {item["logical_key"]: self._tokens(item["logical_key"], item["new_value"]) for item in own_items}
        others = [o for o in self._change_sets.list_filtered(OPEN_STATUSES) if int(o["id"]) != change_set_id]
        other_items = self._change_sets.items_of(int(other["id"]) for other in others)
        for other in others:
            found += self._pairwise_conflicts(own_tokens, other, other_items[int(other["id"])])
        return found

    @property
    def registry(self) -> SettingsRegistry:
        return self._registry

    def approved_values(self, actor: Actor, keys: Iterable[str]) -> dict[str, Any]:
        """The last approved value of each given key that has one; sensitive settings are left out."""
        self._permissions.require(actor, PERMISSION_VIEW)
        approved = self._desired_values()
        return {key: approved[key] for key in keys if key in approved and not self._registry.lookup(key)[0].sensitive}

    def keys_with_overlapping_changes(self, actor: Actor) -> set[str]:
        """The keys that more than one open change set stages; the same facts as the overlap conflicts."""
        self._permissions.require(actor, PERMISSION_VIEW)
        return {
            conflict.key
            for record in self._change_sets.list_filtered(OPEN_STATUSES)
            for conflict in self._conflicts_of(int(record["id"]))
            if conflict.kind == CONFLICT_OVERLAP and conflict.key is not None
        }

    def setting_states(self, actor: Actor, key: str) -> list[SettingState]:
        """The states of one setting that staging knows: last approved and staged in a Change_Set (Requirement 42.8).

        "currently active" needs the confirmed Actual_State and Running_Configuration and is not decided here.
        """
        self._permissions.require(actor, PERMISSION_VIEW)
        definition = self._definition(key, actor)
        states = []
        approved = self._desired_values().get(key)
        if approved is not None:
            states.append(SettingState(label=LABEL_LAST_APPROVED, value=None if definition.sensitive else approved))
        for record in self._change_sets.list_all():
            item = next((i for i in self._items(int(record["id"])) if i["logical_key"] == key), None)
            if item is not None:
                value = None if definition.sensitive else item["new_value"]
                states.append(
                    SettingState(label=STATUS_LABELS[record["status"]], change_set_id=int(record["id"]), value=value)
                )
        return states

    def _act[T](self, actor: Actor, action: _Action, work: Callable[[], T]) -> T:
        outermost = not getattr(self._scope, "active", False)
        self._scope.active = True
        try:
            return self._act_scoped(actor, action, work)
        finally:
            if outermost:
                self._scope.active = False
                self._scope.inventory = None

    def _act_scoped[T](self, actor: Actor, action: _Action, work: Callable[[], T]) -> T:
        try:
            with self._db.transaction():
                # Checked under the write lock, so a revocation committed meanwhile is honoured.
                self._permissions.require(actor, action.permission)
                outcome = work()
                self._audit.record(self._event(actor, action, "success"))
        except PermissionDeniedError as error:
            self._audit_refusal(actor, action, "denied")
            error.staging_refusal = (actor, action, "denied")
            raise
        except StagingError as error:
            result = f"rejected: {error.code}"
            self._audit_refusal(actor, action, result)
            error.staging_refusal = (actor, action, result)
            raise
        if action.name in _LOGGED_ACTIONS:
            logger.info("staging %s change_set_id=%s", action.name.removeprefix("changeset."), action.change_set_id)
        self._after_commit(self._changed)
        return outcome

    def _audit_refusal(self, actor: Actor, action: _Action, result: str) -> None:
        # A rolled-back creation or an unknown id leaves no row the entry could refer to.
        known = action.change_set_id is not None and self._change_sets.get(action.change_set_id) is not None
        reference = _Action(action.name, action.permission, action.change_set_id if known else None, action.target)
        self._audit.record(self._event(actor, reference, result))

    @staticmethod
    def _event(actor: Actor, action: _Action, result: str) -> AuditEvent:
        return AuditEvent(
            actor=actor.name,
            action=action.name,
            result=result,
            target=action.target,
            source_ip=actor.source_ip,
            change_set_id=action.change_set_id,
        )

    def _load(self, change_set_id: int) -> Record:
        record = self._change_sets.get(change_set_id)
        if record is None:
            raise StagingError("change_set_not_found", f"change set {change_set_id} does not exist")
        return record

    def _editable(self, change_set_id: int) -> Record:
        record = self._load(change_set_id)
        if record["status"] not in EDITABLE_STATUSES:
            message = f"a change set in status {STATUS_LABELS[record['status']]} cannot be edited"
            raise StagingError("status_conflict", message)
        return record

    def _items(self, change_set_id: int) -> list[Record]:
        return self._change_sets.items(change_set_id)

    def _required_item(self, item_id: int) -> Record:
        item = self._change_sets.get_item(item_id)
        if item is None:
            raise StagingError("item_not_found", f"change {item_id} does not exist")
        return item

    def _item_of(self, change_set_id: int, item_id: int) -> Record:
        item = self._change_sets.get_item(item_id)
        if item is None or item["change_set_id"] != change_set_id:
            raise StagingError("item_not_found", f"change {item_id} does not belong to change set {change_set_id}")
        return item

    def _definition(self, key: str, actor: Actor) -> SettingDefinition:
        try:
            definition, _ = self._registry.lookup(key)
        except UnknownSettingError:
            raise StagingError("unmanaged_setting", f"{key} is not tracked in the settings registry") from None
        if definition.apply_class is ApplyClass.OPERATIONAL_ACTION:
            raise StagingError("operational_action", f"{key} is an Operational_Action and no change set content")
        if definition.required_permission != PERMISSION_STAGE:
            self._permissions.require(actor, definition.required_permission)
        return definition

    def _require_connection(self, definition: SettingDefinition | None = None) -> None:
        """Refuse a change that is written to DMS while the DMS connection signal is not connected."""
        if self._connection is None or (definition is not None and definition.key in MANAGER_INTERNAL_KEYS):
            return
        signal = self._connection()
        if not signal.connected:
            raise StagingError(DMS_NOT_CONNECTED, signal.reason, {"state": signal.state.value})

    @staticmethod
    def _reject_restricted(definition: SettingDefinition) -> None:
        if definition.restriction is not None:
            code = f"{definition.restriction.value}_setting"
            raise StagingError(code, f"{definition.key}: {definition.restriction_reason}")

    @staticmethod
    def _reject_direct_secret(definition: SettingDefinition) -> None:
        if definition.sensitive:
            message = "this value is staged only through the password procedure"
            raise StagingError("sensitive_setting", message)

    @staticmethod
    def _checked(definition: SettingDefinition, key: str, value: object) -> SettingScalar:
        try:
            return definition.validate_value(value)
        except SettingValueError as error:
            raise StagingError("invalid_value", error.reason, {"key": key}) from None

    @property
    def domains_need_request(self) -> bool:
        """Whether a new domain needs its own domain key even when a staged mailbox or alias uses it."""
        return not self._lifecycle.first_object_in_change_set

    def _is_mail_object(self, key: str) -> bool:
        definition, _ = self._registry.lookup(key)
        return definition.key in MAIL_OBJECT_TEMPLATES

    def _validate_structure(self, items: list[Record], new: StagedChange) -> None:
        """Reject the new change when it causes an issue; existing issues do not block it."""
        if not self._is_mail_object(new.key):
            return
        inventory = self._read_inventory()
        staged = self._staged(items)
        for issue in self._validator.validate(inventory, [*staged, new]):
            if new.key in issue.keys:
                raise StagingError(issue.code.value, issue.message, dict(issue.detail))

    def structural_issues(self, items: list[Record], inventory: MailObjectInventory) -> list[Issue]:
        """The issues of the staged mail objects against ``inventory``; Apply passes a fresh reading."""
        if not any(self._is_mail_object(item["logical_key"]) for item in items):
            return []
        staged = self._staged(items)
        keys = {item["logical_key"] for item in items}
        return [issue for issue in self._validator.validate(inventory, staged) if keys & set(issue.keys)]

    def _action_inventory(self) -> MailObjectInventory:
        """One inventory per action, so the validator's per-inventory cache serves every check of the change set."""
        scope = self._scope
        if getattr(scope, "inventory", None) is None:
            inventory = self._inventory()
            if not getattr(scope, "active", False):
                return inventory
            scope.inventory = inventory
        return scope.inventory

    def _read_inventory(self) -> MailObjectInventory:
        try:
            return self._action_inventory()
        except InventoryUnavailableError as error:
            message = f"the actual state of mailboxes and aliases cannot be determined ({error})"
            raise StagingError("inventory_unavailable", message) from None

    def _after_edit(self, change_set: Record) -> None:
        """An edit voids an approved plan: a reviewed set returns to "staged" (Requirement 42.6)."""
        change_set_id = int(change_set["id"])
        if change_set["status"] == STATUS_IN_REVIEW:
            self._change_sets.set_status(change_set_id, STATUS_STAGED)
        self._change_sets.touch(change_set_id)
        self._revalidate(change_set_id)

    def _revalidate(self, change_set_id: int) -> None:
        items = self._items(change_set_id)
        if not items:
            self._change_sets.set_validation_status(change_set_id, VALIDATION_OPEN)
            return
        problems = bool(self._dependency_violations(items))
        if any(self._is_mail_object(item["logical_key"]) for item in items):
            try:
                inventory = self._action_inventory()
            except InventoryUnavailableError:
                problems = True
            else:
                staged = self._staged(items)
                problems = problems or bool(self._validator.validate(inventory, staged))
        self._change_sets.set_validation_status(change_set_id, VALIDATION_INVALID if problems else VALIDATION_VALID)

    def manager_domains(self) -> list[str]:
        """Domains kept in the Desired_State; DMS knows one only once a mailbox or alias uses it."""
        domains = []
        for key, value in self._desired_values().items():
            definition, placeholders = self._registry.lookup(key)
            if definition.key == KEY_DOMAIN_EXISTS and value is True:
                domains.append(placeholders["domain"])
        return sorted(domains)

    def _staged(self, items: list[Record]) -> list[StagedChange]:
        domains = [StagedChange(logical_key(KEY_DOMAIN_EXISTS, domain), True) for domain in self.manager_domains()]
        staged = (item for item in items if item["kind"] != ChangeItemKind.RESET)
        return [*domains, *(StagedChange(item["logical_key"], item["new_value"]) for item in staged)]

    def _latest_revision(self) -> int | None:
        latest = self._desired.latest()
        return None if latest is None else int(latest["revision"])

    def _desired_values(self) -> dict[str, Any]:
        latest = self._desired.latest()
        if latest is None:
            return {}
        values = latest["payload"].get("values", {})
        return {key: value for key, value in values.items() if self._known_key(key)}

    def _known_key(self, key: str) -> bool:
        try:
            self._registry.lookup(key)
        except UnknownSettingError:
            return False
        return True

    def _effective_values(self, items: list[Record]) -> dict[str, Any]:
        values = self._desired_values()
        # A required key the Desired_State does not hold counts with the value its start file shows now.
        for key in self._required_keys(items) - values.keys():
            written = self._read_written(key)
            if written is not None and written.value_source is not ValueSource.NEVER_SET:
                values[key] = written.value
        for item in items:
            definition, _ = self._registry.lookup(item["logical_key"])
            if definition.sensitive:
                continue
            if item["kind"] == ChangeItemKind.RESET:
                values.pop(item["logical_key"], None)
            else:
                values[item["logical_key"]] = item["new_value"]
        return values

    def _required_keys(self, items: list[Record]) -> set[str]:
        required: set[str] = set()
        for item in items:
            definition, _ = self._registry.lookup(item["logical_key"])
            required.update(dependency.requires.key for dependency in definition.dependencies)
        return required

    def _dependency_violations(self, items: list[Record]) -> list[Any]:
        staged = {item["logical_key"] for item in items}
        violations = self._registry.check_dependencies(self._effective_values(items))
        return [v for v in violations if v.key in staged or v.requires_key in staged]

    def _current_value(self, key: str, definition: SettingDefinition) -> Any:
        """The value in the Actual_State at staging time; None when unknown or not readable."""
        if definition.sensitive:
            return None
        if definition.key in MAIL_OBJECT_TEMPLATES:
            return self._current_mail_value(key, definition)
        if definition.apply_class is ApplyClass.MAIL_SERVER_RECREATE:
            written = self._read_written(key)
            return None if written is None else written.value
        return self._read_state_value(key)

    def _read_written(self, key: str) -> StartSettingReading | None:
        """The stored start value of ``key``; None unless the adapter answered with a known reading."""
        call = OperationCall(operation=OPERATION_READ_START_SETTINGS, parameters={"keys": [key]}, role=Role.READ_ONLY)
        try:
            result = self._adapter.run_operation(call)
        except Exception:
            logger.warning("reading the stored start value of %s failed", key, exc_info=True)
            return None
        if result.status is not OperationStatus.SUCCEEDED:
            return None
        reading = next((r for r in result.data or () if r.key == key), None)
        return reading if reading is not None and reading.state == "known" else None

    def _already_default(self, key: str, written: StartSettingReading | None, change_set_id: int) -> bool:
        """True when the file is confirmed absent, no override is recorded and no open change set stages the key."""
        if written is None or written.value_source is not ValueSource.NEVER_SET or key in self._desired_values():
            return False
        return not any(
            item["logical_key"] == key
            for record in self._change_sets.list_all()
            if int(record["id"]) != change_set_id and record["status"] in OPEN_STATUSES
            for item in self._items(int(record["id"]))
        )

    @staticmethod
    def _reject_duplicate(items: list[Record], key: str, *, resetting: bool) -> None:
        existing = next((item for item in items if item["logical_key"] == key), None)
        if existing is None:
            return
        if existing["kind"] == ChangeItemKind.RESET:
            message = f"{key} is already staged as a reset; discard that change first"
        elif resetting:
            message = f"{key} is already staged with a value; discard that change first"
        else:
            message = f"{key} is already staged; edit the existing change instead"
        raise StagingError("already_staged", message)

    def _read_state_value(self, key: str) -> Any:
        try:
            value = self._adapter.read_state([key])[key]
        except Exception:
            logger.warning("reading the actual value of %s failed", key, exc_info=True)
            return None
        return value.value if value.state is ObservationState.KNOWN else None

    def _current_mail_value(self, key: str, definition: SettingDefinition) -> Any:
        _, placeholders = self._registry.lookup(key)
        if definition.key in _ALIAS_KEYS | _EXISTENCE_KEYS:
            inventory = self._read_inventory()
            if definition.key == KEY_DOMAIN_EXISTS and placeholders["domain"] in self.manager_domains():
                return True
            return self._inventory_value(inventory, definition.key, placeholders)
        return self._read_state_value(key)

    @staticmethod
    def _inventory_value(inventory: MailObjectInventory, template: str, placeholders: dict[str, str]) -> Any:
        if template == KEY_MAILBOX_EXISTS:
            return placeholders["address"] in inventory.mailboxes
        if template == KEY_DOMAIN_EXISTS:
            return placeholders["domain"] in inventory.domains()
        if template == KEY_REGEX_ALIAS_TARGETS:
            return list(inventory.aliases.get((AliasKind.REGEX, placeholders["pattern"]), ()))
        source = placeholders["alias"]
        return list(inventory.aliases.get((alias_kind_of(source), source), ()))

    def _item_view(self, item: Record, definition: SettingDefinition) -> ChangeItemView:
        sensitive = definition.sensitive
        return ChangeItemView(
            id=int(item["id"]),
            logical_key=item["logical_key"],
            apply_class=item["apply_class"],
            kind=ChangeItemKind(item["kind"]),
            old_value=None if sensitive else item["old_value"],
            new_value=None if sensitive else item["new_value"],
            sensitive=sensitive,
        )

    def _view(self, change_set_id: int) -> ChangeSetView:
        return self._view_of(self._load(change_set_id))

    def _view_of(
        self, record: Record, items: list[Record] | None = None, connection: DmsConnection | None = None
    ) -> ChangeSetView:
        change_set_id = int(record["id"])
        items = self._items(change_set_id) if items is None else items
        if connection is None and self._connection is not None:
            connection = self._connection()
        return ChangeSetView(
            blocked=_is_blocked(record["status"], items, connection),
            id=change_set_id,
            creator=record["creator"],
            created_at=record["created_at"],
            updated_at=record["updated_at"],
            base_revision=record["base_revision"],
            status=record["status"],
            status_label=STATUS_LABELS[record["status"]],
            validation_status=record["validation_status"],
            result=record["result"],
            journal_id=record["journal_id"],
            content_digest=content_digest(record["base_revision"], items),
            items=[self._item_view(item, self._registry.lookup(item["logical_key"])[0]) for item in items],
        )

    def _diff_entry(self, item: Record) -> DiffEntry:
        key = item["logical_key"]
        definition, _ = self._registry.lookup(key)
        if definition.sensitive:
            return DiffEntry(logical_key=key, change=CHANGE_CHANGED, sensitive=True, text=f"{key}: {MASKED_TEXT}")
        old, new = item["old_value"], item["new_value"]
        if item["kind"] == ChangeItemKind.RESET:
            return DiffEntry(logical_key=key, change=CHANGE_RESET, old_value=old, text=f"{key}: {RESET_TEXT}")
        change = CHANGE_CHANGED
        if definition.key in _EXISTENCE_KEYS:
            change = CHANGE_CREATED if new else CHANGE_REMOVED
        elif definition.key in _ALIAS_KEYS:
            if not new:
                change = CHANGE_REMOVED
            elif not old:
                change = CHANGE_CREATED
        shown_old = UNKNOWN_TEXT if old is None else json.dumps(old, ensure_ascii=False)
        shown_new = json.dumps(new, ensure_ascii=False)
        return DiffEntry(
            logical_key=key,
            change=change,
            old_value=old,
            new_value=new,
            text=f"{key}: {shown_old} → {shown_new}",
        )

    def _tokens(self, key: str, value: Any) -> tuple[set[str], set[str]]:
        """Strong tokens name what a change owns, weak ones what it depends on."""
        definition, placeholders = self._registry.lookup(key)
        strong = {f"key:{key}"}
        weak: set[str] = set()
        for dependency in definition.dependencies:
            weak |= {f"key:{dependency.when.key}", f"key:{dependency.requires.key}"}
        weak.discard(f"key:{key}")
        template = definition.key
        if "address" in placeholders:
            address = placeholders["address"]
            (strong if template == KEY_MAILBOX_EXISTS else weak).add(f"mailbox:{address}")
            weak.add(f"domain:{address.rsplit('@', 1)[1]}")
        if template == KEY_ALIAS_TARGETS:
            weak.add(f"domain:{placeholders['alias'].rsplit('@', 1)[1]}")
        if template in _ALIAS_KEYS:
            weak |= {f"mailbox:{target}" for target in value or () if isinstance(target, str)}
        if template == KEY_DOMAIN_EXISTS:
            strong.add(f"domain:{placeholders['domain']}")
        return strong, weak

    def _pairwise_conflicts(
        self, own_tokens: dict[str, tuple[set[str], set[str]]], other: Record, other_items: list[Record]
    ) -> list[ConflictView]:
        other_id = int(other["id"])
        creator = other["creator"]
        other_keys = {item["logical_key"] for item in other_items}
        found = [
            ConflictView(
                kind=CONFLICT_OVERLAP,
                key=key,
                other_change_set_id=other_id,
                other_creator=creator,
                detail=f"{key} is also staged in change set {other_id}",
            )
            for key in sorted(set(own_tokens) & other_keys)
        ]
        for item in other_items:
            if item["logical_key"] in own_tokens:
                continue
            other_strong, other_weak = self._tokens(item["logical_key"], item["new_value"])
            for key, (strong, weak) in sorted(own_tokens.items()):
                if (strong & other_weak) or (other_strong & weak):
                    found.append(
                        ConflictView(
                            kind=CONFLICT_DEPENDENCY,
                            key=key,
                            related_key=item["logical_key"],
                            other_change_set_id=other_id,
                            other_creator=creator,
                            detail=f"{key} is functionally related to {item['logical_key']} in change set {other_id}",
                        )
                    )
        return found
