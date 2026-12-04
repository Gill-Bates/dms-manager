#!/usr/bin/env python3
#
# app/web/change_text.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One readable sentence per staged change, derived from its Logical_Key and values."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.services.staging import ChangeItemKind
from app.settings.registry import (
    KEY_ALIAS_TARGETS,
    KEY_DOMAIN_EXISTS,
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    KEY_REGEX_ALIAS_TARGETS,
    template_value,
)
from app.web.setting_labels import service_name, setting_label

if TYPE_CHECKING:
    from app.services.staging import ChangeItemView

RESET_TEXT = "DMS default"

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


def describe_change(key: str, old_value: Any = None, new_value: Any = None, *, reset: bool = False) -> str:
    """Describe a staged change in plain English; an unlabelled setting gets a neutral text, never its Logical_Key."""
    if reset:
        return f"Reset {setting_label(key) or 'an advanced setting'} to the DMS default"
    verb = "Create" if new_value else "Remove"
    subject = setting_label(key)
    if subject is None:
        text = "Change an advanced setting"
    elif not isinstance(new_value, bool):
        text = f"Change {subject}"
    else:
        text = f"Turn {'on' if new_value else 'off'} {subject}"
    if (service := service_name(key)) is not None and isinstance(new_value, bool):
        text = f"{'Enable' if new_value else 'Disable'} {service}"
    elif (name := template_value(KEY_DOMAIN_EXISTS, key)) is not None:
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


@dataclass(frozen=True)
class Line:
    """One affected value of an operation: what it is, what it was and what it becomes."""

    label: str
    before: str
    after: str


@dataclass(frozen=True)
class Operation:
    """The staged items that one administrator action produced, shown and removed as one change."""

    token: str
    title: str
    detail: str
    lines: tuple[Line, ...]
    items: tuple[ChangeItemView, ...]
    technical_key: str = ""


def _classify(key: str) -> tuple[str, str, str]:
    """The kind of object, its name and which aspect of it the Logical_Key stores."""
    for template, kind, aspect in (
        (KEY_DOMAIN_EXISTS, "domain", "exists"),
        (KEY_MAILBOX_EXISTS, "mailbox", "exists"),
        (KEY_MAILBOX_CREDENTIAL, "mailbox", "password"),
        (KEY_MAILBOX_QUOTA, "mailbox", "quota"),
        (KEY_ALIAS_TARGETS, "alias", "targets"),
        (KEY_REGEX_ALIAS_TARGETS, "regex-alias", "targets"),
    ):
        if (name := template_value(template, key)) is not None:
            return kind, name, aspect
    return "setting", key, "value"


def format_value(key: str, value: Any) -> str:
    """A stored value as the person who staged it would say it; a missing value is never shown as empty or zero."""
    aspect = _classify(key)[2]
    if aspect == "exists":
        return "Exists" if value else "Does not exist"
    if aspect == "quota":
        return "Default" if value is None else _quota(value)
    if isinstance(value, bool):
        return "On" if value else "Off"
    if value is None:
        return "Unknown"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(entry) for entry in value) or "None"
    return str(value)


def subject_title(key: str) -> str:
    """The object a Logical_Key belongs to in plain words, for lists that name a value without a change."""
    kind, name, aspect = _classify(key)
    if kind == "setting":
        return setting_label(key) or "An advanced setting"
    if aspect == "password":
        return f"Password of {name}"
    if aspect == "quota":
        return f"Quota of {name}"
    return f"{kind.replace('-', ' ').capitalize()} {name}"


def _label(kind: str, aspect: str, *, postmaster: bool) -> str:
    if aspect == "exists":
        return "Postmaster mailbox" if postmaster else kind.capitalize()
    label = {"password": "Password", "quota": "Quota", "targets": "Forwards to"}.get(aspect, "Value")
    return f"Postmaster {label.lower()}" if postmaster else label


