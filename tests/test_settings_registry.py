#!/usr/bin/env python3
#
# tests/test_settings_registry.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Settings_Registry: managed keys, typed validation, dependencies and export."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.adapters.v17.executor_start import DOVECOT_FIELDS, KEY_SRS_ENABLED, SWITCH_KEYS
from app.metrics.tsdb import MetricStore
from app.settings.registry import (
    KEY_MAILBOX_SIZE_LIMIT,
    KEY_MESSAGE_SIZE_LIMIT,
    KEY_METRICS_AGGREGATE_DAYS,
    KEY_METRICS_RAW_DAYS,
    KEY_RELAY_DEFAULT_HOST,
    ApplyClass,
    Restriction,
    SettingDefinition,
    SettingsRegistry,
    SettingType,
    SettingValueError,
    UnknownSettingError,
    default_registry,
)

REGISTRY = default_registry()
STORED_SCHEMA = Path(__file__).resolve().parents[1] / ".agents" / "contracts" / "settings" / "settings-schema.json"
LONG_MAX = 9223372036854775807
SIZE_VALUES = st.one_of(
    st.integers(min_value=0, max_value=LONG_MAX),
    st.integers(min_value=0, max_value=3),
    st.integers(min_value=LONG_MAX - 3, max_value=LONG_MAX),
)
# Requirement 13.1 and 13.2: single tokens and compound names of keys that must never be managed.
EXCLUDED_TOKENS = {"ldap", "saslauthd", "oauth2", "tz", "vmail", "provisioner"}
EXCLUDED_COMPOUNDS = ("pass_scheme", "mailbox_format", "permit_docker", "network_interface", "smtp_only")


def test_unmanaged_key_is_rejected() -> None:
    with pytest.raises(UnknownSettingError):
        REGISTRY.validate("spam.unknown.enabled", True)
    with pytest.raises(UnknownSettingError):
        REGISTRY.lookup("mailbox.not-an-address.quota")


def test_automatic_learning_is_off_initially_and_greylisting_is_managed() -> None:
    learning, _ = REGISTRY.lookup("spam.learning.auto.enabled")
    assert learning.default is False
    greylisting, _ = REGISTRY.lookup("spam.greylisting.enabled")
    assert greylisting.apply_class is ApplyClass.MAIL_SERVER_RESTART


def test_stage_three_settings_are_start_settings_with_the_dms_defaults() -> None:
    expected = {
        "security.sender_spoof_protection.enabled": False,
        "tls.level": "modern",
        "smtp.dnsbl.enabled": False,
        "smtp.postscreen.action": "enforce",
        "smtp.reject_unknown_client_hostname.enabled": False,
        "spam.move_to_junk.enabled": True,
        "spam.check_authenticated.enabled": False,
        "spam.hfilter.enabled": True,
        "spam.hfilter.hostname_unknown_score": 6,
        "spam.mark_as_read.enabled": False,
    }
    for key, default in expected.items():
        definition, _ = REGISTRY.lookup(key)
        assert definition.default == default
        assert definition.apply_class is ApplyClass.MAIL_SERVER_RESTART
        assert definition.restriction is None
    assert REGISTRY.lookup("tls.level")[0].allowed_values == ["modern", "intermediate"]
    assert REGISTRY.lookup("smtp.postscreen.action")[0].allowed_values == ["enforce", "drop", "ignore"]
    with pytest.raises(SettingValueError):
        REGISTRY.validate("tls.level", "old")
    only_rspamd = REGISTRY.check_dependencies(
        {"spam.check_authenticated.enabled": True, "services.rspamd.enabled": False}
    )
    assert [(v.key, v.requires_key) for v in only_rspamd] == [
        ("spam.check_authenticated.enabled", "services.rspamd.enabled")
    ]
    assert REGISTRY.check_dependencies({"smtp.dnsbl.enabled": True, "services.rspamd.enabled": False}) == []
    reject = {"smtp.reject_unknown_client_hostname.enabled": True, "services.rspamd.enabled": False}
    assert REGISTRY.check_dependencies(reject) == []
    assert REGISTRY.lookup("smtp.reject_unknown_client_hostname.enabled")[0].group == "delivery"


