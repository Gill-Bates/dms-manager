#!/usr/bin/env python3
#
# tests/provisioning/test_start_set.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The start set DMS needs before the GUI exists comes from the versioned adapter."""

from __future__ import annotations

import ipaddress
import re

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from app.adapters.registry import start_settings_for
from app.adapters.simulated import STARTING_PROPOSAL_ENV
from app.adapters.v17.start_operations import read_start_text
from app.adapters.v17.start_set import (
    ALLOWED_VARIABLES,
    FIXED_SERVICE_VARIABLES,
    MANAGED_START_VARIABLES,
    PROFILE_FIXED_VARIABLES,
    RESET,
    WIZARD_FIXED_VARIABLES,
    Reset,
    StartValueError,
    classify_value_source,
    parse_start_set,
    render_managed_values,
    render_start_set,
    render_value_files,
    v17_start_settings,
    value_file_pointers,
    write_order,
)
from app.schemas.domain import ValueSource
from app.settings.registry import (
    KEY_LOGROTATE_COUNT,
    KEY_LOGWATCH_RECIPIENT,
    KEY_MAILBOX_SIZE_LIMIT,
    KEY_MESSAGE_SIZE_LIMIT,
    KEY_PFLOGSUMM_RECIPIENT,
    KEY_PFLOGSUMM_TRIGGER,
    KEY_RELAY_DEFAULT_HOST,
    KEY_REPORT_RECIPIENT,
    KEY_SRS_EXCLUDE_DOMAINS,
    SettingValueError,
    default_registry,
)

DOMAIN = "mail-test.org"
LONG_MAX = 9223372036854775807
SIZE_KEYS = (KEY_MESSAGE_SIZE_LIMIT, KEY_MAILBOX_SIZE_LIMIT)
SWITCH_KEYS = (
    "spam.greylisting.enabled",
    "spam.learning.auto.enabled",
    "spam.move_to_junk.enabled",
    "spam.check_authenticated.enabled",
    "spam.hfilter.enabled",
    "spam.mark_as_read.enabled",
    "security.sender_spoof_protection.enabled",
    "smtp.dnsbl.enabled",
    "smtp.reject_unknown_client_hostname.enabled",
    "forwarding.srs.enabled",
)
SRS_CLASSES = ("envelope_sender", "header_sender", "envelope_sender,header_sender")
ENUM_VALUES = {
    "tls.level": ("modern", "intermediate"),
    "smtp.postscreen.action": ("enforce", "drop", "ignore"),
    "forwarding.srs.sender_classes": SRS_CLASSES,
}
ENUM_TEXTS = {
    "TLS_LEVEL": ("modern", "intermediate"),
    "POSTSCREEN_ACTION": ("enforce", "drop", "ignore"),
    "SRS_SENDER_CLASSES": SRS_CLASSES,
    "PFLOGSUMM_TRIGGER": ("daily_cron", "logrotate"),
    "LOGWATCH_INTERVAL": ("none", "daily", "weekly"),
    "LOGROTATE_INTERVAL": ("daily", "weekly", "monthly"),
    "RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE": tuple(str(score) for score in range(21)),
}
VALUE_TEXT_MAX = 256
DOMAIN_MAX = 253
DOMAIN_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
REPORT_ADDRESS_ORACLE = re.compile(rf"[a-z0-9][a-z0-9._+-]{{0,63}}@{DOMAIN_LABEL}(\.{DOMAIN_LABEL})*")
REPORT_ADDRESSES = ("postmaster@example.org", "a.b+c_d-e@mail.example.org", "r1@example.net")
REPORT_ADDRESSES_INVALID = (
    "",
    "Postmaster@example.org",
    "-oX@example.org",
    ".a@example.org",
    "a b@example.org",
    "a%b@example.org",
    "a@",
    "@example.org",
    "a@example.org,",
    "a@example.org,,b@example.org",
    "a@example.org;b@example.org",
    "a@example.org b@example.org",
    "a@b@example.org",
    "<a@example.org>",
    "a@Example.org",
    "a@-example.org",
    "a'b@example.org",
    "a$b@example.org",
)
DOMAIN_LIST_ORACLE = re.compile(rf"{DOMAIN_LABEL}(\.{DOMAIN_LABEL})*(,{DOMAIN_LABEL}(\.{DOMAIN_LABEL})*)*")
RELAY_HOST_ORACLE = re.compile(
    rf"(?:(?P<plain>{DOMAIN_LABEL}(?:\.{DOMAIN_LABEL})*)|\[(?P<bracketed>{DOMAIN_LABEL}(?:\.{DOMAIN_LABEL})*|[0-9a-f.:]+)\])"
    r"(?::[1-9][0-9]{0,4})?"
)
PORT_MAX = 65535
REPORT_ADDRESS_MAX = 254
REPORT_LIST_VARIABLES = ("PFLOGSUMM_RECIPIENT", "LOGWATCH_RECIPIENT")
REPORT_VARIABLES = (*REPORT_LIST_VARIABLES, "PFLOGSUMM_SENDER", "LOGWATCH_SENDER", "REPORT_RECIPIENT", "REPORT_SENDER")
# Variables whose DMS default is empty, so an empty file text is their reset and no other variable takes one.
EMPTY_RESET_VARIABLES = frozenset(("DEFAULT_RELAY_HOST", "SRS_EXCLUDE_DOMAINS", "PFLOGSUMM_TRIGGER", *REPORT_VARIABLES))
REPORT_RECIPIENTS_MAX = 10
RELAY_TEXT_MAX = 255
RELAY_HOSTS = ("smtp.example.org", "smtp.example.org:587", "[smtp.example.org]:587", "[192.0.2.10]:25", "[2001:db8::1]")
RELAY_INVALID = (
    "Smtp.example.org",
    "smtp.example.org:0",
    "smtp.example.org:65536",
    "smtp.example.org:0587",
    "smtp.example.org:smtp",
    "[smtp.example.org",
    "smtp.example.org]",
    "[[smtp.example.org]]",
    "[]:25",
    "2001:db8::1",
    "[2001:db8::1%eth0]",
    "[999.1.1.1]",
    "user:secret@smtp.example.org",
    "user@smtp.example.org",
    "smtp.example.org 587",
    "smtp.example.org;id",
    "smtp.example.org/x",
    "smtp_example.org",
    ".example.org",
    "a..org",
    "smtp.example.org:587:25",
)
EXAMPLES = settings(max_examples=200, deadline=None)