def _line(item: ChangeItemView, *, postmaster: bool) -> Line:
    kind, _, aspect = _classify(item.logical_key)
    label = _label(kind, aspect, postmaster=postmaster and kind == "mailbox")
    if item.sensitive:
        return Line(label, "Not shown", "New password set")
    if item.kind is ChangeItemKind.RESET:
        return Line(label, format_value(item.logical_key, item.old_value), RESET_TEXT)
    return Line(label, format_value(item.logical_key, item.old_value), format_value(item.logical_key, item.new_value))


def _mailbox_title(name: str, items: Sequence[ChangeItemView]) -> str:
    by_aspect = {_classify(item.logical_key)[2]: item for item in items}
    exists = by_aspect.get("exists")
    if exists is not None:
        verb = "Create" if exists.new_value else "Remove"
        extras = [text for aspect, text in (("password", "password"), ("quota", "quota")) if aspect in by_aspect]
        return f"{verb} mailbox {name}" + (f" with {' and '.join(extras)}" if extras and exists.new_value else "")
    if "password" in by_aspect and "quota" in by_aspect:
        return f"Change the password and the quota of {name}"
    first = items[0]
    reset = first.kind is ChangeItemKind.RESET
    return describe_change(first.logical_key, first.old_value, first.new_value, reset=reset)


def group_changes(items: Sequence[ChangeItemView], descriptions: Mapping[str, str] | None = None) -> list[Operation]:
    """Group staged items into business operations: a mailbox with its password and quota is one change, and a new
    domain carries its postmaster mailbox. The grouping is computed on the server from the stored items only.
    """
    classified = [(item, *_classify(item.logical_key)) for item in items]
    created = {
        name for item, kind, name, aspect in classified if (kind, aspect) == ("domain", "exists") and item.new_value
    }
    folded = {
        name: f"domain:{name.split('@', 1)[1]}"
        for item, kind, name, aspect in classified
        if (kind, aspect) == ("mailbox", "exists") and item.new_value is True and name.startswith("postmaster@")
        if name.split("@", 1)[1] in created
    }
    grouped: dict[str, list[ChangeItemView]] = {}
    for item, kind, name, _ in classified:
        token = folded.get(name, f"{kind}:{name}") if kind == "mailbox" else f"{kind}:{name}"
        grouped.setdefault(token, []).append(item)
    return [_operation(token, members, descriptions or {}) for token, members in grouped.items()]


def _operation(token: str, members: list[ChangeItemView], descriptions: Mapping[str, str]) -> Operation:
    kind, name = token.split(":", 1)
    folded = kind == "domain" and any(_classify(item.logical_key)[0] == "mailbox" for item in members)
    lines = tuple(_line(item, postmaster=folded and _classify(item.logical_key)[0] == "mailbox") for item in members)
    if kind == "mailbox":
        title = _mailbox_title(name, members)
    else:
        domain = next(item for item in members if _classify(item.logical_key)[0] == kind)
        title = describe_change(
            domain.logical_key, domain.old_value, domain.new_value, reset=domain.kind is ChangeItemKind.RESET
        )
        if folded:
            title += " with its postmaster mailbox"
    detail = descriptions.get(members[0].logical_key, "") if kind == "setting" else ""
    technical = name if kind == "setting" and setting_label(name) is None else ""
    return Operation(token, title, detail, lines, tuple(members), technical)


EDIT_PAGES = (
    ("domain", "/ui/domains"),
    ("mailbox", "/ui/mailboxes"),
    ("alias", "/ui/aliases"),
    ("regex-alias", "/ui/aliases"),
)


def edit_url(operation: Operation) -> str | None:
    """The page where the staged value is edited, or None where only removing it makes sense."""
    kind = operation.token.split(":", 1)[0]
    for known, url in EDIT_PAGES:
        if kind == known:
            return url
    return "/ui/antispam" if operation.items[0].logical_key.startswith("spam.") else None