def test_relay_default_host_is_an_optional_start_setting_and_credentials_are_no_setting() -> None:
    definition, _ = REGISTRY.lookup(KEY_RELAY_DEFAULT_HOST)
    assert definition.default is None
    assert definition.type is SettingType.STRING
    assert definition.apply_class is ApplyClass.MAIL_SERVER_RESTART
    assert definition.group == "delivery"
    assert not definition.sensitive
    for text in (
        "smtp.example.org",
        "smtp.example.org:587",
        "[smtp.example.org]:587",
        "[192.0.2.1]",
        "[2001:db8::1]:25",
    ):
        assert REGISTRY.validate(KEY_RELAY_DEFAULT_HOST, text) == text
    for text in (
        "",
        "Smtp.example.org",
        "smtp.example.org:70000",
        "[2001:db8::1%eth0]",
        "2001:db8::1",
        "u:p@host",
        "1.2.3",
    ):
        with pytest.raises(SettingValueError):
            REGISTRY.validate(KEY_RELAY_DEFAULT_HOST, text)
    # RELAY_HOST/RELAY_PORT stay unmanaged (Requirement 9.3) and relay credentials are deferred (E2).
    assert sorted(d.key for d in REGISTRY.definitions if d.key.startswith("relay.")) == [KEY_RELAY_DEFAULT_HOST]


def test_report_and_rotation_settings_are_start_settings_with_the_dms_defaults() -> None:
    expected = {
        "reports.pflogsumm.trigger": None,
        "reports.pflogsumm.recipient": [],
        "reports.pflogsumm.sender": None,
        "reports.logwatch.interval": "none",
        "reports.logwatch.recipient": [],
        "reports.logwatch.sender": None,
        "reports.recipient": None,
        "reports.sender": None,
        "logs.rotation.interval": "weekly",
        "logs.rotation.count": 4,
    }
    for key, default in expected.items():
        definition, _ = REGISTRY.lookup(key)
        assert definition.default == default
        assert definition.apply_class is ApplyClass.MAIL_SERVER_RESTART
        assert definition.group == "reports"
        assert not definition.sensitive
    assert REGISTRY.validate("reports.pflogsumm.trigger", "daily_cron") == "daily_cron"
    maximum = REGISTRY.lookup("logs.rotation.count")[0].maximum
    assert maximum is not None
    assert REGISTRY.validate("logs.rotation.count", maximum) == maximum
    for key, value in (
        ("reports.pflogsumm.trigger", "none"),
        ("reports.logwatch.interval", "monthly"),
        ("logs.rotation.interval", "hourly"),
        ("logs.rotation.count", 0),
        ("logs.rotation.count", maximum + 1),
    ):
        with pytest.raises(SettingValueError):
            REGISTRY.validate(key, value)


def test_srs_settings_are_start_settings_and_the_exclusion_list_depends_on_srs() -> None:
    expected = {
        "forwarding.srs.enabled": False,
        "forwarding.srs.exclude_domains": [],
        "forwarding.srs.sender_classes": "envelope_sender",
    }
    for key, default in expected.items():
        definition, _ = REGISTRY.lookup(key)
        assert definition.default == default
        assert definition.apply_class is ApplyClass.MAIL_SERVER_RESTART
        assert definition.group == "forwarding"
    assert REGISTRY.lookup("forwarding.srs.sender_classes")[0].allowed_values == [
        "envelope_sender",
        "header_sender",
        "envelope_sender,header_sender",
    ]
    listed = ["example.org"]
    violated = REGISTRY.check_dependencies({"forwarding.srs.exclude_domains": listed, "forwarding.srs.enabled": False})
    assert [(v.key, v.requires_key) for v in violated] == [("forwarding.srs.exclude_domains", "forwarding.srs.enabled")]
    assert REGISTRY.check_dependencies({"forwarding.srs.exclude_domains": listed, "forwarding.srs.enabled": True}) == []
    # An empty list and a list without a stated switch never trip the dependency.
    assert REGISTRY.check_dependencies({"forwarding.srs.exclude_domains": [], "forwarding.srs.enabled": False}) == []
    assert REGISTRY.check_dependencies({"forwarding.srs.enabled": False}) == []
    assert [v.key for v in REGISTRY.check_dependencies({"forwarding.srs.exclude_domains": listed})] == [
        "forwarding.srs.exclude_domains"
    ]


