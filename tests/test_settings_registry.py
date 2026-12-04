#!/usr/bin/env python3
#
# tests/test_settings_registry.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Settings_Registry: managed keys, typed validation, dependencies and export."""

from __future__ import annotations

import pytest

from app.settings.registry import (
    ApplyClass,
    SettingDefinition,
    SettingsRegistry,
    SettingType,
    SettingValueError,
    UnknownSettingError,
    default_registry,
)

REGISTRY = default_registry()


def test_unmanaged_key_is_rejected() -> None:
    with pytest.raises(UnknownSettingError):
        REGISTRY.validate("spam.unknown.enabled", True)
    with pytest.raises(UnknownSettingError):
        REGISTRY.lookup("mailbox.not-an-address.quota")


def test_automatic_learning_is_off_initially_and_greylisting_is_managed() -> None:
    learning, _ = REGISTRY.lookup("spam.learning.auto.enabled")
    assert learning.default is False
    greylisting, _ = REGISTRY.lookup("spam.greylisting.enabled")
    assert greylisting.apply_class is ApplyClass.MAIL_SERVER_RECREATE


def test_service_profile_keys_exist_for_every_managed_service() -> None:
    keys = {d.key for d in REGISTRY.definitions}
    assert {"services.rspamd.enabled", "services.opendkim.enabled", "services.imap.enabled"} <= keys


def test_templates_resolve_placeholders() -> None:
    _, params = REGISTRY.lookup("mailbox.anna.b@example.org.quota")
    assert params == {"address": "anna.b@example.org"}
    _, params = REGISTRY.lookup("alias.@example.org.targets")
    assert params == {"alias": "@example.org"}


def test_values_are_typed() -> None:
    assert REGISTRY.validate("spam.greylisting.enabled", False) is False
    with pytest.raises(SettingValueError, match="boolean"):
        REGISTRY.validate("spam.greylisting.enabled", "yes")
    with pytest.raises(SettingValueError, match="integer"):
        REGISTRY.validate("mailbox.a@example.org.quota", True)
    with pytest.raises(SettingValueError, match="at least"):
        REGISTRY.validate("mailbox.a@example.org.quota", -1)
    with pytest.raises(SettingValueError, match="one of"):
        REGISTRY.validate("dkim.signing.engine", "other")
    with pytest.raises(SettingValueError, match="non-empty"):
        REGISTRY.validate("alias.a@example.org.targets", [""])


@pytest.mark.parametrize("key", ["alias.a@example.org.targets", "regex-alias.^a$.targets"])
@pytest.mark.parametrize(
    "target",
    ["not-an-address", "a@example.org\n", "a@example.org\nb@example.org", "A@example.org", "x" * 300 + "@example.org"],
)
def test_alias_targets_must_be_addresses(key: str, target: str) -> None:
    with pytest.raises(SettingValueError, match="address"):
        REGISTRY.validate(key, [target])


def test_a_plain_alias_target_needs_a_complete_domain() -> None:
    with pytest.raises(SettingValueError, match="address"):
        REGISTRY.validate("alias.a@example.org.targets", ["a@b"])


def test_valid_alias_targets_are_accepted() -> None:
    assert REGISTRY.validate("alias.a@example.org.targets", ["x@example.org", "y.z+t@mail.example.org"]) == [
        "x@example.org",
        "y.z+t@mail.example.org",
    ]
    assert REGISTRY.validate("alias.a@example.org.targets", []) == []


def test_regex_alias_targets_may_use_back_references_but_plain_aliases_may_not() -> None:
    assert REGISTRY.validate("regex-alias.^a$.targets", ["$1@example.org", "${2}@example.org"])
    with pytest.raises(SettingValueError, match="address"):
        REGISTRY.validate("alias.a@example.org.targets", ["$1@example.org"])


def test_dependency_violation_names_the_dependency() -> None:
    violations = REGISTRY.check_dependencies({"spam.greylisting.enabled": True, "services.rspamd.enabled": False})
    assert [(v.key, v.requires_key) for v in violations] == [("spam.greylisting.enabled", "services.rspamd.enabled")]
    opendkim = REGISTRY.check_dependencies({"dkim.signing.engine": "opendkim", "services.opendkim.enabled": False})
    assert [v.requires_key for v in opendkim] == ["services.opendkim.enabled"]
    assert REGISTRY.check_dependencies({"spam.greylisting.enabled": True, "services.rspamd.enabled": True}) == []


def test_invalid_definitions_are_rejected() -> None:
    with pytest.raises(ValueError, match="allowed_values"):
        SettingDefinition(
            key="a.b",
            type=SettingType.ENUM,
            description="x",
            apply_class=ApplyClass.RUNTIME_CHANGE,
            readable_actual=True,
        )
    definition = REGISTRY.definitions[0]
    with pytest.raises(ValueError, match="duplicate"):
        SettingsRegistry((definition, definition))


def test_export_lists_every_definition_with_all_attributes() -> None:
    exported = REGISTRY.export_schema()["settings"]
    assert len(exported) == len(REGISTRY.definitions)
    required = {
        "key",
        "type",
        "description",
        "required_permission",
        "sensitive",
        "capabilities",
        "apply_class",
        "readable_actual",
    }
    assert all(required <= entry.keys() for entry in exported)