# Plain numbers, boundary numbers and junk text, so the generators reach both sides of every validator.
CANDIDATE_TEXT = st.one_of(
    st.text(max_size=300),
    st.text(alphabet="0123456789'&\\|/ \n$`;+_-", max_size=22),
    st.integers(-5, 2**64).map(str),
    st.sampled_from([str(LONG_MAX), str(LONG_MAX + 1), "0", "00", "01", "1", "-0"]),
    st.sampled_from(
        ["modern", "intermediate", "enforce", "drop", "ignore", "Modern", "old", "enforce ", "drop|ignore"]
    ),
    st.sampled_from([*RELAY_HOSTS, *RELAY_INVALID]),
    st.sampled_from([*REPORT_ADDRESSES, *REPORT_ADDRESSES_INVALID, ",".join(REPORT_ADDRESSES), "daily_cron", "none"]),
    st.sampled_from(["1", "4", "999", "1000", "0", "weekly", "monthly"]),
    st.sampled_from(
        [*SRS_CLASSES, "example.org", "a.example.org,b.net", "a,,b", "Example.org", "a.org,a.org", ".a.org", "a b,c"]
    ),
)
SIZE_VALUE = st.one_of(st.integers(0, 6), st.sampled_from([10240000, 10240001, LONG_MAX]))
SCALAR_BY_KEY = {
    **dict.fromkeys(SIZE_KEYS, SIZE_VALUE),
    **dict.fromkeys(SWITCH_KEYS, st.booleans()),
    **{key: st.sampled_from(values) for key, values in ENUM_VALUES.items()},
    KEY_SRS_EXCLUDE_DOMAINS: st.lists(st.sampled_from(["example.org", "a.b-c.de", "x1.net"]), unique=True, max_size=3),
}


def _settings() -> dict[str, str]:
    return v17_start_settings(ssl_type="manual", tls_dir="/etc/dms-certs", postmaster=f"postmaster@{DOMAIN}")


def test_adapter_owns_the_start_set_with_tls_postmaster_and_the_function_profile() -> None:
    settings = _settings()
    assert settings["SSL_TYPE"] == "manual"
    assert settings["SSL_CERT_PATH"] == "/etc/dms-certs/fullchain.pem"
    assert settings["POSTMASTER_ADDRESS"] == f"postmaster@{DOMAIN}"
    assert settings["TZ"] == "Etc/UTC"
    assert {key: settings[key] for key in STARTING_PROPOSAL_ENV} == STARTING_PROPOSAL_ENV


def test_a_declared_version_selects_its_adapter_and_an_unknown_one_fails() -> None:
    assert start_settings_for("17.0.0") is v17_start_settings
    for unreleased in ("", "99.0.0"):
        with pytest.raises(KeyError):
            start_settings_for(unreleased)


