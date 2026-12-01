#!/usr/bin/env python3
#
# app/web/forms.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Strict reading of confirmation checkboxes from submitted form values."""

from __future__ import annotations

_TRUE_VALUES = frozenset({"1", "true", "on"})
_FALSE_VALUES = frozenset({"", "0", "false", "off"})


def confirmation(values: dict[str, list[str]], name: str) -> bool:
    """True only for an explicit positive value; a missing or negative value is False, anything else is refused."""
    text = values.get(name, [""])[-1].strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    message = f"The value of {name} is not a valid confirmation."
    raise ValueError(message)