def test_service_profile_keys_exist_for_every_managed_service() -> None:
    keys = {d.key for d in REGISTRY.definitions}
    assert {"services.rspamd.enabled", "services.opendkim.enabled", "services.imap.enabled"} <= keys


def test_templates_resolve_placeholders() -> None:
    _, params = REGISTRY.lookup("mailbox.anna.b@example.org.quota")
    assert params == {"address": "anna.b@example.org"}
    _, params = REGISTRY.lookup("alias.@example.org.targets")
    assert params == {"alias": "@example.org"}


@pytest.mark.parametrize(
    ("key", "below", "minimum"),
    [(KEY_METRICS_RAW_DAYS, 29, 30), (KEY_METRICS_AGGREGATE_DAYS, 365, 366)],
)
def test_retention_minimums_match_what_the_metric_store_accepts(
    tmp_path: Path, key: str, below: int, minimum: int
) -> None:
    with pytest.raises(SettingValueError, match="at least"):
        REGISTRY.validate(key, below)
    assert REGISTRY.validate(key, minimum) == minimum
    raw, aggregate = (minimum, 366) if key == KEY_METRICS_RAW_DAYS else (30, minimum)
    MetricStore(tmp_path).set_retention(raw, aggregate)
    with pytest.raises(ValueError, match="retention"):
        MetricStore(tmp_path).set_retention(*((below, 366) if key == KEY_METRICS_RAW_DAYS else (30, below)))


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


def test_the_host_name_filter_score_is_bounded_and_acts_only_with_the_filter_on() -> None:
    key = "spam.hfilter.hostname_unknown_score"
    for value in (0, 6, 20):
        assert REGISTRY.validate(key, value) == value
    for value in (-1, 21, 6.5, "6", True, None):
        with pytest.raises(SettingValueError):
            REGISTRY.validate(key, value)
    off = REGISTRY.check_dependencies({key: 10, "spam.hfilter.enabled": False, "services.rspamd.enabled": True})
    assert [(v.key, v.requires_key) for v in off] == [(key, "spam.hfilter.enabled")]
    assert REGISTRY.check_dependencies({key: 6, "spam.hfilter.enabled": False, "services.rspamd.enabled": True}) == []
    assert REGISTRY.check_dependencies({key: 10, "spam.hfilter.enabled": True, "services.rspamd.enabled": True}) == []
    no_rspamd = REGISTRY.check_dependencies({"spam.hfilter.enabled": True, "services.rspamd.enabled": False})
    assert [v.requires_key for v in no_rspamd] == ["services.rspamd.enabled"]
    assert REGISTRY.check_dependencies({"spam.mark_as_read.enabled": True, "services.rspamd.enabled": False}) == []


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


@settings(max_examples=200, deadline=None)
@given(message=SIZE_VALUES, mailbox=SIZE_VALUES)
def test_property_size_invariant_holds_exactly_for_zero_or_covering_mailbox_limit(message: int, mailbox: int) -> None:
    values = {KEY_MESSAGE_SIZE_LIMIT: message, KEY_MAILBOX_SIZE_LIMIT: mailbox}
    assert REGISTRY.validate(KEY_MESSAGE_SIZE_LIMIT, message) == message
    assert REGISTRY.validate(KEY_MAILBOX_SIZE_LIMIT, mailbox) == mailbox
    violations = REGISTRY.check_constraints(values)
    assert (violations == []) == (mailbox == 0 or (message > 0 and mailbox >= message))
    assert all(v.keys == (KEY_MAILBOX_SIZE_LIMIT, KEY_MESSAGE_SIZE_LIMIT) for v in violations)


def test_size_constraint_evaluates_a_missing_value_as_its_default() -> None:
    assert REGISTRY.check_constraints({}) == []
    assert REGISTRY.check_constraints({KEY_MAILBOX_SIZE_LIMIT: 1})
    assert REGISTRY.check_constraints({KEY_MESSAGE_SIZE_LIMIT: 0, KEY_MAILBOX_SIZE_LIMIT: 1})
    assert REGISTRY.check_constraints({KEY_MESSAGE_SIZE_LIMIT: 0}) == []


@pytest.mark.parametrize("key", [KEY_MESSAGE_SIZE_LIMIT, KEY_MAILBOX_SIZE_LIMIT])
def test_size_limits_accept_the_range_bounds_and_nothing_beyond(key: str) -> None:
    assert REGISTRY.validate(key, 0) == 0
    assert REGISTRY.validate(key, LONG_MAX) == LONG_MAX
    with pytest.raises(SettingValueError, match="at least"):
        REGISTRY.validate(key, -1)
    with pytest.raises(SettingValueError, match="at most"):
        REGISTRY.validate(key, LONG_MAX + 1)