def test_render_and_parse_round_trip_and_reject_unsafe_input() -> None:
    assert parse_start_set(render_start_set(_settings())) == _settings()
    with pytest.raises(ValueError, match="name"):
        render_start_set({"bad key": "1"})
    with pytest.raises(ValueError, match="value"):
        render_start_set({"SSL_TYPE": "a\nENABLE_X=1"})
    for timezone in ("Europe/Berlin", "", "UTC", "../../etc/localtime"):
        with pytest.raises(ValueError, match="TZ"):
            render_start_set({**_settings(), "TZ": timezone})
        with pytest.raises(ValueError, match="TZ"):
            parse_start_set(f"TZ={timezone}\n")
    without_timezone = {key: value for key, value in _settings().items() if key != "TZ"}
    with pytest.raises(ValueError, match="TZ"):
        render_value_files(without_timezone)


def test_the_variable_sets_are_disjoint_and_their_union_is_the_allowlist() -> None:
    sets = (WIZARD_FIXED_VARIABLES, PROFILE_FIXED_VARIABLES, frozenset(MANAGED_START_VARIABLES))
    assert sum(len(item) for item in sets) == len(frozenset().union(*sets))
    assert frozenset().union(*sets) == ALLOWED_VARIABLES
    assert set(value_file_pointers()) == {f"{name}__FILE" for name in ALLOWED_VARIABLES}
    assert {name for name, item in MANAGED_START_VARIABLES.items() if item.observation == "ehlo_size"} == {
        "POSTFIX_MESSAGE_SIZE_LIMIT"
    }


def test_each_dms_default_equals_the_registry_default() -> None:
    registry = default_registry()
    for variable in MANAGED_START_VARIABLES.values():
        assert variable.decode(variable.dms_default) == registry.lookup(variable.logical_key)[0].default


def test_managed_values_render_to_file_text_and_resets_remove_the_file() -> None:
    entries = render_managed_values({KEY_MESSAGE_SIZE_LIMIT: 52428800, "spam.greylisting.enabled": True})
    assert entries == [("start/POSTFIX_MESSAGE_SIZE_LIMIT", "52428800"), ("start/RSPAMD_GREYLISTING", "1")]
    assert render_managed_values({KEY_MAILBOX_SIZE_LIMIT: RESET}) == [("start/POSTFIX_MAILBOX_SIZE_LIMIT", None)]
    assert render_managed_values({KEY_MESSAGE_SIZE_LIMIT: 9223372036854775807})[0][1] == "9223372036854775807"


def test_managed_values_refuse_fixed_unknown_and_invalid_input_without_any_entry() -> None:
    for key in ("OVERRIDE_HOSTNAME", "ENABLE_RSPAMD", "mail.unknown", *FIXED_SERVICE_VARIABLES):
        with pytest.raises(StartValueError):
            render_managed_values({KEY_MESSAGE_SIZE_LIMIT: 1, key: 1})
    for value in (-1, 9223372036854775808, True, "1", 1.5, None):
        with pytest.raises(StartValueError):
            render_managed_values({KEY_MESSAGE_SIZE_LIMIT: value})


def test_validator_and_parser_refuse_text_that_a_shell_or_bash_arithmetic_would_act_on() -> None:
    size = MANAGED_START_VARIABLES["POSTFIX_MESSAGE_SIZE_LIMIT"]
    for text in ("", "010", "1'", "1\n2", "$(id)", "`id`", "1;2", "a[$(id)]", " 1", "+1", "1_0", "١٢", "9" * 20):
        with pytest.raises(StartValueError):
            size.parse(text)
        with pytest.raises(StartValueError):
            classify_value_source("POSTFIX_MESSAGE_SIZE_LIMIT", text)
        with pytest.raises(ValueError, match="value"):
            render_start_set({"POSTFIX_MESSAGE_SIZE_LIMIT": text})
    for text in ("", "2", "true", "01"):
        with pytest.raises(StartValueError):
            MANAGED_START_VARIABLES["RSPAMD_LEARN"].parse(text)
    for text in ("a b", "a'b", "a\nb", ""):
        with pytest.raises(ValueError, match="value"):
            render_start_set({"SSL_TYPE": text})


