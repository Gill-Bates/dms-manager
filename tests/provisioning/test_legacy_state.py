#!/usr/bin/env python3
#
# tests/provisioning/test_legacy_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Leftovers of the former two-phase setup are reported with cause, path and recovery, and never touched."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.provisioning.legacy import LEGACY_CREDENTIALS_FILE, LEGACY_START_FILE, detect_legacy_state
from app.services.readiness import ReadinessFacts, assess
from app.startup import warn_about_legacy_state


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    managed, secrets = tmp_path / "managed", tmp_path / "secrets"
    managed.mkdir()
    secrets.mkdir()
    return {"DMS_MANAGER_DMS_MANAGED_DIR": str(managed), "DMS_MANAGER_SECRETS_DIR": str(secrets)}


def test_a_clean_installation_reports_nothing(environment: dict[str, str]) -> None:
    assert detect_legacy_state(environment) == ()


def test_an_old_start_file_and_credentials_file_are_named_with_path_and_recovery(
    environment: dict[str, str],
) -> None:
    start = Path(environment["DMS_MANAGER_DMS_MANAGED_DIR"], LEGACY_START_FILE)
    credentials = Path(environment["DMS_MANAGER_SECRETS_DIR"], LEGACY_CREDENTIALS_FILE)
    start.write_text("OVERRIDE_HOSTNAME=mail.example.org\n", encoding="utf-8")
    credentials.write_text("secret\n", encoding="utf-8")
    start_finding, credentials_finding = detect_legacy_state(environment)
    assert start_finding.path == str(start)
    assert "rm mailserver/managed/dms.env" in start_finding.recovery
    assert "docker compose --profile dms down" in start_finding.recovery
    assert credentials_finding.path == str(credentials)
    assert "rm manager/secrets/.bootstrap-mailbox-credentials" in credentials_finding.recovery
    assert start.exists()
    assert credentials.exists()


def test_a_dangling_link_still_counts(environment: dict[str, str]) -> None:
    Path(environment["DMS_MANAGER_DMS_MANAGED_DIR"], LEGACY_START_FILE).symlink_to("/nonexistent")
    assert len(detect_legacy_state(environment)) == 1


def test_the_start_logs_a_warning_per_finding(environment: dict[str, str], caplog: pytest.LogCaptureFixture) -> None:
    Path(environment["DMS_MANAGER_DMS_MANAGED_DIR"], LEGACY_START_FILE).write_text("x\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="app.startup"):
        warn_about_legacy_state(environment)
    assert "mailserver/managed/dms.env" in caplog.text


def test_the_readiness_banner_shows_the_recovery_step(environment: dict[str, str]) -> None:
    Path(environment["DMS_MANAGER_DMS_MANAGED_DIR"], LEGACY_START_FILE).write_text("x\n", encoding="utf-8")
    facts = ReadinessFacts(legacy=detect_legacy_state(environment))
    assert assess(facts).legacy == facts.legacy
