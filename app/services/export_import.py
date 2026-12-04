#!/usr/bin/env python3
#
# app/services/export_import.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# app/services/export_import.py  # noqa: ERA001 - path header, not code; "import" in the file name trips the heuristic
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Export and import of the management data (Requirements 28.5, 28.6).

The export document keeps DMS objects (domains, mailboxes without passwords, aliases) apart from the
management data (role permissions, security settings). An import of DMS objects only ever creates a
persistent Change_Set with a preview: the staged entries are stored in SQLite, but no object reaches DMS
or the Desired_State without the regular Apply. A new mailbox has no password in the document; it stays an
open prerequisite and the Apply refuses it until a password is staged. Roles and settings take the regular
permission and re-authentication path of the Auth_Module and change nothing in a Change_Set.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.auth.roles import ASSIGNABLE_PERMISSIONS, CONFIGURABLE_ROLES, PERMISSION_SETTINGS, Role
from app.auth.service import SETTING_SESSION_MINUTES, AuthService, Principal
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import AuditEvent, SettingsRepository
from app.schemas.domain import Address, AliasKind, DomainName, check_alias_source
from app.services.dms_views import DmsViewService, View
from app.services.ports import Actor, AuditSink, PermissionChecker
from app.services.staging import PERMISSION_STAGE, PERMISSION_VIEW, StagingError, StagingService
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    logical_key,
)

FORMAT_NAME = "dms-manager-export"
FORMAT_VERSION = 1
ACTION_EXPORT = "export.create"
ACTION_IMPORT = "import.preview"
ACTION_IMPORT_MANAGEMENT = "import.management"
RESULT_SUCCESS = "success"
CHANGE_CREATED = "added"
CHANGE_CHANGED = "changed"
PREREQUISITE_CREDENTIAL = "mailbox_password"
_MAX_ENTRIES = 5000
_REASON_OPEN = "The document contains no password; creating the mailbox stays blocked until one is staged."


class TransferModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MailboxEntry(TransferModel):
    """A mailbox without its password; ``quota_bytes`` None means no limit."""

    address: Address
    quota_bytes: int | None = Field(default=None, ge=1)


class AliasEntry(TransferModel):
    source: str = Field(min_length=1, max_length=512)
    kind: AliasKind = AliasKind.ADDRESS
    targets: list[Address] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _source_matches_kind(self) -> Self:
        check_alias_source(self.kind, self.source)
        return self


class DmsObjects(TransferModel):
    """The DMS configuration objects; the lists are unique and kept sorted."""

    domains: list[DomainName] = Field(default_factory=list, max_length=_MAX_ENTRIES)
    mailboxes: list[MailboxEntry] = Field(default_factory=list, max_length=_MAX_ENTRIES)
    aliases: list[AliasEntry] = Field(default_factory=list, max_length=_MAX_ENTRIES)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        for label, identifiers in (
            ("domains", self.domains),
            ("mailboxes", [box.address for box in self.mailboxes]),
            ("aliases", [(alias.kind, alias.source) for alias in self.aliases]),
        ):
            if len(set(identifiers)) != len(identifiers):
                message = f"{label} contain a duplicate"
                raise ValueError(message)
        return self

    def normalized(self) -> DmsObjects:
        return DmsObjects(
            domains=sorted(self.domains),
            mailboxes=sorted(self.mailboxes, key=lambda box: box.address),
            aliases=sorted(self.aliases, key=lambda alias: (alias.kind.value, alias.source)),
        )


class ManagementData(TransferModel):
    """Roles and settings of the Management_App; no user, password, key or session."""

    role_permissions: dict[str, list[str]] = Field(default_factory=dict)
    session_lifetime_minutes: int | None = None


class ExportDocument(TransferModel):
    format: Literal["dms-manager-export"] = FORMAT_NAME
    format_version: Literal[1] = FORMAT_VERSION
    dms_objects: DmsObjects | None = None
    management_data: ManagementData | None = None

    def normalized(self) -> ExportDocument:
        return self.model_copy(
            update={"dms_objects": None if self.dms_objects is None else self.dms_objects.normalized()}
        )


