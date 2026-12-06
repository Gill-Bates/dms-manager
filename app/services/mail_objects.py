#!/usr/bin/env python3
#
# app/services/mail_objects.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Business validation of domains, mailboxes, aliases and quotas in the Candidate_State (Requirement 16 to 18).

The validator is a pure function over the Actual_State inventory and the staged changes. It reports
issues and never touches DMS. What the integration gate did not prove is switched by explicit options
that default to the conservative answer: a domain without mailbox or alias, a first object in a new
domain and the catch-all self entries are not accepted unless the caller states they are proven.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.adapters.base import DmsAdapter, OperationCall
from app.adapters.contract import OperationStatus, Role
from app.auth.passwords import MIN_PASSWORD_LENGTH, has_required_character_classes, is_common_password
from app.schemas.domain import CATCH_ALL_PREFIX, Address, AliasKind, DomainName, SettingScalar, alias_kind_of
from app.schemas.regex import check_alias_pattern as check_postfix_regex
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    SettingsRegistry,
    logical_key,
)

MAIL_OBJECT_TEMPLATES = frozenset(
    {
        KEY_DOMAIN_EXISTS,
        KEY_MAILBOX_EXISTS,
        KEY_MAILBOX_CREDENTIAL,
        KEY_MAILBOX_QUOTA,
        KEY_ALIAS_TARGETS,
        KEY_REGEX_ALIAS_TARGETS,
    }
)
_ADDRESS = TypeAdapter(Address)
_DOMAIN = TypeAdapter(DomainName)


class IssueCode(StrEnum):
    INVALID_ADDRESS = "invalid_address"
    DOMAIN_NOT_MANAGED = "domain_not_managed"
    DOMAIN_HAS_DEPENDENTS = "domain_has_dependents"
    DUPLICATE_ADDRESS = "duplicate_address"
    MAILBOX_NOT_FOUND = "mailbox_not_found"
    ALIAS_NOT_FOUND = "alias_not_found"
    ALIAS_LOOP = "alias_loop"
    REGEX_INVALID = "regex_invalid"


@dataclass(frozen=True)
class Issue:
    """One reason a staged structure is rejected."""

    code: IssueCode
    message: str
    keys: tuple[str, ...]
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StagedChange:
    """One staged logical change."""

    key: str
    value: SettingScalar


@dataclass(frozen=True)
class MailObjectInventory:
    """The Actual_State of mailboxes and aliases as the adapter reports it."""

    mailboxes: frozenset[str]
    aliases: Mapping[tuple[AliasKind, str], tuple[str, ...]]

    def domains(self) -> set[str]:
        """The domains that exist through a mailbox or an address or catch-all alias."""
        return _managed_domains(self.mailboxes, self.aliases)


@dataclass(frozen=True)
class DomainLifecycle:
    """A domain without entries is a Manager entity; DMS derives its domains from mailboxes and aliases."""

    first_object_in_change_set: bool = False


class InventoryUnavailableError(RuntimeError):
    """The Actual_State of mail objects could not be read."""


class AdapterInventoryProvider:
    """Reads the inventory through the adapter's read operations."""

    def __init__(self, adapter: DmsAdapter) -> None:
        self._adapter = adapter

    def __call__(self) -> MailObjectInventory:
        mailboxes = self._read("list-mailboxes")
        aliases = self._read("list-aliases")
        return MailObjectInventory(
            mailboxes=frozenset(box.address for box in mailboxes),
            aliases={(alias.kind, alias.source): tuple(alias.targets) for alias in aliases},
        )

    def _read(self, name: str) -> list[Any]:
        result = self._adapter.run_operation(OperationCall(operation=name, role=Role.READ_ONLY))
        if result.status is not OperationStatus.SUCCEEDED:
            message = f"{name}: {result.status.value}"
            raise InventoryUnavailableError(message)
        return list(result.data)


@dataclass(frozen=True)
class PasswordPolicy:
    """The mailbox password policy: configurable length bounds, and the content rules of the login policy."""

    min_length: int = MIN_PASSWORD_LENGTH
    max_length: int = 256

    @classmethod
    def requirements(cls) -> str:
        """The rules a form shows next to a new-password field; the checks themselves are in `problems`."""
        return (
            f"at least {cls.min_length} characters with 3 of: uppercase, lowercase, digit, special character; "
            "no common password"
        )

    def problems(self, address: str, password: str) -> list[str]:
        found = []
        if len(password) < self.min_length:
            found.append(f"at least {self.min_length} characters required")
        if len(password) > self.max_length:
            found.append(f"at most {self.max_length} characters allowed")
        if any(ord(char) < ord(" ") or ord(char) == ord("\x7f") for char in password):
            found.append("control characters are not allowed")
        if password.casefold() in {address.casefold(), address.split("@", 1)[0].casefold()}:
            found.append("the password must not match the address or its local part")
        if is_common_password(password):
            found.append("the password is too common")
        if not has_required_character_classes(password):
            found.append("3 of 4 required: uppercase letter, lowercase letter, digit, special character")
        return found