def test_stage_three_settings_render_their_own_file_text_and_refuse_foreign_values() -> None:
    entries = render_managed_values(
        {
            "security.sender_spoof_protection.enabled": True,
            "tls.level": "intermediate",
            "smtp.dnsbl.enabled": True,
            "smtp.postscreen.action": "drop",
            "spam.move_to_junk.enabled": False,
            "spam.check_authenticated.enabled": True,
        }
    )
    assert dict(entries) == {
        "start/SPOOF_PROTECTION": "1",
        "start/TLS_LEVEL": "intermediate",
        "start/ENABLE_DNSBL": "1",
        "start/POSTSCREEN_ACTION": "drop",
        "start/MOVE_SPAM_TO_JUNK": "0",
        "start/RSPAMD_CHECK_AUTHENTICATED": "1",
    }
    assert render_managed_values({"spam.move_to_junk.enabled": RESET}) == [("start/MOVE_SPAM_TO_JUNK", None)]
    for key, value in (("tls.level", "old"), ("smtp.postscreen.action", "block"), ("tls.level", 1)):
        with pytest.raises(StartValueError):
            render_managed_values({key: value})
    for name, text in (("TLS_LEVEL", "Modern"), ("POSTSCREEN_ACTION", "drop;id"), ("SPOOF_PROTECTION", "true")):
        with pytest.raises(StartValueError):
            MANAGED_START_VARIABLES[name].parse(text)
    # DMS applies MOVE_SPAM_TO_JUNK=1 when the file is missing, so the explicit default is "1".
    assert classify_value_source("MOVE_SPAM_TO_JUNK", "1") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("MOVE_SPAM_TO_JUNK", "0") is ValueSource.USER_OVERRIDE
    assert classify_value_source("TLS_LEVEL", "modern") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("POSTSCREEN_ACTION", None) is ValueSource.NEVER_SET


def test_srs_settings_render_their_own_file_text_and_an_empty_list_removes_the_file() -> None:
    entries = render_managed_values(
        {
            "forwarding.srs.enabled": True,
            KEY_SRS_EXCLUDE_DOMAINS: ["example.org", "mail.example.net"],
            "forwarding.srs.sender_classes": "envelope_sender,header_sender",
        }
    )
    assert dict(entries) == {
        "start/ENABLE_SRS": "1",
        "start/SRS_EXCLUDE_DOMAINS": "example.org,mail.example.net",
        "start/SRS_SENDER_CLASSES": "envelope_sender,header_sender",
    }
    assert render_managed_values({KEY_SRS_EXCLUDE_DOMAINS: []}) == [("start/SRS_EXCLUDE_DOMAINS", None)]
    assert render_managed_values({KEY_SRS_EXCLUDE_DOMAINS: RESET}) == [("start/SRS_EXCLUDE_DOMAINS", None)]
    variable = MANAGED_START_VARIABLES["SRS_EXCLUDE_DOMAINS"]
    assert variable.parse("a.org,b.org") == ["a.org", "b.org"]
    assert classify_value_source("SRS_EXCLUDE_DOMAINS", None) is ValueSource.NEVER_SET
    assert classify_value_source("SRS_EXCLUDE_DOMAINS", "a.org") is ValueSource.USER_OVERRIDE
    assert classify_value_source("SRS_SENDER_CLASSES", "envelope_sender") is ValueSource.EXPLICIT_DEFAULT
    # An empty file is the DMS default of the list, so it classifies as the explicit default.
    assert classify_value_source("SRS_EXCLUDE_DOMAINS", "") is ValueSource.EXPLICIT_DEFAULT


def test_list_values_with_characters_a_sed_replacement_acts_on_are_refused_by_the_validator() -> None:
    # DMS inserts SRS_EXCLUDE_DOMAINS into a sed replacement: & \\ | / and quotes must never reach a value file.
    bad = [
        "a.org&b",
        "a.org|b",
        "a\\b.org",
        "a.org/b",
        "a'b.org",
        "a.org\nb.org",
        "a b.org",
        "A.org",
        ".a.org",
        "a..org",
    ]
    for item in bad:
        with pytest.raises(SettingValueError):
            default_registry().validate(KEY_SRS_EXCLUDE_DOMAINS, [item])
        with pytest.raises(StartValueError):
            render_managed_values({KEY_SRS_EXCLUDE_DOMAINS: [item]})
    for text in ("a.org&b", "a.org,b|c", "a.org,", ",a.org", "a.org,,b.org", "a,org\\"):
        with pytest.raises(StartValueError):
            MANAGED_START_VARIABLES["SRS_EXCLUDE_DOMAINS"].parse(text)
    for value in (
        ["a.org", "a.org"],
        ["", "a.org"],
        "a.org",
        [1],
        ["a.org," + "b" * 300],
        [f"d{n}.org" for n in range(40)],
    ):
        with pytest.raises(SettingValueError):
            default_registry().validate(KEY_SRS_EXCLUDE_DOMAINS, value)
    for text in ("header_sender,envelope_sender", "envelope_sender,", "all"):
        with pytest.raises(StartValueError):
            MANAGED_START_VARIABLES["SRS_SENDER_CLASSES"].parse(text)


