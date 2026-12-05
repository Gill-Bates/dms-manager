#!/usr/bin/env python3
#
# tests/services/test_mail_objects.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mail-object validation: Property 9 (invalid staged structures are rejected) and the rules around it."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from app.adapters.base import Availability
from app.adapters.simulated import SimulatedDmsAdapter, SimulationOptions
from app.schemas.capabilities import Capability
from app.schemas.domain import AliasKind, alias_kind_of
from app.services.mail_objects import (
    DomainLifecycle,
    IssueCode,
    MailObjectInventory,
    MailObjectValidator,
    PasswordPolicy,
    StagedChange,
    address_collisions,
    check_postfix_regex,
)
from app.services.staging import StagingError, StagingOptions
from app.settings.registry import default_registry
from tests.services.doubles import ADMIN, build_staging, fresh_database, seed_alias, seed_mailboxes
from tests.strategies import local_parts, patterns

EXAMPLES = settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
DOMAIN = "example.org"
INVALID_REGEX_POSITION = 2
ANCHOR, ELSEWHERE = "anchor-box", "elsewhere-zzz"
# DMS 17.0.0 resolves addresses by substring, so generated and fixed addresses must not form such pairs.
LOCALS = st.lists(local_parts, min_size=2, max_size=6, unique=True).filter(
    lambda names: not address_collisions(f"{name}@example.org" for name in [*names, ANCHOR, ELSEWHERE])
)
REGISTRY = default_registry()


def at(local: str) -> str:
    return f"{local}@{DOMAIN}"


def staged_service(mailboxes: list[str], aliases: dict[str, list[str]] | None = None, **options: object):
    adapter = SimulatedDmsAdapter()
    seed_mailboxes(adapter, mailboxes)
    for source, targets in (aliases or {}).items():
        seed_alias(adapter, source, targets, alias_kind_of(source))
    service = build_staging(fresh_database(), adapter, options=StagingOptions(**options) if options else None)
    return service, adapter, service.create_change_set(ADMIN)


def reject(service, change_set, key: str, value: object) -> StagingError:
    with pytest.raises(StagingError) as caught:
        service.stage_change(ADMIN, change_set.id, key, value)
    return caught.value


# Property 9: invalid staged structures are rejected


