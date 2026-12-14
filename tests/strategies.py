#!/usr/bin/env python3
#
# tests/strategies.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Hypothesis strategies shared by the adapter and service tests."""

from __future__ import annotations

from hypothesis import strategies as st

from app.settings.registry import (
    KEY_RELAY_DEFAULT_HOST,
    KEY_SRS_EXCLUDE_DOMAINS,
    REPORT_ADDRESS_KEYS,
    REPORT_RECIPIENT_LIST_KEYS,
    SettingDefinition,
    SettingType,
)

MAX_QUOTA = 2**50

labels = st.from_regex(r"[a-z0-9]([a-z0-9-]{0,8}[a-z0-9])?", fullmatch=True)
top_levels = st.from_regex(r"[a-z]{2,8}", fullmatch=True)
domains = st.builds(lambda parts, tld: ".".join([*parts, tld]), st.lists(labels, min_size=1, max_size=2), top_levels)
local_parts = st.from_regex(r"[a-z0-9._%+\-]{1,20}", fullmatch=True)
addresses = st.builds("{}@{}".format, local_parts, domains)
catch_alls = st.builds("@{}".format, domains)
alias_sources = st.one_of(addresses, catch_alls)
patterns = st.from_regex(r"\^[a-z]{1,6}\.\*@[a-z]{2,8}\\\.org\$", fullmatch=True)
target_lists = st.lists(addresses, min_size=0, max_size=4, unique=True)
report_local_parts = st.from_regex(r"[a-z0-9][a-z0-9._+\-]{0,19}", fullmatch=True)
report_addresses = st.builds("{}@{}".format, report_local_parts, domains)
report_recipients = st.lists(report_addresses, min_size=1, max_size=3, unique=True)
ports = st.integers(min_value=1, max_value=65535)
relay_hosts = st.builds(
    lambda host, bracketed, port: (f"[{host}]" if bracketed else host) + ("" if port is None else f":{port}"),
    domains,
    st.booleans(),
    st.one_of(st.none(), ports),
)

_PLACEHOLDER_STRATEGIES = {
    "address": addresses,
    "alias": alias_sources,
    "domain": domains,
    "pattern": patterns,
}


# Settings whose strings or lists have a format of their own; any other string is free text.
_STRING_STRATEGIES = {KEY_RELAY_DEFAULT_HOST: relay_hosts, **dict.fromkeys(REPORT_ADDRESS_KEYS, report_addresses)}
_LIST_STRATEGIES = {
    KEY_SRS_EXCLUDE_DOMAINS: st.lists(domains, min_size=1, max_size=3, unique=True),
    **dict.fromkeys(REPORT_RECIPIENT_LIST_KEYS, report_recipients),
}


def values_for(definition: SettingDefinition) -> st.SearchStrategy[object]:
    """Valid values of a setting definition."""
    match definition.type:
        case SettingType.BOOLEAN:
            return st.booleans()
        case SettingType.INTEGER:
            return st.integers(min_value=definition.minimum or 0, max_value=definition.maximum or MAX_QUOTA)
        case SettingType.ENUM:
            return st.sampled_from(definition.allowed_values or [])
        case SettingType.STRING:
            text = st.text(alphabet="abcdef0123456789$./", min_size=1, max_size=40)
            return _STRING_STRATEGIES.get(definition.key, text)
        case SettingType.STRING_LIST:
            return _LIST_STRATEGIES.get(definition.key, target_lists)


def keys_for(definition: SettingDefinition) -> st.SearchStrategy[str]:
    """Concrete Logical_Keys of a definition; templates get generated placeholder values."""
    if "<" not in definition.key:
        return st.just(definition.key)
    template = definition.key
    names = [name for name in _PLACEHOLDER_STRATEGIES if f"<{name}>" in template]
    (name,) = names
    return _PLACEHOLDER_STRATEGIES[name].map(lambda value: template.replace(f"<{name}>", value))
