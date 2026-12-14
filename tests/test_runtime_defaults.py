#!/usr/bin/env python3
#
# tests/test_runtime_defaults.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The internal locations default only in productive mode; the managed directory stays the explicit switch."""

from __future__ import annotations

from app import container
from app.adapters.v17.start_set import DMS_MANAGED_MOUNT
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.config.runtime_defaults import (
    CONFIG_DIR_ENV,
    MANAGED_DIR_ENV,
    PRODUCTIVE_DEFAULTS,
    TLS_DIR_ENV,
    with_internal_defaults,
)


def test_without_the_managed_directory_nothing_is_defaulted() -> None:
    environment = {"DMS_MANAGER_DATABASE": "db.sqlite3"}
    assert with_internal_defaults(environment) == environment


def test_a_productive_installation_gets_the_fixed_locations() -> None:
    resolved = with_internal_defaults({MANAGED_DIR_ENV: DMS_MANAGED_MOUNT})
    assert {name: resolved[name] for name in PRODUCTIVE_DEFAULTS} == dict(PRODUCTIVE_DEFAULTS)


def test_explicit_values_win_and_blank_values_are_defaulted() -> None:
    resolved = with_internal_defaults(
        {MANAGED_DIR_ENV: DMS_MANAGED_MOUNT, "DMS_MANAGER_DMS_HOST": "dms.internal", "DMS_MANAGER_DMS_TLS_DIR": " "}
    )
    assert resolved["DMS_MANAGER_DMS_HOST"] == "dms.internal"
    assert resolved["DMS_MANAGER_DMS_TLS_DIR"] == PRODUCTIVE_DEFAULTS["DMS_MANAGER_DMS_TLS_DIR"]


def test_the_container_and_the_defaults_name_the_same_variables() -> None:
    assert (container.MANAGED_DIR_ENV, container.CONFIG_DIR_ENV, container.TLS_DIR_ENV) == (
        MANAGED_DIR_ENV,
        CONFIG_DIR_ENV,
        TLS_DIR_ENV,
    )
    assert {CONFIG_DIR_ENV, TLS_DIR_ENV} <= PRODUCTIVE_DEFAULTS.keys()


def test_the_config_directory_is_explicit_blank_or_defaulted() -> None:
    productive = {MANAGED_DIR_ENV: DMS_MANAGED_MOUNT}
    assert with_internal_defaults({**productive, CONFIG_DIR_ENV: "/custom"})[CONFIG_DIR_ENV] == "/custom"
    assert with_internal_defaults({**productive, CONFIG_DIR_ENV: ""})[CONFIG_DIR_ENV] == SHIPPED_RELEASE.config_root
    assert with_internal_defaults(productive)[CONFIG_DIR_ENV] == SHIPPED_RELEASE.config_root
