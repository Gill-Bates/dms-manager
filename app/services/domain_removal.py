#!/usr/bin/env python3
#
# app/services/domain_removal.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""What a domain removal takes with it: the domain's mailboxes and address or catch-all aliases."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.schemas.domain import CATCH_ALL_PREFIX, AliasKind, alias_kind_of
from app.services.mail_objects import MailObjectInventory, StagedChange
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_MAILBOX_EXISTS,
    KEY_REGEX_ALIAS_TARGETS,
    SettingsRegistry,
)


@dataclass(frozen=True)
class DomainRemovalPlan:
    """The objects of one domain in the candidate state (Actual_State plus staged changes)."""

    domain: str
    mailboxes: tuple[str, ...]
    aliases: tuple[str, ...]
    # Regex aliases never cascade: their scope cannot be derived safely, so they are only named.
    regex_aliases: tuple[str, ...]
    # Address and catch-all aliases of other domains that forward to an address of this domain.
    forwarders: tuple[str, ...]


def _domain_of(address: str) -> str:
    return address.rpartition("@")[2]


def _alias_domain(source: str) -> str:
    return source.removeprefix(CATCH_ALL_PREFIX) if alias_kind_of(source) is AliasKind.CATCH_ALL else _domain_of(source)


def _candidate(
    inventory: MailObjectInventory, staged: Sequence[StagedChange], registry: SettingsRegistry
) -> tuple[set[str], dict[tuple[AliasKind, str], tuple[str, ...]]]:
    mailboxes = set(inventory.mailboxes)
    aliases = dict(inventory.aliases)
    for change in staged:
        definition, placeholders = registry.lookup(change.key)
        if definition.key == KEY_MAILBOX_EXISTS:
            (mailboxes.add if change.value else mailboxes.discard)(placeholders["address"])
        elif definition.key in {KEY_ALIAS_TARGETS, KEY_REGEX_ALIAS_TARGETS}:
            regex = definition.key == KEY_REGEX_ALIAS_TARGETS
            source = placeholders["pattern" if regex else "alias"]
            identity = (AliasKind.REGEX if regex else alias_kind_of(source), source)
            targets = tuple(change.value) if isinstance(change.value, list) else ()
            if targets:
                aliases[identity] = targets
            else:
                aliases.pop(identity, None)
    return mailboxes, aliases


def _mentions(pattern: str, domain: str) -> bool:
    text = pattern.lower()
    return domain in text or domain.replace(".", r"\.") in text


def plan_domain_removals(
    domains: Iterable[str],
    inventory: MailObjectInventory,
    staged: Sequence[StagedChange],
    registry: SettingsRegistry,
) -> dict[str, DomainRemovalPlan]:
    """One plan per domain, derived from the server-side state only."""
    mailboxes, aliases = _candidate(inventory, staged, registry)
    plans = {}
    for domain in domains:
        own_mailboxes = tuple(sorted(a for a in mailboxes if _domain_of(a) == domain))
        own = {
            (kind, source): targets
            for (kind, source), targets in aliases.items()
            if kind is not AliasKind.REGEX and _alias_domain(source) == domain
        }
        regex = tuple(
            sorted(
                source
                for (kind, source), targets in aliases.items()
                if kind is AliasKind.REGEX
                and (_mentions(source, domain) or any(_domain_of(target) == domain for target in targets))
            )
        )
        forwarders = tuple(
            sorted(
                source
                for (kind, source), targets in aliases.items()
                if kind is not AliasKind.REGEX
                and _alias_domain(source) != domain
                and any(_domain_of(target) == domain for target in targets)
            )
        )
        plans[domain] = DomainRemovalPlan(
            domain, own_mailboxes, tuple(sorted(source for _, source in own)), regex, forwarders
        )
    return plans
