#!/usr/bin/env python3
#
# tests/test_manager_without_dms.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The manager starts and stays reachable without a configured domain and without a healthy DMS (Requirement 52.21)."""

from __future__ import annotations

import base64
import time
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from app.adapters import registry
from app.adapters.registry import MANAGED_DIR_ENV
from app.adapters.version_declaration import (
    DIGEST_ENV,
    HOST_ENV,
    REVIEWED_RELEASES,
    VERSION_ENV,
    ProbeError,
    ProbeReadings,
)
from app.container import BACKUP_DIR_ENV, CONFIG_DIR_ENV, DATABASE_ENV, build_services_from_environment
from app.main import create_app
from app.provisioning.service import MARKER_FILE
from app.security.crypto import KEY_ENV as BACKUP_KEY_ENV
from app.security.crypto import MissingKeyError, load_keyring
from app.services.tiles import TileState
from app.startup import SECRETS_DIR_ENV, SESSION_KEY_ENV, SESSION_KEY_FILE_ENV, StartupError, load_session_key

if TYPE_CHECKING:
    from pathlib import Path

KEY = "k8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe"
BACKUP_KEY = base64.b64encode(b"b" * 32).decode("ascii")
READY_WITHIN_SECONDS = 2.0


def _environment(tmp_path: Path, **extra: str) -> dict[str, str]:
    managed = tmp_path / "managed"
    managed.mkdir(exist_ok=True)
    return {
        DATABASE_ENV: str(tmp_path / "manager.sqlite"),
        BACKUP_DIR_ENV: str(tmp_path / "backups"),
        BACKUP_KEY_ENV: BACKUP_KEY,
        SESSION_KEY_ENV: KEY,
        MANAGED_DIR_ENV: str(managed),
        **extra,
    }


def test_manager_is_reachable_with_no_domain_no_hostname_and_no_dms_declaration(tmp_path: Path) -> None:
    app = create_app(_environment(tmp_path))
    started = time.monotonic()
    with TestClient(app) as client:
        assert time.monotonic() - started < READY_WITHIN_SECONDS
        assert client.get("/health").status_code == HTTPStatus.OK
        detection = app.state.services.detector.current()
        assert not detection.writes_enabled
        assert not detection.version_confirmed
        assert app.state.services.adapter.simulated is False


def test_manager_without_a_managed_volume_never_reports_a_productive_dms(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    del environment[MANAGED_DIR_ENV]
    services = build_services_from_environment(environment)
    try:
        assert services.adapter.simulated
        assert services.dashboard.tile_states()["dms-status"].state is TileState.UNAVAILABLE
    finally:
        services.shutdown()


def test_manager_with_a_declared_but_not_started_dms_stays_up_and_names_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused() -> ProbeReadings:
        message = "connection refused"
        raise ProbeError(message)

    monkeypatch.setattr(registry, "NetworkBehaviourProbe", lambda _host: refused)
    environment = _environment(
        tmp_path, **{VERSION_ENV: "17.0.0", DIGEST_ENV: REVIEWED_RELEASES["17.0.0"], HOST_ENV: "dms.invalid"}
    )
    app = create_app(environment)
    with TestClient(app) as client:
        assert client.get("/health").status_code == HTTPStatus.OK
        deadline = time.monotonic() + 10
        while app.state.services.detector.last is None and time.monotonic() < deadline:
            time.sleep(0.05)
        detection = app.state.services.detector.current()
        assert not detection.writes_enabled
        assert not detection.version_confirmed
        assert detection.reason


def test_manager_with_an_unhealthy_dms_that_answers_wrongly_locks_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "NetworkBehaviourProbe", lambda _host: lambda: ProbeReadings("POP3", "size"))
    environment = _environment(
        tmp_path, **{VERSION_ENV: "17.0.0", DIGEST_ENV: REVIEWED_RELEASES["17.0.0"], HOST_ENV: "dms.invalid"}
    )
    services = build_services_from_environment(environment)
    try:
        services.start()
        detection = services.detector.detect()
        assert not detection.writes_enabled
        assert not services.adapter.simulated
    finally:
        services.shutdown()


def test_manager_whose_dms_bootstrap_failed_still_serves_the_health_endpoint(tmp_path: Path) -> None:
    # Application start must not depend on a valid provisioning marker in the DMS config root.
    config = tmp_path / "config"
    config.mkdir()
    marker = config / MARKER_FILE
    marker.write_text("{damaged")
    environment = _environment(tmp_path, **{CONFIG_DIR_ENV: str(config)})
    with TestClient(create_app(environment)) as client:
        assert client.get("/health").status_code == HTTPStatus.OK
    assert str(marker.parent) == environment[CONFIG_DIR_ENV]
    assert marker.read_text() == "{damaged"


def test_secrets_directory_supplies_both_keys_when_neither_variable_is_set(tmp_path: Path) -> None:
    (tmp_path / "session-key").write_text(KEY + "\n")
    (tmp_path / "backup-key").write_text(BACKUP_KEY + "\n")
    environment = {SECRETS_DIR_ENV: str(tmp_path)}
    assert load_session_key(environment) == KEY.encode()
    assert load_keyring(environment).active.key_id


def test_an_explicit_variable_wins_over_the_secrets_directory_without_ambiguity(tmp_path: Path) -> None:
    (tmp_path / "session-key").write_text("z" * 40 + "abcdefghij")
    (tmp_path / "backup-key").write_text(base64.b64encode(b"c" * 32).decode("ascii"))
    environment = {SECRETS_DIR_ENV: str(tmp_path), SESSION_KEY_ENV: KEY, BACKUP_KEY_ENV: BACKUP_KEY}
    assert load_session_key(environment) == KEY.encode()
    assert load_keyring(environment).active.key_id == load_keyring({BACKUP_KEY_ENV: BACKUP_KEY}).active.key_id


def test_a_secrets_directory_without_key_files_still_refuses_to_start(tmp_path: Path) -> None:
    environment = {SECRETS_DIR_ENV: str(tmp_path)}
    with pytest.raises(StartupError, match="cannot read the session key file"):
        load_session_key(environment)
    with pytest.raises(MissingKeyError):
        load_keyring(environment)


def test_an_explicit_file_variable_and_an_inline_key_stay_ambiguous_with_a_secrets_directory(tmp_path: Path) -> None:
    (tmp_path / "session-key").write_text(KEY)
    with pytest.raises(StartupError, match="only one"):
        load_session_key({SECRETS_DIR_ENV: str(tmp_path), SESSION_KEY_ENV: KEY, SESSION_KEY_FILE_ENV: "x"})
