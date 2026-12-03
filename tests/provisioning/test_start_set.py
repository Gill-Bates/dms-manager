#!/usr/bin/env python3
#
# tests/provisioning/test_start_set.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The start set DMS needs before the GUI exists comes from the versioned adapter."""

from __future__ import annotations

import pytest

from app.adapters.registry import start_settings_for
from app.adapters.simulated import STARTING_PROPOSAL_ENV
from app.adapters.v17.start_set import parse_start_set, render_start_set, render_value_files, v17_start_settings

DOMAIN = "mail-test.org"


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