def test_relay_default_host_renders_its_own_file_text_and_a_reset_removes_the_file() -> None:
    for text in RELAY_HOSTS:
        assert render_managed_values({KEY_RELAY_DEFAULT_HOST: text}) == [("start/DEFAULT_RELAY_HOST", text)]
        assert MANAGED_START_VARIABLES["DEFAULT_RELAY_HOST"].parse(text) == text
    assert render_managed_values({KEY_RELAY_DEFAULT_HOST: RESET}) == [("start/DEFAULT_RELAY_HOST", None)]
    assert classify_value_source("DEFAULT_RELAY_HOST", None) is ValueSource.NEVER_SET
    assert classify_value_source("DEFAULT_RELAY_HOST", "[smtp.example.org]:587") is ValueSource.USER_OVERRIDE
    # The DMS default is "no relay", which the registry shows as no value; an empty file is that default.
    assert default_registry().lookup(KEY_RELAY_DEFAULT_HOST)[0].default is None
    assert classify_value_source("DEFAULT_RELAY_HOST", "") is ValueSource.EXPLICIT_DEFAULT


def test_relay_default_host_refuses_text_that_is_no_host_and_any_login() -> None:
    for text in RELAY_INVALID:
        with pytest.raises(SettingValueError):
            default_registry().validate(KEY_RELAY_DEFAULT_HOST, text)
        with pytest.raises(StartValueError):
            render_managed_values({KEY_RELAY_DEFAULT_HOST: text})
        with pytest.raises(StartValueError):
            MANAGED_START_VARIABLES["DEFAULT_RELAY_HOST"].parse(text)
    for value in ("", "a" * 256, 587, True, ["smtp.example.org"], None):
        with pytest.raises(StartValueError):
            render_managed_values({KEY_RELAY_DEFAULT_HOST: value})


def test_relay_credentials_and_the_split_relay_variables_cannot_reach_a_value_file() -> None:
    # Credentials stay out of scope (E2): no variable, no Logical_Key and no pointer exists for them.
    for name in ("RELAY_HOST", "RELAY_PORT", "RELAY_USER", "RELAY_PASSWORD"):
        assert name not in ALLOWED_VARIABLES
        assert f"{name}__FILE" not in value_file_pointers()
        with pytest.raises(ValueError, match="name"):
            render_start_set({name: "x"})
    for key in ("relay.credentials", "relay.user", "relay.password", "relay.host", "relay.port"):
        with pytest.raises(StartValueError):
            render_managed_values({key: "secret"})
    assert not any("RELAY" in variable.name for variable in FIXED_SERVICE_VARIABLES.values())
    assert [name for name in MANAGED_START_VARIABLES if "RELAY" in name] == ["DEFAULT_RELAY_HOST"]


def test_report_settings_render_their_own_files_and_a_reset_or_empty_list_removes_them() -> None:
    # The comma between recipients is UNPROVEN until gate check SS-15A has run; this pins the chosen text only.
    both = ["a@example.org", "b@example.net"]
    assert render_managed_values({KEY_PFLOGSUMM_RECIPIENT: both}) == [
        ("start/PFLOGSUMM_RECIPIENT", "a@example.org,b@example.net")
    ]
    assert MANAGED_START_VARIABLES["LOGWATCH_RECIPIENT"].parse("a@example.org,b@example.net") == both
    assert render_managed_values({KEY_LOGWATCH_RECIPIENT: []}) == [("start/LOGWATCH_RECIPIENT", None)]
    assert render_managed_values({KEY_REPORT_RECIPIENT: "ops@example.org"}) == [
        ("start/REPORT_RECIPIENT", "ops@example.org")
    ]
    assert render_managed_values({KEY_LOGROTATE_COUNT: 12}) == [("start/LOGROTATE_COUNT", "12")]
    assert render_managed_values({KEY_PFLOGSUMM_TRIGGER: RESET}) == [("start/PFLOGSUMM_TRIGGER", None)]
    assert classify_value_source("PFLOGSUMM_TRIGGER", None) is ValueSource.NEVER_SET
    assert classify_value_source("PFLOGSUMM_TRIGGER", "logrotate") is ValueSource.USER_OVERRIDE
    assert classify_value_source("LOGROTATE_COUNT", "4") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("LOGWATCH_INTERVAL", "none") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("LOGROTATE_INTERVAL", "daily") is ValueSource.USER_OVERRIDE
    for name in ("PFLOGSUMM_SENDER", "REPORT_RECIPIENT", "PFLOGSUMM_TRIGGER", "LOGWATCH_RECIPIENT", "REPORT_SENDER"):
        assert classify_value_source(name, "") is ValueSource.EXPLICIT_DEFAULT
    for name in ("LOGROTATE_COUNT", "LOGROTATE_INTERVAL", "LOGWATCH_INTERVAL"):
        with pytest.raises(StartValueError):
            classify_value_source(name, "")