def address_collisions(addresses: Iterable[str]) -> set[tuple[str, str]]:
    """Pairs (inner, outer) of distinct addresses where one is a substring of the other."""
    known = set(addresses)
    sizes = {len(address) for address in known}
    return {pair for address in known for pair in _inner_collisions(address, known, sizes)}


def _inner_collisions(address: str, known: set[str], sizes: set[int]) -> set[tuple[str, str]]:
    """Pairs (inner, address) for the entries of `known` that are substrings of `address`."""
    return {
        (part, address)
        for size in sizes
        if size < len(address)
        for start in range(len(address) - size + 1)
        if (part := address[start : start + size]) in known
    }


def _collisions_of(address: str, known: set[str], sizes: set[int]) -> set[tuple[str, str]]:
    """All collision pairs of `address` against `known`, in both directions."""
    inner = _inner_collisions(address, known, sizes)
    return inner | {(address, other) for other in known if other != address and address in other}


@dataclass
class _Candidate:
    mailboxes: set[str]
    aliases: dict[tuple[AliasKind, str], list[str]]
    domains_requested: dict[str, bool] = field(default_factory=dict)
    created_mailboxes: set[str] = field(default_factory=set)
    created_aliases: set[tuple[AliasKind, str]] = field(default_factory=set)
    touched: set[str] = field(default_factory=set)


def _domain_of(address: str) -> str:
    return address.rsplit("@", 1)[1]


def _alias_domain(kind: AliasKind, source: str) -> str:
    """The domain of an address or catch-all alias source; a regex alias has none and must not be passed."""
    return source.removeprefix(CATCH_ALL_PREFIX) if kind is AliasKind.CATCH_ALL else _domain_of(source)


_MAILBOX_ATTRIBUTE_KEYS = frozenset({KEY_MAILBOX_QUOTA, KEY_MAILBOX_CREDENTIAL})