class PlannedChange(TransferModel):
    key: str
    change: str
    value: Any = None


class OpenPrerequisite(TransferModel):
    kind: str
    address: str
    reason: str


class ImportPlan(TransferModel):
    """The preview of an import: what was staged, what was refused and what is still missing."""

    change_set_id: int | None
    changes: list[PlannedChange]
    rejected: dict[str, str]
    open_prerequisites: list[OpenPrerequisite]
    apply_blocked: bool
    document: ExportDocument


class ManagementImportResult(TransferModel):
    changed: list[str]


class TransferError(ValueError):
    """The document cannot be imported as given; ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _Unit:
    """The keys of one object that are staged together or not at all."""

    label: str
    keys: list[tuple[str, object, str]] = field(default_factory=list)


@dataclass(frozen=True)
class TransferDependencies:
    database: Database
    views: DmsViewService
    staging: StagingService
    auth: AuthService
    audit: AuditSink


def domain_key(domain: str) -> str:
    return logical_key(KEY_DOMAIN_EXISTS, domain)


def mailbox_key(address: str, attribute: str) -> str:
    template = KEY_MAILBOX_EXISTS if attribute == "exists" else KEY_MAILBOX_QUOTA
    return logical_key(template, address)


def alias_target_key(alias: AliasEntry) -> str:
    if alias.kind is AliasKind.REGEX:
        return logical_key(KEY_REGEX_ALIAS_TARGETS, alias.source)
    return logical_key(KEY_ALIAS_TARGETS, alias.source)


def _implied_domains(mailboxes: Iterable[MailboxEntry], aliases: Iterable[AliasEntry]) -> set[str]:
    """Domains that exist through a mailbox or a non-regex alias, so they need no separate creation."""
    domains = {box.address.rsplit("@", 1)[1] for box in mailboxes}
    domains |= {alias.source.rsplit("@", 1)[1] for alias in aliases if alias.kind is not AliasKind.REGEX}
    return domains


@dataclass(frozen=True)
class _Existing:
    """The mail objects DMS reports; a quota of 0 means no limit."""

    mailboxes: dict[str, int]
    aliases: dict[tuple[AliasKind, str], list[str]]
    domains: set[str]


class ExportImportService:
    def __init__(self, dependencies: TransferDependencies) -> None:
        self._views = dependencies.views
        self._staging = dependencies.staging
        self._auth = dependencies.auth
        self._audit = dependencies.audit
        self._permissions: PermissionChecker = dependencies.auth
        self._settings = SettingsRepository(dependencies.database)

    def export_document(self, actor: Actor, *, include_management: bool = False) -> ExportDocument:
        """DMS objects read from DMS; the management data only on request and with its own permission."""
        self._permissions.require(actor, PERMISSION_VIEW)
        objects = DmsObjects(
            domains=[domain.name for domain in self._current(self._views.domains(actor))],
            mailboxes=[
                MailboxEntry(address=box.address, quota_bytes=box.quota.limit_bytes or None)
                for box in self._current(self._views.mailboxes(actor))
            ],
            aliases=[
                AliasEntry(source=alias.source, kind=alias.kind, targets=list(alias.targets))
                for alias in self._current(self._views.aliases(actor))
            ],
        )
        management = self._management(actor) if include_management else None
        self._record(actor, ACTION_EXPORT, "management" if include_management else "dms")
        return ExportDocument(dms_objects=objects.normalized(), management_data=management).normalized()

    @staticmethod
    def _current(view: View) -> Any:
        """The data of a view that is read now; old data served after a failed read is never exported or diffed."""
        if view.stale_since is not None:
            message = f"DMS could not be read; the data shown is from {view.stale_since.isoformat()}"
            raise TransferError("dms_data_stale", message)
        return view.data

    def _management(self, actor: Actor) -> ManagementData:
        self._permissions.require(actor, PERMISSION_SETTINGS)
        stored = self._settings.get(SETTING_SESSION_MINUTES)
        return ManagementData(
            role_permissions={
                role.value: sorted(self._auth.permissions_of(role) & ASSIGNABLE_PERMISSIONS)
                for role in sorted(CONFIGURABLE_ROLES, key=lambda item: item.value)
            },
            session_lifetime_minutes=stored if isinstance(stored, int) else None,
        )

    def import_dms_objects(self, actor: Actor, document: ExportDocument) -> ImportPlan:
        """Stage the differences between document and DMS in a new Change_Set; nothing else changes.

        The exportable preview is read back from the stored Change_Set and the state DMS reports, not copied
        from the document, so it shows what an Apply of the plan would leave behind.
        """
        self._permissions.require(actor, PERMISSION_STAGE)
        objects = (document.dms_objects or DmsObjects()).normalized()
        existing = self._read_existing(actor)
        units, prerequisites = self._units(objects, existing)
        change_set_id: int | None = None
        changes: list[PlannedChange] = []
        rejected: dict[str, str] = {}
        if any(unit.keys for unit in units):
            change_set_id = self._staging.create_change_set(actor).id
            for unit in units:
                self._stage_unit(actor, change_set_id, unit, changes, rejected)
            if not changes:
                self._staging.discard_change_set(actor, change_set_id)
                change_set_id = None
        staged = self._staged_values(actor, change_set_id)
        preview = self._preview(objects, existing, staged)
        present = {box.address for box in (preview.dms_objects or DmsObjects()).mailboxes}
        open_prerequisites = [item for item in prerequisites if item.address in present]
        self._record(actor, ACTION_IMPORT, None if change_set_id is None else f"change_set:{change_set_id}")
        return ImportPlan(
            change_set_id=change_set_id,
            changes=changes,
            rejected=rejected,
            open_prerequisites=open_prerequisites,
            apply_blocked=bool(open_prerequisites),
            document=preview,
        )

    def _read_existing(self, actor: Actor) -> _Existing:
        """What DMS holds now, read again for every import."""
        return _Existing(
            mailboxes={box.address: box.quota.limit_bytes or 0 for box in self._current(self._views.mailboxes(actor))},
            aliases={
                (alias.kind, alias.source): list(alias.targets) for alias in self._current(self._views.aliases(actor))
            },
            domains={domain.name for domain in self._current(self._views.domains(actor))},
        )

    def _units(self, objects: DmsObjects, existing: _Existing) -> tuple[list[_Unit], list[OpenPrerequisite]]:
        """One unit per object of the document, with the keys that differ from what DMS holds now."""
        units: list[_Unit] = []
        prerequisites: list[OpenPrerequisite] = []
        used_domains = _implied_domains(objects.mailboxes, objects.aliases)
        requested = set(objects.domains)
        if self._staging.domains_need_request:
            requested |= used_domains
        for domain in sorted(requested):
            unit = _Unit(domain)
            if domain not in existing.domains and (domain not in used_domains or self._staging.domains_need_request):
                unit.keys.append((domain_key(domain), True, CHANGE_CREATED))
            units.append(unit)
        for box in objects.mailboxes:
            unit = _Unit(box.address)
            known = box.address in existing.mailboxes
            if not known:
                unit.keys.append((mailbox_key(box.address, "exists"), True, CHANGE_CREATED))
                prerequisites.append(
                    OpenPrerequisite(kind=PREREQUISITE_CREDENTIAL, address=box.address, reason=_REASON_OPEN)
                )
            wanted = box.quota_bytes or 0
            if wanted != existing.mailboxes.get(box.address, 0):
                unit.keys.append(
                    (mailbox_key(box.address, "quota"), wanted, CHANGE_CHANGED if known else CHANGE_CREATED)
                )
            units.append(unit)
        for alias in objects.aliases:
            unit = _Unit(f"{alias.kind.value}:{alias.source}")
            current = existing.aliases.get((alias.kind, alias.source))
            if current != alias.targets:
                kind = CHANGE_CREATED if current is None else CHANGE_CHANGED
                unit.keys.append((alias_target_key(alias), list(alias.targets), kind))
            units.append(unit)
        return units, prerequisites

    def _stage_unit(
        self, actor: Actor, change_set_id: int, unit: _Unit, changes: list[PlannedChange], rejected: dict[str, str]
    ) -> None:
        """Stage the keys of one object in one transaction; a refusal takes back all of its keys."""
        staged: list[PlannedChange] = []
        failed_key = ""
        try:
            with self._staging.atomic_changes():
                for key, value, kind in unit.keys:
                    failed_key = key
                    self._staging.stage_change(actor, change_set_id, key, value)
                    staged.append(PlannedChange(key=key, change=kind, value=value))
        except StagingError as error:
            rejected[failed_key] = error.message
            return
        changes.extend(staged)

    def _staged_values(self, actor: Actor, change_set_id: int | None) -> dict[str, Any]:
        if change_set_id is None:
            return {}
        stored = self._staging.get_change_set(actor, change_set_id)
        return {item.logical_key: item.new_value for item in stored.items}

    @staticmethod
    def _preview(objects: DmsObjects, existing: _Existing, staged: dict[str, Any]) -> ExportDocument:
        """The objects of the document as an Apply of the plan would leave them; refused objects are absent."""
        mailboxes = []
        for box in objects.mailboxes:
            if box.address not in existing.mailboxes and staged.get(mailbox_key(box.address, "exists")) is not True:
                continue
            quota = staged.get(mailbox_key(box.address, "quota"), existing.mailboxes.get(box.address, 0))
            mailboxes.append(MailboxEntry(address=box.address, quota_bytes=quota or None))
        aliases = []
        for alias in objects.aliases:
            targets = staged.get(alias_target_key(alias), existing.aliases.get((alias.kind, alias.source)))
            if targets is not None:
                aliases.append(AliasEntry(source=alias.source, kind=alias.kind, targets=list(targets)))
        implied = _implied_domains(mailboxes, aliases)
        domains = [
            domain
            for domain in objects.domains
            if domain in implied or domain in existing.domains or staged.get(domain_key(domain)) is True
        ]
        return ExportDocument(
            dms_objects=DmsObjects(domains=domains, mailboxes=mailboxes, aliases=aliases).normalized()
        )

    def import_management_data(
        self, principal: Principal, data: ManagementData, *, reauth_password: str | None = None
    ) -> ManagementImportResult:
        """Apply the differences through the Auth_Module: permission, re-authentication and audit as for any change.

        All differences are validated before the first write and commit together or not at all.
        """
        roles = {
            role: permissions
            for role, permissions in self._checked_roles(data).items()
            if permissions != self._auth.permissions_of(role) & ASSIGNABLE_PERMISSIONS
        }
        changed = [f"role:{role.value}" for role in roles]
        minutes = data.session_lifetime_minutes
        if minutes is None or minutes == self._settings.get(SETTING_SESSION_MINUTES):
            minutes = None
        else:
            changed.append(f"setting:{SETTING_SESSION_MINUTES}")
        self._auth.set_management_data(principal, roles, minutes, reauth_password=reauth_password)
        return ManagementImportResult(changed=changed)

    @staticmethod
    def _checked_roles(data: ManagementData) -> dict[Role, frozenset[str]]:
        roles: dict[Role, frozenset[str]] = {}
        for name, permissions in data.role_permissions.items():
            try:
                role = Role(name)
            except ValueError:
                message = f"unknown role: {name}"
                raise TransferError("unknown_role", message) from None
            if role not in CONFIGURABLE_ROLES:
                message = f"the role {name} is not configurable"
                raise TransferError("role_not_configurable", message)
            unknown = set(permissions) - ASSIGNABLE_PERMISSIONS
            if unknown:
                message = f"not assignable: {', '.join(sorted(unknown))}"
                raise TransferError("permission_unknown", message)
            roles[role] = frozenset(permissions)
        return roles

    def _record(self, actor: Actor, action: str, target: str | None) -> None:
        self._audit.record(
            AuditEvent(actor=actor.name, action=action, result=RESULT_SUCCESS, target=target, source_ip=actor.source_ip)
        )
