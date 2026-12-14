#!/usr/bin/env python3
#
# tests/test_app_startup.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Start-up contract: session key requirement, health endpoint and locally served assets."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import stat
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import __main__ as entry_point
from app import main as main_module
from app.adapters import registry
from app.adapters.incompatible import IncompatibleDmsAdapter
from app.adapters.registry import MANAGED_DIR_ENV
from app.adapters.v17.adapter import DmsAdapterV17
from app.adapters.version_declaration import DIGEST_ENV, HOST_ENV, REVIEWED_RELEASES, VERSION_ENV, ProbeReadings
from app.auth.bootstrap import CREDENTIAL_FILE
from app.container import BACKUP_DIR_ENV, DATABASE_ENV, build_in_memory_services, build_services_from_environment
from app.main import _watched, create_app
from app.security.crypto import KEY_ENV as BACKUP_KEY_ENV
from app.services.backup_actions import BackupActions
from app.services.tiles import TileState
from app.startup import SESSION_KEY_ENV, SESSION_KEY_FILE_ENV, StartupError, parse_port

APP_DIR = Path(__file__).resolve().parents[1] / "app"
VENDOR_DIR = APP_DIR / "static" / "vendor"
KEY = "k8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe"
PRIVATE_CREDENTIAL_MODE = 0o600
READY_WITHIN_SECONDS = 2.0
_EXTERNAL_URL = re.compile(
    r"""(?:\bsrc|\baction|\bdata-[\w-]+|<link\b[^>]*?\bhref)\s*=\s*["']?\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//|@import\s+["']?(?:https?:)?//|srcset\s*=\s*["']?[^"'>]*(?:https?:)?//""",
    re.IGNORECASE,
)


def test_start_without_session_key_fails() -> None:
    with pytest.raises(StartupError, match=SESSION_KEY_ENV):
        create_app({})


def test_start_with_short_or_ambiguous_key_fails(tmp_path: Path) -> None:
    with pytest.raises(StartupError, match="at least"):
        create_app({SESSION_KEY_ENV: "short"})
    key_file = tmp_path / "key"
    key_file.write_text(KEY)
    with pytest.raises(StartupError, match="only one"):
        create_app({SESSION_KEY_ENV: KEY, SESSION_KEY_FILE_ENV: str(key_file)})


def test_start_with_missing_or_empty_key_file_fails(tmp_path: Path) -> None:
    with pytest.raises(StartupError, match="cannot read"):
        create_app({SESSION_KEY_FILE_ENV: str(tmp_path / "missing")})
    empty = tmp_path / "empty"
    empty.write_text("\n")
    with pytest.raises(StartupError, match="at least"):
        create_app({SESSION_KEY_FILE_ENV: str(empty)})


def test_inline_key_is_stripped_before_the_length_check() -> None:
    with pytest.raises(StartupError, match="no session signing key"):
        create_app({SESSION_KEY_ENV: " " * 40})
    with pytest.raises(StartupError, match="at least"):
        create_app({SESSION_KEY_ENV: " short" + " " * 40})
    assert create_app({SESSION_KEY_ENV: f"  {KEY}\n"}).state.session_key == KEY.encode()


def test_session_key_from_environment_or_secret_file(tmp_path: Path) -> None:
    assert create_app({SESSION_KEY_ENV: KEY}).state.session_key == KEY.encode()
    key_file = tmp_path / "key"
    key_file.write_text(KEY + "\n")
    assert create_app({SESSION_KEY_FILE_ENV: str(key_file)}).state.session_key == KEY.encode()


def test_health_answers_without_authentication_and_without_details() -> None:
    client = TestClient(create_app({SESSION_KEY_ENV: KEY}))
    response = client.get("/health")
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"status": "ok"}
    assert KEY not in response.text


def test_country_flags_are_served_from_the_bundled_package() -> None:
    response = TestClient(create_app({SESSION_KEY_ENV: KEY})).get("/static/country-flags/us.svg")
    assert response.status_code == HTTPStatus.OK
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in response.text