def test_the_host_name_filter_score_is_a_whole_number_from_0_to_20() -> None:
    name, key = "RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE", "spam.hfilter.hostname_unknown_score"
    variable = MANAGED_START_VARIABLES[name]
    for value in (0, 6, 20):
        assert render_managed_values({key: value}) == [(f"start/{name}", str(value))]
        assert variable.parse(str(value)) == value
    for value in (-1, 21, 6.5, "", True, None):
        with pytest.raises((StartValueError, SettingValueError)):
            render_managed_values({key: value})
    for text in ("21", "-1", "6.5", "", "06", "1 ", "6;rm", "+6", "٦"):
        with pytest.raises(StartValueError):
            variable.parse(text)
    assert classify_value_source(name, "6") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("RSPAMD_HFILTER", "1") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("MARK_SPAM_AS_READ", "1") is ValueSource.USER_OVERRIDE


def test_report_addresses_are_refused_unless_they_are_one_plain_lowercase_address() -> None:
    registry = default_registry()
    for text in REPORT_ADDRESSES_INVALID:
        for key in ("reports.pflogsumm.sender", "reports.logwatch.sender", "reports.recipient", "reports.sender"):
            with pytest.raises(SettingValueError):
                registry.validate(key, text)
            with pytest.raises(StartValueError):
                render_managed_values({key: text})
        for key in ("reports.pflogsumm.recipient", "reports.logwatch.recipient"):
            with pytest.raises(SettingValueError):
                registry.validate(key, [text])
    for key in ("reports.pflogsumm.recipient", "reports.logwatch.recipient"):
        for value in (
            ["a@example.org", "a@example.org"],
            [f"u{n}@example.org" for n in range(11)],
            [1],
            "a@example.org",
        ):
            with pytest.raises(SettingValueError):
                registry.validate(key, value)
    for text in REPORT_ADDRESSES:
        assert registry.validate("reports.sender", text) == text
        assert registry.validate("reports.pflogsumm.recipient", [text]) == [text]
    # A single address stays valid under any separator result of SS-15A, so REPORT_RECIPIENT takes no list.
    with pytest.raises(SettingValueError):
        registry.validate("reports.recipient", ["a@example.org"])
    # The value file text of the lists is the layer-4 charset, so a semicolon or space never reaches a file.
    for text in ("a@example.org;b@example.org", "a@example.org b@example.org", "a@example.org,"):
        with pytest.raises(StartValueError):
            MANAGED_START_VARIABLES["PFLOGSUMM_RECIPIENT"].parse(text)


def test_the_value_source_follows_the_file() -> None:
    assert classify_value_source("POSTFIX_MESSAGE_SIZE_LIMIT", None) is ValueSource.NEVER_SET
    assert classify_value_source("POSTFIX_MESSAGE_SIZE_LIMIT", "10240000") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("POSTFIX_MESSAGE_SIZE_LIMIT", "1") is ValueSource.USER_OVERRIDE
    assert classify_value_source("RSPAMD_LEARN", "0") is ValueSource.EXPLICIT_DEFAULT
    assert classify_value_source("OVERRIDE_HOSTNAME", None) is ValueSource.PROFILE_FIXED
    assert classify_value_source("ENABLE_RSPAMD", "1") is ValueSource.PROFILE_FIXED
    with pytest.raises(StartValueError):
        classify_value_source("SOMETHING_ELSE", None)


def test_write_order_keeps_every_intermediate_state_valid_or_returns_no_plan() -> None:
    raise_both = {KEY_MESSAGE_SIZE_LIMIT: 20, KEY_MAILBOX_SIZE_LIMIT: 30}
    assert write_order({KEY_MESSAGE_SIZE_LIMIT: 10, KEY_MAILBOX_SIZE_LIMIT: 10}, raise_both) == [
        KEY_MAILBOX_SIZE_LIMIT,
        KEY_MESSAGE_SIZE_LIMIT,
    ]
    lower_both = {KEY_MESSAGE_SIZE_LIMIT: 5, KEY_MAILBOX_SIZE_LIMIT: 6}
    assert write_order({KEY_MESSAGE_SIZE_LIMIT: 20, KEY_MAILBOX_SIZE_LIMIT: 30}, lower_both) == [
        KEY_MESSAGE_SIZE_LIMIT,
        KEY_MAILBOX_SIZE_LIMIT,
    ]
    assert write_order({}, {}) == []
    assert write_order({}, {KEY_MAILBOX_SIZE_LIMIT: RESET}) == [KEY_MAILBOX_SIZE_LIMIT]
    assert write_order({KEY_MESSAGE_SIZE_LIMIT: 20, KEY_MAILBOX_SIZE_LIMIT: 20}, {KEY_MAILBOX_SIZE_LIMIT: 5}) is None