def test_start_settings_use_the_start_class_and_have_no_readable_actual_value() -> None:
    keys = ("spam.greylisting.enabled", "spam.learning.auto.enabled", KEY_MESSAGE_SIZE_LIMIT, KEY_MAILBOX_SIZE_LIMIT)
    for key in keys:
        definition, _ = REGISTRY.lookup(key)
        assert definition.apply_class is ApplyClass.MAIL_SERVER_RESTART
        assert definition.readable_actual is False


def test_no_managed_key_names_an_excluded_dms_parameter() -> None:
    for definition in REGISTRY.definitions:
        normalized = re.sub(r"[.\-]", "_", definition.key.lower())
        assert not EXCLUDED_TOKENS & set(normalized.split("_")), definition.key
        assert not [name for name in EXCLUDED_COMPOUNDS if name in normalized], definition.key


def test_stored_schema_carries_apply_class_group_bounds_and_constraint_of_the_size_limits() -> None:
    stored = {s["key"]: s for s in json.loads(STORED_SCHEMA.read_text(encoding="utf-8"))["settings"]}
    for key in (KEY_MESSAGE_SIZE_LIMIT, KEY_MAILBOX_SIZE_LIMIT):
        assert (stored[key]["apply_class"], stored[key]["minimum"], stored[key]["maximum"]) == (
            "mail_server_restart",
            0,
            LONG_MAX,
        )
        assert stored[key]["group"] == "delivery"
    assert [c["kind"] for c in stored[KEY_MAILBOX_SIZE_LIMIT]["constraints"]] == ["mailbox_zero_or_at_least_message"]


def test_service_switches_are_changeable_profile_fixed_or_unsupported_with_a_reason() -> None:
    services = {d.key: d for d in REGISTRY.definitions if d.key.startswith("services.")}
    changeable = {k for k, d in services.items() if d.restriction is None}
    assert changeable == {f"services.{n}.enabled" for n in ("clamav", "postgrey", "pop3", "managesieve")}
    assert all(services[k].apply_class is ApplyClass.MAIL_SERVER_RESTART for k in changeable)
    assert REGISTRY.lookup(KEY_SRS_ENABLED)[0].restriction is None
    assert changeable | {KEY_SRS_ENABLED} <= {*SWITCH_KEYS, *DOVECOT_FIELDS, KEY_SRS_ENABLED}
    fixed = {k for k, d in services.items() if d.restriction is Restriction.PROFILE_FIXED}
    assert fixed == {
        f"services.{n}.enabled" for n in ("rspamd", "opendmarc", "policyd_spf", "amavis", "spamassassin", "imap")
    }
    unsupported = {k for k, d in services.items() if d.restriction is Restriction.UNSUPPORTED}
    assert unsupported == {f"services.{n}.enabled" for n in ("opendkim", "fail2ban", "fetchmail", "getmail")}
    for key in fixed | unsupported:
        assert services[key].apply_class is ApplyClass.UNSUPPORTED
        assert services[key].restriction_reason
    dkim = REGISTRY.lookup("dkim.signing.engine")[0]
    assert (dkim.restriction, dkim.apply_class) == (Restriction.UNSUPPORTED, ApplyClass.UNSUPPORTED)


def test_a_restriction_needs_a_reason_and_the_unsupported_class_needs_a_restriction() -> None:
    base = {"key": "services.x.enabled", "type": "boolean", "description": "x", "readable_actual": False}
    with pytest.raises(ValueError, match="belong together"):
        SettingDefinition(**base, apply_class=ApplyClass.UNSUPPORTED, restriction=Restriction.UNSUPPORTED)
    with pytest.raises(ValueError, match="only a restricted setting"):
        SettingDefinition(**base, apply_class=ApplyClass.UNSUPPORTED)
    with pytest.raises(ValueError, match="only a restricted setting"):
        SettingDefinition(
            **base,
            apply_class=ApplyClass.MAIL_SERVER_RESTART,
            restriction=Restriction.PROFILE_FIXED,
            restriction_reason="r",
        )