def test_static_files_revalidate_and_vendor_files_live_longer() -> None:
    client = TestClient(create_app({SESSION_KEY_ENV: KEY}))
    own = client.get("/static/js/theme.js")
    vendor = client.get("/static/vendor/htmx/htmx.min.js")
    flag = client.get("/static/country-flags/us.svg")
    assert own.headers["cache-control"] == "public, max-age=300, must-revalidate"
    assert vendor.headers["cache-control"] == "public, max-age=86400, must-revalidate"
    assert flag.headers["cache-control"] == "public, max-age=86400, must-revalidate"
    assert own.headers["etag"]
    revalidated = client.get("/static/js/theme.js", headers={"If-None-Match": own.headers["etag"]})
    assert revalidated.status_code == HTTPStatus.NOT_MODIFIED


class LifecycleFailureError(Exception):
    pass


@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("failing", ["start", "run_sampler", "run_drift"])
def test_shutdown_runs_when_the_start_or_a_background_task_fails(
    failing: str, owned: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = build_in_memory_services()
    stopped: list[str] = []

    def fail_start() -> None:
        raise LifecycleFailureError(failing)

    async def fail_task(_stop: object) -> None:
        raise LifecycleFailureError(failing)

    monkeypatch.setattr(services, failing, fail_start if failing == "start" else fail_task)
    monkeypatch.setattr(services, "shutdown", lambda: stopped.append("services") or True)
    monkeypatch.setattr(services.engine, "shutdown", lambda: stopped.append("engine") or True)
    app = create_app({SESSION_KEY_ENV: KEY}, services)
    app.state.owns_services = owned

    with pytest.raises(LifecycleFailureError, match=failing), TestClient(app):
        pass

    assert stopped == ["services" if owned else "engine"]


@pytest.mark.parametrize("start_fails", [False, True])
def test_lifespan_starts_the_geoip_download_once_and_closes_it(
    start_fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = build_in_memory_services()
    calls: list[str] = []
    if start_fails:

        def fail_start() -> None:
            raise LifecycleFailureError

        monkeypatch.setattr(services, "start", fail_start)
    app = create_app({SESSION_KEY_ENV: KEY}, services)
    monkeypatch.setattr(app.state.ip_enrichment, "start", lambda: calls.append("start"))
    monkeypatch.setattr(app.state.ip_enrichment, "close", lambda: calls.append("close"))
    if start_fails:
        with pytest.raises(LifecycleFailureError), TestClient(app):
            pass
        assert calls == ["close"]
    else:
        with TestClient(app):
            assert calls == ["start"]
        assert calls == ["start", "close"]


def test_engine_shutdown_runs_when_metric_finalization_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    services = build_in_memory_services()
    finalized: list[str] = []
    stopped: list[tuple[float, bool]] = []
    engine_shutdown = services.engine.shutdown

    def fail_finalization() -> None:
        finalized.append("metrics")
        message = "metric storage unavailable"
        raise OSError(message)

    def stop_engine(*, timeout: float, close_database: bool) -> bool:
        stopped.append((timeout, close_database))
        return engine_shutdown(timeout=timeout, close_database=close_database)

    monkeypatch.setattr(services, "metric_store", SimpleNamespace(finalize_shutdown=fail_finalization))
    monkeypatch.setattr(services.engine, "shutdown", stop_engine)

    with pytest.raises(OSError, match="metric storage unavailable"):
        services.shutdown(timeout=12.0)

    assert finalized == ["metrics"]
    assert stopped == [(12.0, True)]


def test_preset_data_paths_create_no_default_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv(entry_point.DATA_DIR_ENV, str(data_dir))
    monkeypatch.setenv(DATABASE_ENV, str(tmp_path / "manager.sqlite"))
    monkeypatch.setenv(BACKUP_DIR_ENV, str(tmp_path / "backups"))
    monkeypatch.setattr(entry_point, "build_application", lambda: None)
    monkeypatch.setattr(entry_point.uvicorn, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(entry_point.LineLog, "setup", lambda *_args, **_kwargs: None)
    entry_point.main()
    assert not data_dir.exists()


def test_services_from_environment_configures_backup_actions(tmp_path: Path) -> None:
    services = build_services_from_environment(
        {
            DATABASE_ENV: str(tmp_path / "manager.sqlite"),
            BACKUP_DIR_ENV: str(tmp_path / "backups"),
            BACKUP_KEY_ENV: base64.b64encode(b"b" * 32).decode("ascii"),
        }
    )
    try:
        assert isinstance(services.backup, BackupActions)
        assert services.backup.configured
    finally:
        services.shutdown()


def test_environment_services_reject_config_directory_without_managed_directory(tmp_path: Path) -> None:
    with pytest.raises(StartupError, match="DMS_MANAGER_DMS_MANAGED_DIR"):
        build_services_from_environment(
            {
                DATABASE_ENV: str(tmp_path / "manager.sqlite"),
                "DMS_MANAGER_DMS_CONFIG_DIR": str(tmp_path / "config"),
            }
        )


def test_persistent_start_creates_and_reprints_the_pending_admin_password(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    database_path = tmp_path / "manager.sqlite"
    credentials_path = tmp_path / CREDENTIAL_FILE
    environment = {
        DATABASE_ENV: str(database_path),
        BACKUP_DIR_ENV: str(tmp_path / "backups"),
        BACKUP_KEY_ENV: base64.b64encode(b"b" * 32).decode("ascii"),
    }
    services = build_services_from_environment(environment)
    try:
        services.start()
        initial_output = capsys.readouterr().out
        assert "Username: admin" in initial_output
        password_line = next(line for line in initial_output.splitlines() if "Password: " in line)
        password = password_line.split("Password: ", 1)[1]
        user = services.database.query_one("SELECT must_change_password FROM app_users WHERE name = 'admin'")
        assert user["must_change_password"] == 1
        assert stat.S_IMODE(credentials_path.stat().st_mode) == PRIVATE_CREDENTIAL_MODE
    finally:
        services.shutdown()

    restarted = build_services_from_environment(environment)
    try:
        restarted.start()
        assert capsys.readouterr().out.count(password) == 1
        assert restarted.database.query_one("SELECT COUNT(*) AS n FROM app_users")["n"] == 1
    finally:
        restarted.shutdown()


def test_in_memory_services_do_not_create_an_initial_administrator() -> None:
    services = build_in_memory_services()
    try:
        services.start()
        assert services.database.query_one("SELECT COUNT(*) AS n FROM app_users")["n"] == 0
    finally:
        services.shutdown()


def test_templates_and_stylesheets_reference_no_external_assets() -> None:
    static = [f for f in (APP_DIR / "static").rglob("*") if f.suffix in {".css", ".js"}]
    files = [*(APP_DIR / "templates").rglob("*.html"), *static]
    own = [f for f in files if VENDOR_DIR not in f.parents or f.suffix == ".css"]
    templates = [f for f in own if f.suffix == ".html"]
    assert templates, "no template found: the check would pass without looking at anything"
    offenders = [str(f.relative_to(APP_DIR)) for f in own if _EXTERNAL_URL.search(f.read_text(encoding="utf-8"))]
    assert offenders == []


def test_vendored_libraries_carry_version_license_and_intact_files() -> None:
    manifest = json.loads((VENDOR_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
    libraries = manifest["libraries"]
    assert {lib["directory"] for lib in libraries} >= {
        "bootstrap",
        "htmx",
        "chartjs",
        "gridstack",
        "material-icons",
        "ibm-plex-sans",
        "jetbrains-mono",
    }
    for lib in libraries:
        directory = VENDOR_DIR / lib["directory"]
        assert lib["version"]
        assert lib["license"]
        assert (directory / lib["license_file"]).is_file()
        for name, digest in lib["files"].items():
            assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest, f"{lib['directory']}/{name}"
        on_disk = {p.name for p in directory.iterdir() if p.is_file()}
        assert on_disk == set(lib["files"]), lib["directory"]


def test_vendored_assets_are_served_locally() -> None:
    client = TestClient(create_app({SESSION_KEY_ENV: KEY}))
    assert client.get("/static/vendor/htmx/htmx.min.js").status_code == HTTPStatus.OK
    assert client.get("/static/vendor/gridstack/gridstack-all.js").status_code == HTTPStatus.OK
    assert client.get("/static/vendor/gridstack/gridstack.min.css").status_code == HTTPStatus.OK
    flag = client.get("/static/country-flags/us.svg")
    assert flag.status_code == HTTPStatus.OK
    assert flag.headers["content-type"].startswith("image/svg+xml")


@pytest.mark.parametrize("weak", ["k" * 40, "ab" * 20, "012345678" * 5])
def test_a_long_key_with_too_little_variety_is_refused(weak: str) -> None:
    with pytest.raises(StartupError, match="distinct"):
        create_app({SESSION_KEY_ENV: weak})


def _real_environment(tmp_path: Path, **extra: str) -> dict[str, str]:
    managed = tmp_path / "managed"
    managed.mkdir()
    return {
        DATABASE_ENV: str(tmp_path / "manager.sqlite"),
        BACKUP_DIR_ENV: str(tmp_path / "backups"),
        BACKUP_KEY_ENV: base64.b64encode(b"b" * 32).decode("ascii"),
        MANAGED_DIR_ENV: str(managed),
        **extra,
    }


def test_without_a_managed_volume_the_adapter_stays_simulated(tmp_path: Path) -> None:
    environment = _real_environment(tmp_path)
    del environment[MANAGED_DIR_ENV]
    services = build_services_from_environment(environment)
    try:
        assert services.adapter.simulated
    finally:
        services.shutdown()


def test_a_managed_volume_without_a_declaration_uses_the_shipped_release_but_stays_locked_until_probed(
    tmp_path: Path,
) -> None:
    services = build_services_from_environment(_real_environment(tmp_path))
    try:
        services.start()
        detection = services.detector.detect()
        assert isinstance(services.adapter, DmsAdapterV17)
        assert not services.adapter.simulated
        assert not detection.writes_enabled
        assert not detection.version_confirmed
    finally:
        services.shutdown()


def test_a_released_version_with_a_foreign_image_digest_locks_writing_and_names_the_combination(
    tmp_path: Path,
) -> None:
    environment = {**_real_environment(tmp_path), VERSION_ENV: "17.0.0", DIGEST_ENV: "sha256:" + "ab" * 32}
    services = build_services_from_environment(environment)
    try:
        services.start()
        detection = services.detector.detect()
        assert not detection.writes_enabled
        assert not detection.version_confirmed
        assert "not a verified combination" in detection.reason
    finally:
        services.shutdown()


def test_an_unreleased_declared_release_starts_the_manager_with_no_adapter_and_writing_locked(tmp_path: Path) -> None:
    environment = {**_real_environment(tmp_path), VERSION_ENV: "18.0.0", DIGEST_ENV: "sha256:" + "ab" * 32}
    services = build_services_from_environment(environment)
    try:
        services.start()
        detection = services.detector.detect()
        assert isinstance(services.adapter, IncompatibleDmsAdapter)
        assert not detection.writes_enabled
        assert "18.0.0" in detection.reason
        assert services.quota_usage is None
    finally:
        services.shutdown()


def test_a_confirmed_declaration_releases_writing_and_marks_only_the_real_functions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = ProbeReadings("IMAP4rev1", "size,starttls,8bitmime")
    monkeypatch.setattr(registry, "NetworkBehaviourProbe", lambda _host: lambda: probe)
    environment = _real_environment(
        tmp_path,
        **{VERSION_ENV: "17.0.0", DIGEST_ENV: REVIEWED_RELEASES["17.0.0"], HOST_ENV: "dms.invalid"},
    )
    services = build_services_from_environment(environment)
    try:
        services.start()
        detection = services.detector.detect()
        assert detection.version == "17.0.0"
        assert detection.version_confirmed
        assert detection.writes_enabled
        tiles = services.dashboard.tile_states()
        assert tiles["mailboxes"].state is TileState.AVAILABLE
        assert tiles["dms-status"].state is TileState.AVAILABLE
        assert tiles["spam-rate"].state is TileState.UNAVAILABLE
        assert tiles["traffic-24h"].state is not TileState.AVAILABLE
        assert not any(tile.state is TileState.SIMULATED for tile in tiles.values())
    finally:
        services.shutdown()


def test_a_declaration_the_probes_contradict_locks_writing_and_names_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = ProbeReadings("POP3", "size")
    monkeypatch.setattr(registry, "NetworkBehaviourProbe", lambda _host: lambda: probe)
    environment = _real_environment(
        tmp_path,
        **{VERSION_ENV: "17.0.0", DIGEST_ENV: REVIEWED_RELEASES["17.0.0"], HOST_ENV: "dms.invalid"},
    )
    services = build_services_from_environment(environment)
    try:
        services.start()
        detection = services.detector.detect()
        assert not detection.writes_enabled
        assert "behavior probes" in detection.reason
    finally:
        services.shutdown()


def test_a_hanging_dms_host_does_not_delay_the_start_and_writing_unlocks_after_the_background_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    probe = ProbeReadings("IMAP4rev1", "size,starttls,8bitmime")

    def hanging() -> ProbeReadings:
        assert release.wait(timeout=30)
        return probe

    monkeypatch.setattr(registry, "NetworkBehaviourProbe", lambda _host: hanging)
    environment = _real_environment(
        tmp_path,
        **{
            VERSION_ENV: "17.0.0",
            DIGEST_ENV: REVIEWED_RELEASES["17.0.0"],
            HOST_ENV: "dms.invalid",
            SESSION_KEY_ENV: KEY,
        },
    )
    app = create_app(environment)
    monkeypatch.setattr(app.state.services, "setup_complete", lambda: True)
    started = time.monotonic()
    try:
        with TestClient(app) as client:
            assert time.monotonic() - started < READY_WITHIN_SECONDS
            assert client.get("/health").status_code == HTTPStatus.OK
            pending = app.state.services.detector.current()
            assert not pending.writes_enabled
            assert not pending.version_confirmed
            assert pending.reason == "Detection in progress"
            release.set()
            deadline = time.monotonic() + 10
            while app.state.services.detector.last is None and time.monotonic() < deadline:
                time.sleep(0.05)
            detection = app.state.services.detector.current()
            assert detection.version_confirmed
            assert detection.writes_enabled
    finally:
        release.set()


def test_no_background_read_starts_before_the_setup_gate_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    async def record(*_args: object) -> None:
        started.append("run")

    app = _crashing_app(monkeypatch, "run_detection", record)
    for name in ("run_sampler", "run_drift", "run_live_watch"):
        monkeypatch.setattr(app.state.services, name, record)
    gate = {"open": False}
    monkeypatch.setattr(app.state.services, "setup_complete", lambda: gate["open"])
    with TestClient(app):
        time.sleep(0.2)
        assert started == []
        gate["open"] = True
        assert _wait_for(lambda: len(started) == len(("run_detection", "run_sampler", "run_drift", "run_live_watch")))


def test_a_key_file_that_is_not_utf8_text_is_a_startup_error(tmp_path: Path) -> None:
    key_file = tmp_path / "key"
    key_file.write_bytes(b"\xff\xfe" + b"k" * 40)
    with pytest.raises(StartupError, match="not valid UTF-8"):
        create_app({SESSION_KEY_FILE_ENV: str(key_file)})


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_database_setting_is_refused_instead_of_starting_without_the_management_api(blank: str) -> None:
    with pytest.raises(StartupError, match=DATABASE_ENV):
        create_app({SESSION_KEY_ENV: KEY, DATABASE_ENV: blank})


def test_an_absent_database_setting_still_starts_the_reduced_application() -> None:
    assert create_app({SESSION_KEY_ENV: KEY}).state.services is None


def test_the_productive_database_setting_rejects_an_in_memory_database() -> None:
    with pytest.raises(StartupError, match="persistent database file"):
        build_services_from_environment({DATABASE_ENV: ":memory:"})


def test_the_explicit_in_memory_service_factory_remains_available() -> None:
    services = build_in_memory_services()
    try:
        assert services.database.path == ":memory:"
    finally:
        services.shutdown()


def test_the_environment_the_app_was_created_with_is_kept_on_the_app() -> None:
    environment = {SESSION_KEY_ENV: KEY}
    assert create_app(environment, build_in_memory_services()).state.environ is environment


@pytest.mark.parametrize("port", ["abc", "0", "65536", "-25", "2.5"])
def test_an_invalid_smtp_port_is_a_startup_error(tmp_path: Path, port: str) -> None:
    environment = _real_environment(
        tmp_path,
        DMS_MANAGER_DMS_CONFIG_DIR=str(tmp_path / "config"),
        DMS_MANAGER_DMS_HOST="mail.invalid",
        DMS_MANAGER_SMTP_PORT=port,
    )
    with pytest.raises(StartupError, match="DMS_MANAGER_SMTP_PORT"):
        build_services_from_environment(environment)


def _crashing_app(monkeypatch: pytest.MonkeyPatch, task: str, body: object) -> FastAPI:
    services = build_in_memory_services()
    monkeypatch.setattr(services, task, body)
    monkeypatch.setattr(services, "shutdown", lambda: True)
    monkeypatch.setattr(services.engine, "shutdown", lambda: True)
    return create_app({SESSION_KEY_ENV: KEY}, services)


def _wait_for(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + READY_WITHIN_SECONDS
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


@pytest.mark.parametrize("task", ["run_sampler", "run_drift", "run_detection"])
def test_a_crashed_background_task_is_logged_while_the_app_keeps_serving(
    task: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def crash(*_args: object) -> None:
        raise LifecycleFailureError(task)

    app = _crashing_app(monkeypatch, task, crash)
    with (
        caplog.at_level(logging.ERROR, logger="app.main"),
        pytest.raises(LifecycleFailureError),
        TestClient(app) as client,
    ):
        assert _wait_for(lambda: any("stopped" in record.getMessage() for record in caplog.records))
        assert client.get("/health").status_code == HTTPStatus.OK
    crashed = [record for record in caplog.records if "stopped" in record.getMessage()]
    assert len(crashed) == 1
    assert crashed[0].exc_info is not None
    assert isinstance(crashed[0].exc_info[1], LifecycleFailureError)


def test_a_background_task_that_ends_normally_logs_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    finished: list[str] = []

    async def done(*_args: object) -> None:
        finished.append("detection")

    app = _crashing_app(monkeypatch, "run_detection", done)
    with caplog.at_level(logging.DEBUG, logger="app.main"), TestClient(app):
        assert _wait_for(lambda: bool(finished))
    assert not caplog.records


def test_a_cancelled_background_task_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        task = _watched(asyncio.create_task(asyncio.sleep(60)))
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    with caplog.at_level(logging.DEBUG, logger="app.main"):
        asyncio.run(scenario())
    assert not caplog.records


def test_shutdown_waits_for_a_capability_detection_that_is_still_running(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    started = threading.Event()

    async def slow_detection() -> None:
        started.set()
        await asyncio.sleep(0.2)
        events.append("detection finished")

    app = _crashing_app(monkeypatch, "run_detection", slow_detection)
    monkeypatch.setattr(app.state.services, "shutdown", lambda: events.append("services shut down") or True)
    monkeypatch.setattr(app.state.services.engine, "shutdown", lambda: events.append("services shut down") or True)
    with TestClient(app):
        assert started.wait(READY_WITHIN_SECONDS)
    assert events == ["detection finished", "services shut down"]


@pytest.mark.parametrize("text", ["9" * 5000, "65536", "0", "0" * 5000, "٢٥", ""])
def test_parse_port_rejects_out_of_range_text_with_startup_error(text):
    with pytest.raises(StartupError, match="must be a port number"):
        parse_port("PORT", text)


@pytest.mark.parametrize(("text", "port"), [("25", 25), ("0025", 25), ("0" * 5000 + "25", 25), ("65535", 65535)])
def test_parse_port_ignores_leading_zeros_of_any_length(text: str, port: int) -> None:
    assert parse_port("PORT", text) == port


@pytest.mark.parametrize("failing", ["event_bus", "ip_enrichment"])
def test_a_failing_release_still_ends_the_tasks_and_shuts_the_services_down(
    failing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    started = threading.Event()

    async def sampler(stop: asyncio.Event) -> None:
        started.set()
        await stop.wait()
        events.append("sampler ended")

    def fail_close() -> None:
        raise LifecycleFailureError(failing)

    app = _crashing_app(monkeypatch, "run_sampler", sampler)
    monkeypatch.setattr(app.state.services, "shutdown", lambda: events.append("services shut down") or True)
    monkeypatch.setattr(app.state.services.engine, "shutdown", lambda: events.append("services shut down") or True)
    monkeypatch.setattr(getattr(app.state, failing), "close", fail_close)
    app.state.owns_services = True
    with pytest.raises(LifecycleFailureError, match=failing), TestClient(app):
        assert started.wait(READY_WITHIN_SECONDS)
    assert events == ["sampler ended", "services shut down"]


def test_lifespan_runs_the_dms_start_hook_after_the_services_started(monkeypatch: pytest.MonkeyPatch) -> None:
    services = build_in_memory_services()
    calls: list[str] = []
    monkeypatch.setattr(services, "start", lambda: calls.append("services"))
    monkeypatch.setattr(main_module, "run_start_hook", lambda: calls.append("hook"))
    with TestClient(create_app({SESSION_KEY_ENV: KEY}, services)):
        assert calls == ["services", "hook"]