@EXAMPLES
@given(locals_=LOCALS, data=st.data())
def test_property_9_a_new_mailbox_with_a_colliding_address_is_rejected_without_a_dms_change(
    locals_: list[str], data: st.DataObject
) -> None:
    mailboxes = [at(name) for name in locals_[: len(locals_) // 2 + 1]]
    alias_sources = [at(name) for name in locals_[len(locals_) // 2 + 1 :]]
    service, adapter, change_set = staged_service(mailboxes, {source: [mailboxes[0]] for source in alias_sources})
    before = adapter.state.snapshot()
    address = data.draw(st.sampled_from([*mailboxes, *alias_sources]))
    error = reject(service, change_set, f"mailbox.{address}.exists", True)
    assert error.code == IssueCode.DUPLICATE_ADDRESS
    assert address in error.message
    assert service.get_change_set(ADMIN, change_set.id).items == []
    assert adapter.state.snapshot() == before


@EXAMPLES
@given(locals_=LOCALS, data=st.data())
def test_property_9_a_new_alias_on_an_existing_mailbox_address_is_rejected(
    locals_: list[str], data: st.DataObject
) -> None:
    mailboxes = [at(name) for name in locals_]
    service, adapter, change_set = staged_service(mailboxes)
    before = adapter.state.snapshot()
    source = data.draw(st.sampled_from(mailboxes))
    target = data.draw(st.sampled_from(mailboxes))
    error = reject(service, change_set, f"alias.{source}.targets", [target])
    assert error.code == IssueCode.DUPLICATE_ADDRESS
    assert adapter.state.snapshot() == before


@EXAMPLES
@given(locals_=LOCALS)
def test_property_9_an_alias_that_closes_a_forwarding_loop_is_rejected_naming_the_loop(locals_: list[str]) -> None:
    chain = [at(name) for name in locals_]
    aliases = {chain[index]: [chain[index + 1]] for index in range(len(chain) - 1)}
    service, adapter, change_set = staged_service([at(ANCHOR)], aliases)
    before = adapter.state.snapshot()
    error = reject(service, change_set, f"alias.{chain[-1]}.targets", [chain[0]])
    assert error.code == IssueCode.ALIAS_LOOP
    assert all(address in error.message for address in chain)
    assert service.get_change_set(ADMIN, change_set.id).items == []
    assert adapter.state.snapshot() == before


@EXAMPLES
@given(locals_=LOCALS)
def test_property_9_changing_an_existing_alias_into_a_loop_is_rejected_too(locals_: list[str]) -> None:
    chain = [at(name) for name in locals_]
    aliases = {chain[index]: [chain[index + 1]] for index in range(len(chain) - 1)}
    aliases[chain[-1]] = [at(ELSEWHERE)]
    service, _adapter, change_set = staged_service([at(ANCHOR)], aliases)
    error = reject(service, change_set, f"alias.{chain[-1]}.targets", [chain[0]])
    assert error.code == IssueCode.ALIAS_LOOP


@EXAMPLES
@given(locals_=LOCALS, data=st.data())
def test_property_9_the_identity_of_an_existing_object_is_no_duplicate_on_change_or_removal(
    locals_: list[str], data: st.DataObject
) -> None:
    mailboxes = [at(name) for name in locals_[:-1]]
    alias_source = at(locals_[-1])
    service, _adapter, change_set = staged_service(mailboxes, {alias_source: [mailboxes[0]]})
    mailbox = data.draw(st.sampled_from(mailboxes))
    service.stage_change(ADMIN, change_set.id, f"mailbox.{mailbox}.quota", data.draw(st.integers(0, 2**40)))
    service.stage_change(ADMIN, change_set.id, f"alias.{alias_source}.targets", [mailbox])
    removable = [m for m in mailboxes if m != mailbox]
    if removable:
        service.stage_change(ADMIN, change_set.id, f"mailbox.{removable[0]}.exists", False)
    assert service.get_change_set(ADMIN, change_set.id).validation_status == "valid"


@EXAMPLES
@given(locals_=LOCALS)
def test_property_9_non_colliding_acyclic_structures_are_accepted(locals_: list[str]) -> None:
    mailboxes = [at(name) for name in locals_[:-2]] or [at(ANCHOR)]
    fresh_mailbox, fresh_alias = at(locals_[-2]), at(locals_[-1])
    assume(fresh_mailbox not in mailboxes and fresh_alias not in mailboxes)
    assume(not address_collisions([*mailboxes, fresh_mailbox, fresh_alias]))
    service, _adapter, change_set = staged_service(mailboxes)
    service.stage_change(ADMIN, change_set.id, f"mailbox.{fresh_mailbox}.exists", True)
    service.stage_change(ADMIN, change_set.id, f"alias.{fresh_alias}.targets", [fresh_mailbox])
    assert len(service.get_change_set(ADMIN, change_set.id).items) == STAGED_PAIR


SUBSTRING_PAIRS = [("a", "ba"), ("ba", "a")]
STAGED_PAIR = 2


@pytest.mark.parametrize(("existing", "candidate"), SUBSTRING_PAIRS)
def test_an_address_that_contains_or_is_contained_in_another_is_rejected(existing: str, candidate: str) -> None:
    service, adapter, change_set = staged_service([at(existing)], {at("fwd"): [at(existing)]})
    before = adapter.state.snapshot()
    assert reject(service, change_set, f"mailbox.{at(candidate)}.exists", True).code == IssueCode.DUPLICATE_ADDRESS
    assert reject(service, change_set, f"alias.{at(candidate)}.targets", [at(existing)]).code == (
        IssueCode.DUPLICATE_ADDRESS
    )
    assert service.get_change_set(ADMIN, change_set.id).items == []
    assert adapter.state.snapshot() == before


def test_unrelated_addresses_are_still_accepted() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    service.stage_change(ADMIN, change_set.id, f"mailbox.{at('bert')}.exists", True)
    service.stage_change(ADMIN, change_set.id, f"alias.{at('carl')}.targets", [at("anna")])
    assert len(service.get_change_set(ADMIN, change_set.id).items) == STAGED_PAIR


def test_an_inventory_that_already_collides_blocks_further_writes_until_cleaned() -> None:
    service, _adapter, change_set = staged_service([at("a"), at("ba")])
    assert reject(service, change_set, f"mailbox.{at('bert')}.exists", True).code == IssueCode.DUPLICATE_ADDRESS


@pytest.mark.parametrize(("existing", "candidate"), SUBSTRING_PAIRS)
def test_a_quota_is_never_matched_to_a_mailbox_by_substring(existing: str, candidate: str) -> None:
    service, adapter, change_set = staged_service([at(existing)])
    before = adapter.state.snapshot()
    assert reject(service, change_set, f"mailbox.{at(candidate)}.quota", 5).code == IssueCode.MAILBOX_NOT_FOUND
    assert service.get_change_set(ADMIN, change_set.id).items == []
    assert adapter.state.snapshot() == before


# Addresses, domains, quotas


def test_an_address_without_valid_syntax_is_rejected() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    assert reject(service, change_set, "mailbox.new@localhost.exists", True).code == IssueCode.INVALID_ADDRESS
    # The registry refuses a malformed alias target before the mail-object checks run.
    assert reject(service, change_set, "alias.x@example.org.targets", ["nope"]).code == "invalid_value"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("domain...exists", True),
        ("domain.-example.org.exists", True),
        ("domain.example-.org.exists", True),
        ("domain.a..b.org.exists", True),
        ("mailbox.a@-example.org.exists", True),
        ("alias.x@-example.org.targets", ["anna@example.org"]),
        ("alias.@-example.org.targets", ["anna@example.org"]),
        ("alias.@...targets", ["anna@example.org"]),
    ],
)
def test_an_invalid_domain_in_a_dynamic_key_is_rejected_at_staging(key: str, value: object) -> None:
    service, adapter, change_set = staged_service([at("anna")])
    before = adapter.state.snapshot()
    assert reject(service, change_set, key, value).code == IssueCode.INVALID_ADDRESS
    assert service.get_change_set(ADMIN, change_set.id).items == []
    assert adapter.state.snapshot() == before


def test_a_mailbox_in_an_unmanaged_domain_needs_the_proven_domain_lifecycle() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    error = reject(service, change_set, "mailbox.carl@new-domain.net.exists", True)
    assert error.code == IssueCode.DOMAIN_NOT_MANAGED
    proven = DomainLifecycle(first_object_in_change_set=True)
    service, _adapter, change_set = staged_service([at("anna")], lifecycle=proven)
    staged = service.stage_change(ADMIN, change_set.id, "mailbox.carl@new-domain.net.exists", True)
    assert staged.logical_key == "mailbox.carl@new-domain.net.exists"


def test_a_standalone_empty_domain_is_accepted_as_a_manager_entity() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    service.stage_change(ADMIN, change_set.id, "domain.empty-domain.net.exists", True)
    staged = service.stage_change(ADMIN, change_set.id, "mailbox.carl@empty-domain.net.exists", True)
    assert staged.logical_key == "mailbox.carl@empty-domain.net.exists"


@pytest.mark.parametrize("first_object", [True, False])
def test_discarding_a_domain_creation_also_discards_its_staged_postmaster(first_object: bool) -> None:
    lifecycle = DomainLifecycle(first_object_in_change_set=first_object)
    service, _adapter, change_set = staged_service([at("anna")], lifecycle=lifecycle)
    domain = service.stage_change(ADMIN, change_set.id, "domain.fresh.example.org.exists", True)
    service.stage_change(ADMIN, change_set.id, "mailbox.postmaster@fresh.example.org.exists", True)
    service.stage_change(ADMIN, change_set.id, "mailbox.postmaster@fresh.example.org.quota", 5)
    service.stage_change(ADMIN, change_set.id, f"mailbox.{at('carl')}.exists", True)
    service.discard_change(ADMIN, change_set.id, domain.id)
    remaining = [item.logical_key for item in service.get_change_set(ADMIN, change_set.id).items]
    assert remaining == [f"mailbox.{at('carl')}.exists"]


def test_removing_a_domain_with_dependents_is_rejected_with_their_number() -> None:
    service, _adapter, change_set = staged_service(
        [at("anna"), at("bob")], {at("info"): [at("anna")], f"@{DOMAIN}": [at("anna")]}
    )
    error = reject(service, change_set, f"domain.{DOMAIN}.exists", False)
    assert error.code == IssueCode.DOMAIN_HAS_DEPENDENTS
    assert (error.detail["mailboxes"], error.detail["aliases"]) == (2, 2)


def test_a_domain_can_be_removed_once_the_same_change_set_removes_its_objects() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    reject(service, change_set, f"domain.{DOMAIN}.exists", False)
    service.stage_change(ADMIN, change_set.id, f"mailbox.{at('anna')}.exists", False)
    removal = service.stage_change(ADMIN, change_set.id, f"domain.{DOMAIN}.exists", False)
    assert removal.logical_key == f"domain.{DOMAIN}.exists"


def test_a_quota_needs_an_existing_or_staged_mailbox() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    assert reject(service, change_set, f"mailbox.{at('ghost')}.quota", 5).code == IssueCode.MAILBOX_NOT_FOUND
    service.stage_change(ADMIN, change_set.id, f"mailbox.{at('carl')}.exists", True)
    service.stage_change(ADMIN, change_set.id, f"mailbox.{at('carl')}.quota", 5)


@pytest.mark.parametrize("attribute_first", [True, False])
def test_the_order_of_a_quota_and_the_mailbox_creation_does_not_change_the_verdict(attribute_first: bool) -> None:
    inventory = MailObjectInventory(mailboxes=frozenset({at("anna")}), aliases={})
    create = StagedChange(f"mailbox.{at('carl')}.exists", True)
    quota = StagedChange(f"mailbox.{at('carl')}.quota", 5)
    changes = [quota, create] if attribute_first else [create, quota]
    assert MailObjectValidator(REGISTRY).validate(inventory, changes) == []


def test_removing_what_does_not_exist_is_rejected() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    assert reject(service, change_set, f"mailbox.{at('ghost')}.exists", False).code == IssueCode.MAILBOX_NOT_FOUND
    assert reject(service, change_set, f"alias.{at('ghost')}.targets", []).code == IssueCode.ALIAS_NOT_FOUND


def test_a_catch_all_alias_needs_a_managed_domain() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    service.stage_change(ADMIN, change_set.id, f"alias.@{DOMAIN}.targets", [at("anna")])
    assert reject(service, change_set, "alias.@other-domain.net.targets", [at("anna")]).code == (
        IssueCode.DOMAIN_NOT_MANAGED
    )


# Regex aliases, self entries, loops through a catch-all


def test_an_invalid_regex_alias_is_rejected_naming_the_position() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    error = reject(service, change_set, "regex-alias.^a(.targets", [at("anna")])
    assert error.code == IssueCode.REGEX_INVALID
    assert error.detail["position"] == INVALID_REGEX_POSITION
    assert "position 3" in error.message
    service.stage_change(ADMIN, change_set.id, r"regex-alias.^sales-.*@example\.org$.targets", [at("anna")])


@pytest.mark.parametrize(
    ("pattern", "position"),
    [
        ("a(", 1),
        ("a)", 1),
        ("*a", 0),
        ("[abc", 0),
        ("a{2,1}", 1),
        ("a{2", 1),
        ("a\\", 1),
        ("(?:a)", 0),
        ("^+", 1),
        ("a**", 2),
        ("a?+", 2),
        ("a{2}*", 4),
        ("a+{2}", 2),
    ],
)
def test_regex_problems_carry_the_position(pattern: str, position: int) -> None:
    problem = check_postfix_regex(pattern)
    assert problem is not None
    assert problem.position == position


def test_regex_problem_reasons_are_english() -> None:
    trailing_escape = check_postfix_regex("a\\")
    leading_quantifier = check_postfix_regex("*a")
    assert trailing_escape is not None
    assert trailing_escape.reason == "Backslash at the end of the expression"
    assert leading_quantifier is not None
    assert leading_quantifier.reason == "'*' without a preceding element"


@pytest.mark.parametrize(
    "pattern", ["", "^a.*@x\\.org$", "(a|b)+@x", "[[:alpha:]]+", "a{2,}", "a?b*c+", "[]a]", "[^]a]x"]
)
def test_valid_posix_patterns_are_accepted(pattern: str) -> None:
    assert check_postfix_regex(pattern) is None


@EXAMPLES
@given(text=st.text(max_size=60))
def test_the_regex_check_never_fails_and_positions_stay_inside_the_pattern(text: str) -> None:
    problem = check_postfix_regex(text)
    assert problem is None or 0 <= problem.position <= len(text)


@EXAMPLES
@given(pattern=patterns)
def test_generated_valid_patterns_pass_the_check(pattern: str) -> None:
    assert check_postfix_regex(pattern) is None


def test_a_self_entry_is_a_loop_unless_the_adapter_confirmed_it() -> None:
    anna = at("anna")
    aliases = {f"@{DOMAIN}": [at("ops")]}
    service, _adapter, change_set = staged_service([anna, at("ops")], aliases)
    assert reject(service, change_set, f"alias.{anna}.targets", [anna]).code in {
        IssueCode.DUPLICATE_ADDRESS,
        IssueCode.ALIAS_LOOP,
    }
    service, _adapter, change_set = staged_service([anna, at("ops")], aliases, confirmed_catch_all_self_entries=True)
    service.stage_change(ADMIN, change_set.id, f"alias.{anna}.targets", [anna])
    assert service.get_change_set(ADMIN, change_set.id).validation_status == "valid"


def test_a_self_entry_without_a_catch_all_stays_forbidden_even_when_confirmed() -> None:
    anna = at("anna")
    service, _adapter, change_set = staged_service([anna], confirmed_catch_all_self_entries=True)
    assert reject(service, change_set, f"alias.{anna}.targets", [anna]).code in {
        IssueCode.DUPLICATE_ADDRESS,
        IssueCode.ALIAS_LOOP,
    }


def test_a_catch_all_that_forwards_to_an_address_that_falls_back_to_it_is_a_loop() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    error = reject(service, change_set, f"alias.@{DOMAIN}.targets", [at("ghost")])
    assert error.code == IssueCode.ALIAS_LOOP
    assert f"@{DOMAIN}" in error.message


def test_a_catch_all_forwarding_to_an_existing_mailbox_is_no_loop() -> None:
    service, _adapter, change_set = staged_service([at("anna")])
    staged = service.stage_change(ADMIN, change_set.id, f"alias.@{DOMAIN}.targets", [at("anna")])
    assert staged.logical_key == f"alias.@{DOMAIN}.targets"


# Validator on its own, password policy, unavailable inventory


def test_the_validator_reports_every_issue_of_a_candidate_state() -> None:
    validator = MailObjectValidator(REGISTRY)
    inventory = MailObjectInventory(frozenset({at("anna")}), {})
    issues = validator.validate(
        inventory,
        [
            StagedChange(f"mailbox.{at('anna')}.exists", True),
            StagedChange(f"mailbox.{at('ghost')}.quota", 5),
            StagedChange("spam.greylisting.enabled", True),
        ],
    )
    assert sorted(issue.code for issue in issues) == [IssueCode.DUPLICATE_ADDRESS, IssueCode.MAILBOX_NOT_FOUND]


def test_settings_that_are_no_mail_objects_are_not_validated_here() -> None:
    validator = MailObjectValidator(REGISTRY)
    assert (
        validator.validate(MailObjectInventory(frozenset(), {}), [StagedChange("spam.greylisting.enabled", False)])
        == []
    )


def test_without_an_actual_state_the_mail_object_is_not_staged() -> None:
    adapter = SimulatedDmsAdapter(
        options=SimulationOptions(capabilities={Capability.MAILBOX_MANAGEMENT: Availability.UNAVAILABLE})
    )
    service = build_staging(fresh_database(), adapter)
    change_set = service.create_change_set(ADMIN)
    assert reject(service, change_set, f"mailbox.{at('new')}.exists", True).code == "inventory_unavailable"
    service.stage_change(ADMIN, change_set.id, "spam.greylisting.enabled", False)


@pytest.mark.parametrize(
    ("password", "fragment"),
    [
        ("short", "at least"),
        ("x" * 300, "at most"),
        ("with\x00control-chars", "control characters"),
        ("anna", "address"),
        ("Password123", "too common"),
        ("only lowercase letters", "3 of 4"),
    ],
)
def test_the_password_policy_names_each_violation(password: str, fragment: str) -> None:
    problems = PasswordPolicy().problems(at("anna"), password)
    assert any(fragment in problem for problem in problems)
    assert PasswordPolicy().problems(at("anna"), "A long enough passphrase 1") == []


def test_alias_kinds_follow_the_source_notation_and_staging_them_leaves_the_dms_untouched() -> None:
    assert alias_kind_of(f"@{DOMAIN}") is AliasKind.CATCH_ALL
    assert alias_kind_of(at("info")) is AliasKind.ADDRESS
    service, adapter, change_set = staged_service([at("anna")])
    service.stage_change(ADMIN, change_set.id, f"alias.@{DOMAIN}.targets", [at("anna")])
    service.stage_change(ADMIN, change_set.id, f"alias.{at('info')}.targets", [at("anna")])
    assert adapter.state.aliases == {}


def _pairwise_collisions(addresses: list[str]) -> set[tuple[str, str]]:
    distinct = set(addresses)
    return {(a, b) for a in distinct for b in distinct if a != b and a in b}


COLLISION_ADDRESSES = [
    "a@example.org",
    "ba@example.org",
    "a@example.org",
    "A@example.org",
    "anna@example.org",
    "anna+tag@example.org",
    "anna@sub.example.org",
    "@example.org",
    "x@example.org.evil",
    "other@example.net",
    "ample.org",
]


def test_address_collisions_matches_the_pairwise_definition() -> None:
    assert address_collisions(COLLISION_ADDRESSES) == _pairwise_collisions(COLLISION_ADDRESSES)
    assert ("A@example.org", "a@example.org") not in address_collisions(COLLISION_ADDRESSES)
    assert address_collisions([]) == set()


class _FullRecompute(MailObjectValidator):
    """Reference: every address of the candidate counts as changed."""

    def _inventory_collisions(self, inventory):
        _base, before = super()._inventory_collisions(inventory)
        return set(), before


SCENARIOS = [
    ([at("anna"), at("bert")], [], [f"mailbox.{at('carl')}.exists"]),
    ([at("anna"), at("bert")], [], [f"mailbox.{at('nna')}.exists"]),
    ([at("a"), at("ba")], [], [f"mailbox.{at('carl')}.exists"]),
    ([at("a"), at("ba")], [], [f"mailbox.{at('a')}.exists"]),
    ([at("anna")], ["inventory-alias"], [f"alias.{at('xanna')}.targets"]),
    ([at("anna"), at("annab")], [], [f"alias.{at('zed')}.targets", f"mailbox.{at('zed')}.exists"]),
    ([at("anna")], [], [f"mailbox.{at('anna+tag')}.exists", f"mailbox.{at('Anna')}.exists"]),
]


@pytest.mark.parametrize(("mailboxes", "alias_keys", "change_keys"), SCENARIOS)
def test_incremental_substring_check_equals_the_full_recomputation(
    mailboxes: list[str], alias_keys: list[str], change_keys: list[str]
) -> None:
    aliases = {(AliasKind.ADDRESS, at("fwd")): (at("anna"),)} if alias_keys else {}
    inventory = MailObjectInventory(mailboxes=frozenset(mailboxes), aliases=aliases)
    changes = [StagedChange(key, [at("anna")] if key.endswith(".targets") else True) for key in change_keys]
    for subset in (changes, changes[:1]):
        expected = _FullRecompute(REGISTRY).validate(inventory, subset)
        assert MailObjectValidator(REGISTRY).validate(inventory, subset) == expected