def _is_valid_text(variable_name: str, text: str) -> bool:
    """Independent oracle for a valid managed value file text."""
    if text == "":
        return variable_name in EMPTY_RESET_VARIABLES
    if variable_name in {"POSTFIX_MESSAGE_SIZE_LIMIT", "POSTFIX_MAILBOX_SIZE_LIMIT"}:
        return re.fullmatch(r"0|[1-9][0-9]*", text) is not None and int(text) <= LONG_MAX
    if variable_name == "SRS_EXCLUDE_DOMAINS":
        return (
            DOMAIN_LIST_ORACLE.fullmatch(text) is not None
            and len(text.split(",")) == len(set(text.split(",")))
            and len(text) <= VALUE_TEXT_MAX
            and all(len(domain) <= DOMAIN_MAX for domain in text.split(","))
        )
    if variable_name == "DEFAULT_RELAY_HOST":
        return _is_valid_relay_text(text)
    if variable_name in REPORT_VARIABLES or variable_name == "LOGROTATE_COUNT":
        return _is_valid_report_text(variable_name, text)
    return text in ENUM_TEXTS.get(variable_name, {"0", "1"})


def _is_valid_report_text(variable_name: str, text: str) -> bool:
    if variable_name == "LOGROTATE_COUNT":
        return re.fullmatch(r"[1-9][0-9]{0,2}", text) is not None
    addresses = text.split(",") if variable_name in REPORT_LIST_VARIABLES else [text]
    return (
        all(len(a) <= REPORT_ADDRESS_MAX and REPORT_ADDRESS_ORACLE.fullmatch(a) for a in addresses)
        and len(set(addresses)) == len(addresses)
        and len(addresses) <= REPORT_RECIPIENTS_MAX
        and len(text) <= VALUE_TEXT_MAX
    )


def _is_valid_relay_text(text: str) -> bool:
    match = RELAY_HOST_ORACLE.fullmatch(text)
    if match is None or len(text) > RELAY_TEXT_MAX:
        return False
    port = None if text.endswith("]") else re.search(r"(?<=:)[0-9]+$", text)
    if port is not None and int(port.group()) > PORT_MAX:
        return False
    host = match["plain"] or match["bracketed"]
    if ":" in host or re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
    return True


@EXAMPLES
@given(text=CANDIDATE_TEXT, name=st.sampled_from(sorted(MANAGED_START_VARIABLES)))
def test_property_every_accepted_managed_text_is_shell_safe_and_canonical(name: str, text: str) -> None:
    variable = MANAGED_START_VARIABLES[name]
    if not _is_valid_text(name, text):
        with pytest.raises(StartValueError):
            variable.parse(text)
        return
    value = variable.parse(text)
    if text == "":
        assert value in (None, [])
        return
    assert re.fullmatch(r"[\x21-\x26\x28-\x7e]{1,256}", text)
    assert not set(text) & set("&\\|/'")
    assert variable.render(value) == text


@EXAMPLES
@given(text=CANDIDATE_TEXT, name=st.sampled_from(sorted(ALLOWED_VARIABLES)))
def test_property_the_start_set_accepts_only_shell_safe_values_when_writing_and_reading(name: str, text: str) -> None:
    try:
        rendered = render_start_set({name: text})
    except StartValueError:
        # A newline in the text is a line break for the parser, not a value.
        if "\n" not in text:
            with pytest.raises(StartValueError):
                parse_start_set(f"{name}={text}\n")
        return
    assert parse_start_set(rendered) == {name: text}
    if text == "":
        assert name in EMPTY_RESET_VARIABLES
        return
    assert re.fullmatch(r"[\x21-\x26\x28-\x7e]{1,256}", text)
    assert not set(text) & set("&\\|")
    if name in MANAGED_START_VARIABLES:
        assert _is_valid_text(name, text)
        assert "/" not in text


@EXAMPLES
@given(text=st.none() | CANDIDATE_TEXT, name=st.sampled_from(sorted(MANAGED_START_VARIABLES)))
def test_property_the_value_source_is_decided_by_the_file_text_alone(name: str, text: str | None) -> None:
    variable = MANAGED_START_VARIABLES[name]
    if text is None:
        assert classify_value_source(name, text) is ValueSource.NEVER_SET
    elif not _is_valid_text(name, text):
        with pytest.raises(StartValueError):
            classify_value_source(name, text)
    elif text == variable.dms_default:
        assert classify_value_source(name, text) is ValueSource.EXPLICIT_DEFAULT
    else:
        assert classify_value_source(name, text) is ValueSource.USER_OVERRIDE


@EXAMPLES
@given(
    text=st.none() | CANDIDATE_TEXT,
    name=st.sampled_from(sorted(WIZARD_FIXED_VARIABLES | PROFILE_FIXED_VARIABLES)),
)
def test_property_a_fixed_variable_is_always_profile_fixed(name: str, text: str | None) -> None:
    assert classify_value_source(name, text) is ValueSource.PROFILE_FIXED


