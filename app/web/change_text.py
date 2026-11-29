#!/usr/bin/env python3
#
# app/web/change_text.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One readable sentence per staged change, derived from its Logical_Key and values."""

from __future__ import annotations

from typing import Any

from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    template_value,
)

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB")
_BINARY = 1024


def format_bytes(size: int) -> str:
    """A byte count in the largest binary unit that keeps the value at or above one."""
    value = float(size)
    unit = 0
    while value >= _BINARY and unit < len(_UNITS) - 1:
        value /= _BINARY
        unit += 1
    return f"{value:.0f} {_UNITS[unit]}" if value == int(value) else f"{value:.1f} {_UNITS[unit]}"


def format_quota(size: int) -> str:
    return "unlimited" if size == 0 else format_bytes(size)


def _quota(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        return "the default"
    return format_quota(value)


def _alias(label: str, name: str, old_value: Any, new_value: Any) -> str:
    if not new_value:
        return f"Remove {label} {name}"
    return f"{'Change targets of' if old_value else 'Create'} {label} {name}"


def describe_change(key: str, old_value: Any = None, new_value: Any = None) -> str:
    """Describe a staged change in plain English; an unknown key falls back to the Logical_Key."""
    verb = "Create" if new_value else "Remove"
    text = f"Change {key}" if not isinstance(new_value, bool) else f"Turn {'on' if new_value else 'off'} {key}"
    if (name := template_value(KEY_DOMAIN_EXISTS, key)) is not None:
        text = f"{verb} domain {name}"
    elif (name := template_value(KEY_MAILBOX_EXISTS, key)) is not None:
        text = f"{verb} mailbox {name}"
    elif (name := template_value(KEY_MAILBOX_CREDENTIAL, key)) is not None:
        text = f"Change the password of {name}"
    elif (name := template_value(KEY_MAILBOX_QUOTA, key)) is not None:
        text = f"Set quota of {name} to {_quota(new_value)}"
    elif (name := template_value(KEY_ALIAS_TARGETS, key)) is not None:
        text = _alias("alias", name, old_value, new_value)
    elif (name := template_value(KEY_REGEX_ALIAS_TARGETS, key)) is not None:
        text = _alias("regex alias", name, old_value, new_value)
    return text