class MailObjectValidator:
    """Validates staged mail-object changes against the Actual_State inventory."""

    def __init__(
        self,
        registry: SettingsRegistry,
        *,
        lifecycle: DomainLifecycle | None = None,
        confirmed_catch_all_self_entries: bool = False,
    ) -> None:
        self._registry = registry
        self._lifecycle = lifecycle or DomainLifecycle()
        self._self_entries = confirmed_catch_all_self_entries
        self._baseline: tuple[MailObjectInventory, set[str], set[tuple[str, str]]] | None = None

    def validate(self, inventory: MailObjectInventory, changes: Sequence[StagedChange]) -> list[Issue]:
        """All issues of the Candidate_State that results from the changes."""
        issues: list[Issue] = []
        candidate = _Candidate(
            mailboxes=set(inventory.mailboxes), aliases={key: list(value) for key, value in inventory.aliases.items()}
        )
        mail_changes = [change for change in changes if self._is_mail_object(change.key)]
        # Attributes are judged against the final structure, so their order against exists changes is irrelevant.
        mail_changes.sort(key=lambda change: self._registry.lookup(change.key)[0].key in _MAILBOX_ATTRIBUTE_KEYS)
        for change in mail_changes:
            issues += self._apply(inventory, candidate, change)
        issues += self._check_duplicates(candidate)
        issues += self._check_substrings(inventory, candidate)
        issues += self._check_domains(inventory, candidate)
        issues += self._check_loops(candidate)
        return issues

    def _is_mail_object(self, key: str) -> bool:
        try:
            definition, _ = self._registry.lookup(key)
        except KeyError:
            return False
        return definition.key in MAIL_OBJECT_TEMPLATES

    def _apply(self, inventory: MailObjectInventory, candidate: _Candidate, change: StagedChange) -> list[Issue]:
        definition, placeholders = self._registry.lookup(change.key)
        handlers = {
            KEY_MAILBOX_EXISTS: self._apply_mailbox,
            KEY_MAILBOX_QUOTA: self._apply_mailbox_attribute,
            KEY_MAILBOX_CREDENTIAL: self._apply_mailbox_attribute,
            KEY_ALIAS_TARGETS: self._apply_alias,
            KEY_REGEX_ALIAS_TARGETS: self._apply_regex_alias,
            KEY_DOMAIN_EXISTS: self._apply_domain,
        }
        return handlers[definition.key](inventory, candidate, change, placeholders)

    def _apply_mailbox(
        self, inventory: MailObjectInventory, candidate: _Candidate, change: StagedChange, placeholders: dict[str, str]
    ) -> list[Issue]:
        address = placeholders["address"]
        if (problem := self._address_issue(address, change.key)) is not None:
            return [problem]
        candidate.touched.add(address)
        if change.value:
            if address in inventory.mailboxes:
                return [self._duplicate(address, change.key, "as a mailbox")]
            candidate.created_mailboxes.add(address)
            candidate.mailboxes.add(address)
            return []
        if address not in candidate.mailboxes:
            return [Issue(IssueCode.MAILBOX_NOT_FOUND, f"mailbox {address} does not exist", (change.key,))]
        candidate.mailboxes.discard(address)
        return []

    def _apply_mailbox_attribute(
        self, _inventory: MailObjectInventory, candidate: _Candidate, change: StagedChange, placeholders: dict[str, str]
    ) -> list[Issue]:
        address = placeholders["address"]
        if (problem := self._address_issue(address, change.key)) is not None:
            return [problem]
        if address not in candidate.mailboxes:
            return [Issue(IssueCode.MAILBOX_NOT_FOUND, f"mailbox {address} does not exist", (change.key,))]
        return []

    def _apply_alias(
        self, inventory: MailObjectInventory, candidate: _Candidate, change: StagedChange, placeholders: dict[str, str]
    ) -> list[Issue]:
        source = placeholders["alias"]
        kind = alias_kind_of(source)
        problem = self._source_issue(kind, source, change.key)
        targets = [] if not isinstance(change.value, list) else change.value
        issues = [problem] if problem is not None else []
        issues += [issue for target in targets if (issue := self._address_issue(target, change.key)) is not None]
        if issues:
            return issues
        return self._store_alias(inventory, candidate, (kind, source), targets, change.key)

    def _apply_regex_alias(
        self, inventory: MailObjectInventory, candidate: _Candidate, change: StagedChange, placeholders: dict[str, str]
    ) -> list[Issue]:
        pattern = placeholders["pattern"]
        targets = [] if not isinstance(change.value, list) else change.value
        issues = [issue for target in targets if (issue := self._address_issue(target, change.key)) is not None]
        problem = check_postfix_regex(pattern) if targets else None
        if problem is not None:
            message = f"invalid regular expression at position {problem.position + 1}: {problem.reason}"
            issues.append(
                Issue(
                    IssueCode.REGEX_INVALID,
                    message,
                    (change.key,),
                    {"position": problem.position, "reason": problem.reason},
                )
            )
        if issues:
            return issues
        return self._store_alias(inventory, candidate, (AliasKind.REGEX, pattern), targets, change.key)

    def _store_alias(
        self,
        inventory: MailObjectInventory,
        candidate: _Candidate,
        identity: tuple[AliasKind, str],
        targets: list[str],
        key: str,
    ) -> list[Issue]:
        kind, source = identity
        if not targets:
            if identity not in candidate.aliases:
                return [Issue(IssueCode.ALIAS_NOT_FOUND, f"alias {source} does not exist", (key,))]
            del candidate.aliases[identity]
            candidate.touched.add(source)
            return []
        if identity not in inventory.aliases:
            candidate.created_aliases.add(identity)
        candidate.aliases[identity] = list(targets)
        if kind is not AliasKind.REGEX:
            candidate.touched.add(source)
        return []

    def _apply_domain(
        self, _inventory: MailObjectInventory, candidate: _Candidate, change: StagedChange, placeholders: dict[str, str]
    ) -> list[Issue]:
        domain = placeholders["domain"]
        try:
            _DOMAIN.validate_python(domain)
        except ValidationError:
            return [Issue(IssueCode.INVALID_ADDRESS, f"invalid domain name {domain}", (change.key,))]
        candidate.domains_requested[domain] = bool(change.value)
        return []

    @staticmethod
    def _address_issue(address: str, key: str) -> Issue | None:
        try:
            _ADDRESS.validate_python(address)
        except ValidationError:
            return Issue(IssueCode.INVALID_ADDRESS, f"invalid address {address}", (key,))
        return None

    def _source_issue(self, kind: AliasKind, source: str, key: str) -> Issue | None:
        if kind is AliasKind.CATCH_ALL:
            try:
                _DOMAIN.validate_python(source.removeprefix(CATCH_ALL_PREFIX))
            except ValidationError:
                return Issue(IssueCode.INVALID_ADDRESS, f"invalid catch-all {source}", (key,))
            return None
        return self._address_issue(source, key)

    @staticmethod
    def _duplicate(address: str, key: str, existing_as: str) -> Issue:
        return Issue(
            IssueCode.DUPLICATE_ADDRESS,
            f"address {address} already exists {existing_as}",
            (key,),
            {"address": address},
        )

    def _check_duplicates(self, candidate: _Candidate) -> list[Issue]:
        issues = []
        for address in sorted(candidate.created_mailboxes):
            key = logical_key(KEY_MAILBOX_EXISTS, address)
            clash = (AliasKind.ADDRESS, address)
            if clash in candidate.aliases and not self._is_self_entry(candidate, address):
                issues.append(self._duplicate(address, key, "as an alias"))
        for kind, source in sorted(candidate.created_aliases, key=lambda entry: entry[1]):
            if kind is not AliasKind.ADDRESS:
                continue
            key = logical_key(KEY_ALIAS_TARGETS, source)
            if source in candidate.mailboxes and not self._is_self_entry(candidate, source):
                issues.append(self._duplicate(source, key, "as a mailbox"))
        return issues

    @staticmethod
    def _addresses(mailboxes: Iterable[str], aliases: Iterable[tuple[AliasKind, str]]) -> set[str]:
        return set(mailboxes) | {source for kind, source in aliases if kind is AliasKind.ADDRESS}

    def _inventory_collisions(self, inventory: MailObjectInventory) -> tuple[set[str], set[tuple[str, str]]]:
        """Addresses and collisions of the inventory, computed once per inventory instance."""
        if self._baseline is None or self._baseline[0] is not inventory:
            base = self._addresses(inventory.mailboxes, inventory.aliases)
            self._baseline = (inventory, base, address_collisions(base))
        return self._baseline[1], self._baseline[2]

    def _check_substrings(self, inventory: MailObjectInventory, candidate: _Candidate) -> list[Issue]:
        """Decision ADR-001 (Op 9): DMS 17.0.0 resolves addresses by substring, so no address may contain another."""
        known = self._addresses(candidate.mailboxes, candidate.aliases)
        base, before = self._inventory_collisions(inventory)
        # Collisions among unchanged addresses carry over; only added addresses are compared again.
        now = {pair for pair in before if known.issuperset(pair)}
        sizes = {len(address) for address in known}
        for address in known - base:
            now |= _collisions_of(address, known, sizes)
        keys = {address: logical_key(KEY_MAILBOX_EXISTS, address) for address in candidate.created_mailboxes}
        keys |= {
            source: logical_key(KEY_ALIAS_TARGETS, source)
            for kind, source in candidate.created_aliases
            if kind is AliasKind.ADDRESS
        }
        issues = [
            self._substring_issue(inner, outer, tuple(keys[a] for a in (inner, outer) if a in keys), existing=False)
            for inner, outer in sorted(now)
            if keys.keys() & {inner, outer}
        ]
        # An inventory that already collides blocks every change that does not reduce the collisions.
        if before and not issues and (now - before or len(now) >= len(before)) and candidate.touched:
            inner, outer = min(before)
            keys = tuple(logical_key(KEY_MAILBOX_EXISTS, a) for a in sorted(candidate.touched))
            issues.append(self._substring_issue(inner, outer, keys, existing=True))
        return issues

    @staticmethod
    def _substring_issue(inner: str, outer: str, keys: tuple[str, ...], *, existing: bool) -> Issue:
        reason = "present in the inventory, writing blocked until cleanup" if existing else "not allowed"
        return Issue(
            IssueCode.DUPLICATE_ADDRESS,
            f"address {inner} is a substring of {outer}: {reason}",
            keys,
            {"address": inner, "contained_in": outer, "reason": "address_substring", "existing": existing},
        )

    def _is_self_entry(self, candidate: _Candidate, address: str) -> bool:
        """A confirmed catch-all self entry: the address delivers to its own mailbox next to a catch-all."""
        if not self._self_entries or address not in candidate.mailboxes:
            return False
        targets = candidate.aliases.get((AliasKind.ADDRESS, address), [])
        catch_all = (AliasKind.CATCH_ALL, f"{CATCH_ALL_PREFIX}{_domain_of(address)}")
        return targets == [address] and catch_all in candidate.aliases

    def _check_domains(self, inventory: MailObjectInventory, candidate: _Candidate) -> list[Issue]:
        issues = []
        existing = _managed_domains(inventory.mailboxes, inventory.aliases)
        for address in sorted(candidate.created_mailboxes):
            issues += self._new_object_domain(
                existing, candidate, _domain_of(address), logical_key(KEY_MAILBOX_EXISTS, address)
            )
        for kind, source in sorted(candidate.created_aliases, key=lambda entry: entry[1]):
            if kind is AliasKind.REGEX:
                continue
            issues += self._new_object_domain(
                existing, candidate, _alias_domain(kind, source), logical_key(KEY_ALIAS_TARGETS, source)
            )
        for domain, wanted in sorted(candidate.domains_requested.items()):
            key = logical_key(KEY_DOMAIN_EXISTS, domain)
            if not wanted:
                issues += self._domain_removal(candidate, domain, key)
        return issues

    def _new_object_domain(self, existing: set[str], candidate: _Candidate, domain: str, key: str) -> list[Issue]:
        if domain in existing:
            return []
        if self._lifecycle.first_object_in_change_set:
            return []
        if candidate.domains_requested.get(domain):
            return []
        message = f"domain {domain} is not managed in the candidate state"
        return [Issue(IssueCode.DOMAIN_NOT_MANAGED, message, (key,), {"domain": domain})]

    @staticmethod
    def _domain_removal(candidate: _Candidate, domain: str, key: str) -> list[Issue]:
        mailboxes = sum(1 for address in candidate.mailboxes if _domain_of(address) == domain)
        aliases = sum(
            1
            for (kind, source) in candidate.aliases
            if kind is not AliasKind.REGEX and _alias_domain(kind, source) == domain
        )
        if not mailboxes and not aliases:
            return []
        message = f"domain {domain} still contains {mailboxes} mailboxes and {aliases} aliases"
        return [Issue(IssueCode.DOMAIN_HAS_DEPENDENTS, message, (key,), {"mailboxes": mailboxes, "aliases": aliases})]

    def _check_loops(self, candidate: _Candidate) -> list[Issue]:
        issues = []
        reported: set[frozenset[str]] = set()
        for start in sorted(candidate.touched | _sources(candidate)):
            cycle = self._find_cycle(candidate, start)
            if cycle is None or not set(cycle) & candidate.touched:
                continue
            members = frozenset(cycle)
            if members in reported:
                continue
            reported.add(members)
            path = " → ".join([*cycle, cycle[0]])
            keys = tuple(
                [
                    logical_key(KEY_ALIAS_TARGETS, node)
                    for node in cycle
                    if (alias_kind_of(node), node) in candidate.aliases
                ]
                + [logical_key(KEY_MAILBOX_EXISTS, node) for node in cycle if node in candidate.touched]
            )
            issues.append(Issue(IssueCode.ALIAS_LOOP, f"forwarding loop: {path}", keys, {"loop": cycle}))
        return issues

    def _successors(self, candidate: _Candidate, node: str) -> list[str]:
        if node.startswith(CATCH_ALL_PREFIX):
            return list(candidate.aliases.get((AliasKind.CATCH_ALL, node), []))
        explicit = candidate.aliases.get((AliasKind.ADDRESS, node))
        if explicit is not None:
            if self._is_self_entry(candidate, node):
                return []
            return list(explicit)
        if node in candidate.mailboxes:
            return []
        catch_all = f"{CATCH_ALL_PREFIX}{_domain_of(node)}"
        return [catch_all] if (AliasKind.CATCH_ALL, catch_all) in candidate.aliases else []

    def _find_cycle(self, candidate: _Candidate, start: str) -> list[str] | None:
        path: list[str] = []
        on_path: set[str] = set()
        finished: set[str] = set()
        stack: list[tuple[str, int]] = [(start, 0)]
        while stack:
            node, position = stack.pop()
            if position == 0:
                if node in finished:
                    continue
                path.append(node)
                on_path.add(node)
            successors = self._successors(candidate, node)
            if position < len(successors):
                stack.append((node, position + 1))
                following = successors[position]
                if following in on_path:
                    return path[path.index(following) :]
                if following not in finished:
                    stack.append((following, 0))
            else:
                finished.add(node)
                on_path.discard(node)
                path.pop()
        return None


def _managed_domains(mailboxes: Any, aliases: Mapping[tuple[AliasKind, str], Any]) -> set[str]:
    domains = {_domain_of(address) for address in mailboxes}
    domains |= {_alias_domain(kind, source) for kind, source in aliases if kind is not AliasKind.REGEX}
    return domains


def _sources(candidate: _Candidate) -> set[str]:
    return {source for (kind, source) in candidate.aliases if kind is not AliasKind.REGEX}