@EXAMPLES
@given(
    changes=st.dictionaries(
        st.sampled_from([*SCALAR_BY_KEY, "OVERRIDE_HOSTNAME", "ENABLE_RSPAMD", "TZ", "mail.unknown"]),
        st.just(RESET),
        max_size=6,
    ),
    data=st.data(),
)
def test_property_no_mapping_writes_a_fixed_variable_and_every_entry_is_a_managed_value_file(
    changes: dict[str, object], data: st.DataObject
) -> None:
    for key in changes:
        if key in SCALAR_BY_KEY and data.draw(st.booleans()):
            changes[key] = data.draw(SCALAR_BY_KEY[key])
    if set(changes) <= SCALAR_BY_KEY.keys():
        entries = render_managed_values(changes)
        names = [path.removeprefix("start/") for path, _ in entries]
        assert len(names) == len(set(names)) == len(changes)
        assert set(names) <= MANAGED_START_VARIABLES.keys()
        assert all(text is None or _is_valid_text(name, text) for name, (_, text) in zip(names, entries, strict=True))
    else:
        with pytest.raises(StartValueError):
            render_managed_values(changes)


def _size_state_is_valid(files: dict[str, int]) -> bool:
    message = files.get(KEY_MESSAGE_SIZE_LIMIT, default_registry().lookup(KEY_MESSAGE_SIZE_LIMIT)[0].default)
    mailbox = files.get(KEY_MAILBOX_SIZE_LIMIT, default_registry().lookup(KEY_MAILBOX_SIZE_LIMIT)[0].default)
    return mailbox == 0 or (message > 0 and mailbox >= message)


@st.composite
def _valid_transition(draw: st.DrawFn) -> tuple[dict[str, int], dict[str, int | Reset]]:
    registry = default_registry()
    before = {key: draw(SIZE_VALUE) for key in SIZE_KEYS if draw(st.booleans())}
    target: dict[str, int | Reset] = {
        key: draw(SIZE_VALUE | st.just(RESET)) for key in SIZE_KEYS if draw(st.booleans())
    }
    after = {
        **before,
        **{k: registry.lookup(k)[0].default if isinstance(v, Reset) else v for k, v in target.items()},
    }
    assume(_size_state_is_valid(before) and _size_state_is_valid(after))
    return before, target


@EXAMPLES
@given(transition=_valid_transition())
def test_property_write_order_keeps_every_forward_and_restoring_state_valid(
    transition: tuple[dict[str, int], dict[str, int | Reset]],
) -> None:
    before, target = transition
    order = write_order(before, target)
    # Two size keys with a valid start and a valid end always have a safe order (S1).
    assert order is not None
    assert sorted(order) == sorted(target)
    files = dict(before)
    for key in order:
        value = target[key]
        if isinstance(value, Reset):
            files.pop(key, None)
        else:
            files[key] = value
        assert _size_state_is_valid(files)
    for key in reversed(order):
        if key in before:
            files[key] = before[key]
        else:
            files.pop(key, None)
        assert _size_state_is_valid(files)
    assert files == before


def test_only_the_services_with_a_runtime_handler_are_managed_switches_and_the_rest_is_read_only() -> None:
    managed = {v.logical_key for v in MANAGED_START_VARIABLES.values() if v.logical_key.startswith("services.")}
    assert managed == {f"services.{n}.enabled" for n in ("clamav", "postgrey", "fail2ban", "pop3", "managesieve")}
    assert managed.isdisjoint(FIXED_SERVICE_VARIABLES)
    assert {v.name for v in FIXED_SERVICE_VARIABLES.values()} <= PROFILE_FIXED_VARIABLES
    assert render_managed_values({"services.clamav.enabled": True}) == [("start/ENABLE_CLAMAV", "1")]
    assert render_managed_values({"services.postgrey.enabled": RESET}) == [("start/ENABLE_POSTGREY", None)]
    with pytest.raises(StartValueError, match="fixed by the setup"):
        render_managed_values({"services.rspamd.enabled": True})


def test_fixed_service_defaults_follow_dms_and_the_profile_still_writes_off() -> None:
    on = {"amavis": "ENABLE_AMAVIS", "opendkim": "ENABLE_OPENDKIM", "opendmarc": "ENABLE_OPENDMARC"}
    on["policyd_spf"] = "ENABLE_POLICYD_SPF"
    for service, name in on.items():
        variable = FIXED_SERVICE_VARIABLES[f"services.{service}.enabled"]
        assert (variable.name, variable.dms_default) == (name, "1")
        assert STARTING_PROPOSAL_ENV[name] == "0"
        assert read_start_text(variable.logical_key, variable, None).state == "unknown"
    others = {v.dms_default for v in FIXED_SERVICE_VARIABLES.values() if v.name not in on.values()}
    assert others == {"0"}
