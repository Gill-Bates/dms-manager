#!/usr/bin/env python3
#
# tests/adapters/test_imap_login.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""IMAP login verifier configuration: the port comes from the environment or is refused."""

from __future__ import annotations

import pytest

from app.adapters.imap_login import DEFAULT_PORT, HOST_ENV, PORT_ENV, config_from_environment
from app.startup import StartupError

HOST = "mailserver"


def _environ(port: str | None) -> dict[str, str]:
    environ = {HOST_ENV: HOST}
    if port is not None:
        environ[PORT_ENV] = port
    return environ


def test_the_port_variable_is_the_documented_one() -> None:
    assert PORT_ENV == "DMS_MANAGER_IMAP_PORT"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_or_blank_port_keeps_the_default(value: str | None) -> None:
    config = config_from_environment(_environ(value))
    assert config is not None
    assert config.port == DEFAULT_PORT


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("143", 143), ("65535", 65535), (" 993 ", 993)])
def test_a_valid_port_is_used_and_surrounding_whitespace_is_ignored(value: str, expected: int) -> None:
    config = config_from_environment(_environ(value))
    assert config is not None
    assert config.port == expected


@pytest.mark.parametrize("value", ["0", "65536", "abc", "99x", "-1", "9.93", "+993", "٩٩٣"])
def test_an_invalid_port_is_a_configuration_error_naming_the_variable(value: str) -> None:
    with pytest.raises(StartupError, match=PORT_ENV):
        config_from_environment(_environ(value))


def test_the_port_is_not_read_without_a_dms_host() -> None:
    assert config_from_environment({PORT_ENV: "abc"}) is None
