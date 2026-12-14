#!/usr/bin/env python3
#
# tests/layout/browser/server.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Test server of the Playwright suite: the prototype plus a loopback control port for external changes.
The control port is test infrastructure, not part of the application. It changes the simulated adapter the way
an external writer would, so the drift view has something to show.
"""

from __future__ import annotations

import atexit
import base64
import copy
import itertools
import json
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import uvicorn
from fastapi import FastAPI

import app.container as container_module
from app import __version__
from app.adapters.base import Availability, DmsAdapter, OperationCall, OperationResult
from app.adapters.contract import OperationStatus
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17.definitions import SERVICE_ENV, SERVICE_NAMES
from app.audit.service import AuditLog
from app.db.sqlite.repositories import AuditEvent
from app.middleware.rate_limit import RateLimitMiddleware
from app.middleware.route_limit import reset_route_limits
from app.prototype import Prototype, build_prototype
from app.runtime.startup_phase import STARTUP
from app.schemas.capabilities import Capability
from app.security.crypto import EncryptionKey, KeyRing
from app.services.actual_snapshot import ActualSnapshotStore
from app.services.backup import BackupConfig, BackupService
from app.services.backup_actions import BackupActions
from app.services.diagnostics import DnsReport
from app.services.dkim_keygen import generate_staged_key
from app.services.dms_views import LOG_CATEGORIES
from app.services.dns_status import DNS_CACHE
from app.services.drift import TRIGGER_VIEW
from app.services.ports import Actor
from app.services.quota_demo import DemoQuotaUsage
from app.services.quota_usage import MailboxQuotaUsage, QuotaUsageSnapshot
from app.services.readiness import DmsConnection, ReadinessFacts, connection

LOOPBACK = "127.0.0.1"
PARTIAL_SOURCES = (
    Capability.SERVICE_STATUS,
    Capability.MAIL_QUEUE_READ,
    Capability.SPAM_STATISTICS,
    Capability.LOG_ACCESS,
)
SOURCE_MODES = {
    "partial",
    "normal",
    "healthy",
    "core-partial",
    "core-failed",
    "rspamd-failed",
    "stale",
    "profile-gaps",
    "many-affected",
}
STALE_AFTER = timedelta(minutes=10)
# Services that differ from "every check succeeded" per mode; profile-gaps leaves only core and Rspamd checked.
SERVICE_OVERRIDES = {
    "core-partial": {"imap": "unknown"},
    "core-failed": {"submission": "inactive"},
    "rspamd-failed": {"rspamd": "inactive"},
    "profile-gaps": dict.fromkeys(set(SERVICE_NAMES) - {"smtp", "submission", "imap", "rspamd"}, "unknown"),
    "many-affected": dict.fromkeys(set(SERVICE_NAMES) - {"smtp", "submission", "imap", "rspamd"}, "inactive"),
}
# Facts that make the real derivation answer each hooked connection state; "connected" is the unhooked default.
CONNECTION_FACTS: dict[str, dict[str, Any]] = {
    "not-connected": {"dms_reachable": False, "version_confirmed": True},
    "version-unconfirmed": {"version_confirmed": False, "version_lock": "unconfirmed"},
    "checking": {"version_confirmed": False, "version_lock": "checking"},
    "no-adapter": {"adapter_selected": False},
    "reading": {"adapter_selected": True, "version_confirmed": True, "dms_pending": True, "executor_busy": True},
}
LOG_STYLES = {"events", "ipv6", "long-title"}
LONG_TITLE_USER = "a-very-long-mailbox-local-part-" + "x" * 48


def event_log_line(number: int, variant: str = "events") -> str:
    """One Dovecot line per index: a successful login, a failed authentication or a probe, each with a unique user.
    ``ipv6`` replaces the client address by an IPv6 one, ``long-title`` the user by a very long address.
    """
    stamp = (datetime(2026, 12, 2, 18, 0, 0, tzinfo=UTC) + timedelta(seconds=number)).isoformat(timespec="microseconds")
    head = f"{stamp} 9ca7caa6420a dovecot: imap-login:"
    user = f"user{number}@example.org"
    address = f"192.0.2.{number % 250}"
    if variant == "ipv6":
        address = f"2001:db8::{number % 250 + 1:x}"
    elif variant == "long-title":
        user = f"{LONG_TITLE_USER}{number}@example.org"
    if number % 3 == 0:
        return f"{head} Login: user=<{user}>, method=PLAIN, rip={address}"
    if number % 3 == 1:
        return (
            f"{head} Disconnected: Connection closed (auth failed, 1 attempts in 2 secs): user=<{user}>, rip={address}"
        )
    return f"{head} Login aborted: Logged out (no auth attempts in 0 secs): user=<{user}>, rip={address}"


def log_lines(category: str, count: int, style: str | None) -> list[str]:
    """Plain numbered lines, or Dovecot events for the styles of ``LOG_STYLES``."""
    if style in LOG_STYLES:
        return [event_log_line(number, style) for number in range(count)]
    return [f"{category} line {number} from 192.0.2.{number % 250}" for number in range(count)]


def apply_service_mode(adapter: SimulatedDmsAdapter, mode: str) -> None:
    """Sets the simulated service world of one source mode; every check succeeds unless the mode says otherwise."""
    if mode in {"partial", "normal"}:
        return
    operational = dict.fromkeys(SERVICE_NAMES, "active")
    operational.update(SERVICE_OVERRIDES.get(mode, {}))
    adapter.state.operational = operational
    if mode == "many-affected":
        # Every optional service is enabled, so the failed ones count as affected instead of disabled.
        adapter.state.running_env = {**adapter.state.running_env, **dict.fromkeys(SERVICE_ENV.values(), "1")}
    if mode == "stale":
        adapter.state.service_checked_at = datetime.now(UTC) - STALE_AFTER
    # A service the profile disables does not run in the simulation either.
    for name, variable in SERVICE_ENV.items():
        if adapter.state.running_env.get(variable) == "0" and adapter.state.operational[name] == "active":
            adapter.state.operational[name] = "inactive"


PORT_ENV = "DMS_MANAGER_PORT"
INVENTORY_READS = {"list-mailboxes", "list-aliases"}
CONTROL_PORT_ENV = "DMS_MANAGER_E2E_CONTROL_PORT"
GATED_OPERATION = "write-start-settings"
GATE_TIMEOUT_SECONDS = 30
MAX_LOG_LINES = 10_000


def parse_log_count(raw: str | None) -> int | None:
    """Line count of a seeded log; None outside 0..MAX_LOG_LINES so a typo cannot exhaust memory."""
    if raw is None or not raw.isascii() or not raw.isdigit():
        return None
    count = int(raw)
    return count if count <= MAX_LOG_LINES else None


class HeldQuotaUsage:
    """Demo quota rows stay pending until the event is set; afterwards read() returns the regular demo snapshot."""

    def __init__(self, released: threading.Event) -> None:
        self._released = released

    def read(self) -> QuotaUsageSnapshot:
        demo = DemoQuotaUsage().read()
        if self._released.is_set():
            return demo
        rows = tuple(MailboxQuotaUsage(box.address, None, None, "pending") for box in demo.mailboxes)
        return QuotaUsageSnapshot(demo.observed_at, rows, available=True, reason=None, pending=True)


class KibQuotaUsage:
    """Quota rows that stay below one MiB, so the usage is shown in KiB."""

    _ROWS = (
        ("anna@example.org", 900 * 1024, 1024 * 1024, "ok"),
        ("bernd@example.org", 512 * 1024, 1024 * 1024, "ok"),
        ("carla@example.net", 64 * 1024, 512 * 1024, "ok"),
        ("erika@example.net", 8 * 1024, None, "unlimited"),
    )

    def read(self) -> QuotaUsageSnapshot:
        rows = tuple(MailboxQuotaUsage(address, used, limit, state) for address, used, limit, state in self._ROWS)
        return QuotaUsageSnapshot(datetime.now(UTC), rows, available=True, reason=None)


# The unpatched callables, kept the first time a hook set is built.
_ORIGINALS: dict[str, Any] = {}


class ControlHooks:
    """Hooks of the control port that change what the application observes, each undone by ``reset``."""

    def __init__(self, prototype: Prototype) -> None:
        self._services = prototype.services
        self._connection: str | None = None
        # A second instance rebinds the same patches instead of stacking wrappers over the first one's.
        self._original_observe = _ORIGINALS.setdefault("observe", container_module.observe_connection)
        self._dkim_dirs = tempfile.TemporaryDirectory(prefix="dms-e2e-dkim-")
        atexit.register(self._dkim_dirs.cleanup)
        self._original_dkim_dirs = (self._services.dkim_managed_dir, self._services.dkim_config_dir)
        self._stored_domains: set[str] = set()
        self._hidden_domains: set[str] = set()
        # Services and the staging service look the name up at call time, so one patch covers every caller.
        container_module.observe_connection = self._observe
        self._hide_cleared_dns()

    def _observe(
        self, adapter: DmsAdapter, snapshot: ActualSnapshotStore, *, setup_offered: bool | None = None
    ) -> DmsConnection:
        if self._connection is None:
            return self._original_observe(adapter, snapshot, setup_offered=setup_offered)
        return connection(ReadinessFacts(setup_offered=setup_offered, **CONNECTION_FACTS[self._connection]))

    def _hide_cleared_dns(self) -> None:
        """The shared DNS cache has no clear; a reset hides every domain stored so far until it is stored again."""
        store, get = _ORIGINALS.setdefault("dns", (DNS_CACHE.store, DNS_CACHE.get))

        def hooked_store(report: DnsReport, *, started_at: float | None = None) -> None:
            self._stored_domains.add(report.domain)
            self._hidden_domains.discard(report.domain)
            store(report, started_at=started_at)

        vars(DNS_CACHE)["store"] = hooked_store
        vars(DNS_CACHE)["get"] = lambda domain: None if domain in self._hidden_domains else get(domain)

    def reset(self) -> None:
        self._connection = None
        self._services.dashboard.use_quota_usage(DemoQuotaUsage())
        self._set_pending("off", "off")
        self._clear_dkim()
        vars(self._services.drift).pop("is_initialized", None)
        self._hidden_domains |= self._stored_domains

    def answer(self, path: str, query: dict[str, str]) -> dict[str, object] | None:
        """The answer of a hook request, or None when ``path`` and ``query`` name no hook."""
        state = query.get("state")
        if path == "/external/connection" and (state in CONNECTION_FACTS or state == "connected"):
            self._connection = None if state == "connected" else state
            return {"connection": state}
        if path == "/external/dkim" and query.get("mode") in {"prepared", "none"}:
            self._clear_dkim()
            if query["mode"] == "prepared":
                self._prepare_dkim(query["domain"], query.get("selector", "mail"))
            return {"dkim": query["mode"]}
        if path == "/external/starting-point" and query.get("mode") in {"missing", "saved"}:
            drift = vars(self._services.drift)
            if query["mode"] == "missing":
                drift["is_initialized"] = lambda: False
            else:
                drift.pop("is_initialized", None)
            return {"starting_point": query["mode"]}
        flags = {query.get("drift", "on"), query.get("chart", "on")}
        if path == "/external/pending" and flags <= {"on", "off"}:
            self._set_pending(query.get("drift"), query.get("chart"))
            return {"pending": query}
        return None

    def _set_pending(self, drift: str | None, chart: str | None) -> None:
        dashboard, timeseries = self._services.dashboard, self._services.timeseries

        def pending_chart(actor: Actor, metric: str, range_: str = "24h") -> dict[str, Any]:
            answer = type(timeseries).query(timeseries, actor, metric, range_)
            empty = {"value": None, "gap": True, "mixed": False, "partial": None}
            return {**answer, "pending": True, "points": [{**point, **empty} for point in answer["points"]]}

        for flag, target, name, hook in (
            (drift, dashboard, "first_drift_check_pending", lambda: True),
            (drift, dashboard, "_drift_value", lambda: {"checked": False}),
            (chart, timeseries, "query", pending_chart),
        ):
            if flag == "on":
                vars(target)[name] = hook
            elif flag == "off":
                vars(target).pop(name, None)

    def _clear_dkim(self) -> None:
        self._services.dkim_managed_dir, self._services.dkim_config_dir = self._original_dkim_dirs
        for entry in Path(self._dkim_dirs.name).iterdir():
            shutil.rmtree(entry, ignore_errors=True)

    def _prepare_dkim(self, domain: str, selector: str) -> None:
        root = Path(self._dkim_dirs.name)
        managed, config = root / "managed", root / "config"
        managed.mkdir(mode=0o700, exist_ok=True)
        config.mkdir(exist_ok=True)
        generate_staged_key(managed, config, domain, selector, managed_domains=[domain])
        self._services.dkim_managed_dir, self._services.dkim_config_dir = managed, config


def reset_rate_limits(app: FastAPI) -> None:
    """Forget every request budget of the server: the per-group windows of the middleware and the per-route ones."""
    reset_route_limits(app)
    layer = app.middleware_stack
    while layer is not None:
        if isinstance(layer, RateLimitMiddleware):
            # The middleware offers no reset; its windows are the only state a test must not inherit.
            vars(vars(layer)["_limiter"])["_hits"].clear()
            return
        inner = vars(layer)
        layer = inner.get("app") or inner.get("_app")


@dataclass
class _Baseline:
    database: Path | None = None
    state: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[Any, Any] = field(default_factory=dict)


def _handler(prototype: Prototype) -> type[BaseHTTPRequestHandler]:
    adapter = prototype.services.adapter
    assert isinstance(adapter, SimulatedDmsAdapter)
    original = {item.capability: item.state for item in adapter.detect_capabilities()}
    original_operational = dict(adapter.state.operational)
    original_running_env = dict(adapter.state.running_env)
    baseline = _Baseline()
    snapshot_dir = tempfile.TemporaryDirectory(prefix="dms-e2e-baseline-")
    snapshots = itertools.count()
    readable_run_operation = adapter.run_operation

    def unreadable_inventory(call: OperationCall) -> OperationResult:
        if call.operation not in INVENTORY_READS:
            return readable_run_operation(call)
        return OperationResult(
            operation=call.operation,
            status=OperationStatus.FAILED,
            duration_ms=0,
            message="simulated inventory read failure",
            technical_error="interface_unreachable",
            simulated=True,
        )

    write_gate = threading.Event()
    write_gate.set()

    def gated_run_operation(call: OperationCall) -> OperationResult:
        # The timeout frees the apply thread if a test dies before it releases the gate.
        if call.operation == GATED_OPERATION:
            write_gate.wait(GATE_TIMEOUT_SECONDS)
        return readable_run_operation(call)

    held = threading.Event()
    held.set()
    hooks = ControlHooks(prototype)

    def take_baseline() -> None:
        """Remember database and simulated adapter as they are now; the next reset returns to this state."""
        target = Path(snapshot_dir.name) / f"baseline-{next(snapshots)}.db"
        prototype.services.database.online_backup(target)
        if baseline.database is not None:
            baseline.database.unlink(missing_ok=True)
        baseline.database = target
        baseline.state = copy.deepcopy(adapter.state.__dict__)
        baseline.capabilities = {item.capability: item.state for item in adapter.detect_capabilities()}

    def restore_baseline() -> None:
        write_gate.set()
        held.set()
        assert baseline.database is not None
        prototype.services.database.replace_contents(baseline.database)
        adapter.state.__dict__.update(copy.deepcopy(baseline.state))
        for capability, availability in baseline.capabilities.items():
            adapter.set_capability(capability, availability)
        prototype.services.views.reset_queue_reading()
        vars(adapter).pop("run_operation", None)
        prototype.services.drift.refresh_snapshot()
        hooks.reset()

    def set_queue(mode: str, query: dict[str, str]) -> None:
        if mode == "unsupported":
            adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
        else:
            adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.AVAILABLE)
            adapter.state.queue = None if mode == "unreadable" else tuple(int(n) for n in query["counts"].split(","))
            adapter.state.queue_age_seconds = int(query.get("age", "0"))
        prototype.services.views.reset_queue_reading()
        prototype.services.drift.refresh_snapshot()

    take_baseline()

    class Control(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if urlparse(self.path).path == "/external/identity":
                self._answer(HTTPStatus.OK, {"token": os.environ.get("DMS_MANAGER_E2E_SERVER_TOKEN", "")})
            else:
                self._answer(HTTPStatus.NOT_FOUND, {"error": "unknown control request"})

        def do_POST(self) -> None:
            try:
                path = urlparse(self.path).path
                if path == "/external/start-write":
                    self._start_write()
                elif path == "/external/quota-read":
                    self._quota_read()
                elif path == "/external/services":
                    self._service_check()
                elif path == "/external/limits":
                    reset_rate_limits(prototype.app)
                    self._answer(HTTPStatus.OK, {"reset": "limits"})
                else:
                    self._hook_or_control()
            except (KeyError, ValueError) as error:
                self._answer(HTTPStatus.BAD_REQUEST, {"error": f"malformed control request: {error!r}"})

        def _hook_or_control(self) -> None:
            url = urlparse(self.path)
            hooked = hooks.answer(url.path, {name: values[-1] for name, values in parse_qs(url.query).items()})
            if hooked is None:
                self._control()
            else:
                self._answer(HTTPStatus.OK, hooked)

        def _service_check(self) -> None:
            checked = parse_qs(urlparse(self.path).query).get("checked", [""])[-1]
            if checked not in {"fresh", "stale"}:
                self._answer(HTTPStatus.NOT_FOUND, {"error": "unknown control request"})
                return
            # One fixed measurement time; the simulation otherwise stamps every read and announces a change each round.
            adapter.state.service_checked_at = datetime.now(UTC) - (STALE_AFTER if checked == "stale" else timedelta(0))
            # Absorbed unless announce=on, so the live watch keeps the disclosures of an open page.
            if parse_qs(urlparse(self.path).query).get("announce", ["off"])[-1] != "on":
                prototype.services.views.observe_live()
            self._answer(HTTPStatus.OK, {"services": checked})

        def _quota_read(self) -> None:
            mode = parse_qs(urlparse(self.path).query).get("mode", [""])[-1]
            if mode not in {"pending", "ready", "kib"}:
                self._answer(HTTPStatus.NOT_FOUND, {"error": "unknown control request"})
                return
            if mode == "pending":
                held.clear()
                prototype.services.dashboard.use_quota_usage(HeldQuotaUsage(held))
            else:
                held.set()
                if mode == "kib":
                    prototype.services.dashboard.use_quota_usage(KibQuotaUsage())
            self._answer(HTTPStatus.OK, {"quota_read": mode})

        def _seed_logs(self, query: dict[str, str]) -> None:
            count = parse_log_count(query.get("count"))
            if count is None:
                self._answer(HTTPStatus.BAD_REQUEST, {"error": f"count must be an integer from 0 to {MAX_LOG_LINES}"})
                return
            adapter.state.logs[query["category"]] = log_lines(query["category"], count, query.get("style"))
            # Every page load looks up its IPs; one file's worth of loads shares the 60/minute budget of this client.
            reset_rate_limits(prototype.app)
            self._answer(HTTPStatus.OK, {"logs": query["category"]})

        def _start_write(self) -> None:
            mode = parse_qs(urlparse(self.path).query).get("mode", [""])[-1]
            if mode not in {"hold", "release"}:
                self._answer(HTTPStatus.NOT_FOUND, {"error": "unknown control request"})
                return
            if mode == "hold":
                write_gate.clear()
                vars(adapter)["run_operation"] = gated_run_operation
            else:
                write_gate.set()
                vars(adapter).pop("run_operation", None)
            self._answer(HTTPStatus.OK, {"start_write": mode})

        def _control(self) -> None:
            url = urlparse(self.path)
            query = {name: values[-1] for name, values in parse_qs(url.query).items()}
            if url.path == "/external/baseline":
                take_baseline()
                self._answer(HTTPStatus.OK, {"baseline": "taken"})
            elif url.path == "/external/reset":
                restore_baseline()
                reset_rate_limits(prototype.app)
                self._answer(HTTPStatus.OK, {"reset": "baseline"})
            elif url.path == "/external/quota" and query.get("address") in adapter.state.mailboxes:
                adapter.state.mailboxes[query["address"]]["quota_bytes"] = int(query["bytes"])
                prototype.services.drift.check(TRIGGER_VIEW)
                self._answer(HTTPStatus.OK, {"changed": query["address"]})
            elif url.path == "/external/queue":
                mode = query.get("mode", "")
                set_queue(mode, query)
                self._answer(HTTPStatus.OK, {"queue": mode or "counts"})
            elif url.path == "/external/logs" and query.get("category") in LOG_CATEGORIES:
                self._seed_logs(query)
            elif url.path == "/external/sources" and query.get("mode") in SOURCE_MODES:
                mode = query["mode"]
                for capability in PARTIAL_SOURCES:
                    adapter.set_capability(
                        capability, Availability.UNAVAILABLE if mode == "partial" else original[capability]
                    )
                adapter.state.operational = dict(original_operational)
                # A fresh stamp: the adapter's own start stamp would age past STALE_AFTER during a long run.
                adapter.state.service_checked_at = datetime.now(UTC)
                adapter.state.running_env = dict(original_running_env)
                apply_service_mode(adapter, mode)
                prototype.services.dashboard.use_quota_usage(None if mode == "partial" else DemoQuotaUsage())
                prototype.services.views.forget_queue_reading()
                prototype.services.drift.refresh_snapshot()
                self._answer(HTTPStatus.OK, {"sources": mode})
            elif url.path == "/external/inventory" and query.get("mode") in {"readable", "unreadable"}:
                vars(adapter).pop("run_operation", None)
                if query["mode"] == "unreadable":
                    vars(adapter)["run_operation"] = unreadable_inventory
                    # The snapshot keeps the last good listing; without a reset a failed read stays invisible.
                    prototype.services.snapshot.reset()
                prototype.services.drift.refresh_snapshot()
                self._answer(HTTPStatus.OK, {"inventory": query["mode"]})
            elif url.path == "/external/audit" and {"actor", "action", "result", "at"} <= query.keys():
                at = datetime.fromisoformat(query["at"])
                AuditLog(prototype.services.database, clock=lambda: at).record(
                    AuditEvent(query["actor"], query["action"], query["result"], query.get("target"), query.get("ip"))
                )
                self._answer(HTTPStatus.OK, {"audit": query["action"]})
            elif url.path == "/external/require-password-change" and query.get("name") in {"operator", "viewer"}:
                prototype.services.database.execute(
                    "UPDATE app_users SET must_change_password = 1 WHERE name = ?", (query["name"],)
                )
                self._answer(HTTPStatus.OK, {"pending": query["name"]})
            else:
                self._answer(HTTPStatus.NOT_FOUND, {"error": "unknown control request"})

        def _answer(self, status: HTTPStatus, body: dict[str, object]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Control


def _attach_backup(prototype: Prototype) -> None:
    """A real backup service on a scratch directory, so the System backup tab has something to list."""
    directory = tempfile.TemporaryDirectory(prefix="dms-e2e-backups-")
    atexit.register(directory.cleanup)
    key = EncryptionKey.from_text(base64.b64encode(os.urandom(32)).decode())
    service = BackupService(prototype.services.database, BackupConfig(Path(directory.name), KeyRing(key), __version__))
    services = prototype.services
    services.backup = BackupActions(service, services.auth, services.audit_log)


def main() -> None:
    prototype = build_prototype()
    _attach_backup(prototype)
    # The browser specs assert settled states; the production start-up window would hide a proven failure.
    STARTUP.__init__(duration=0.0)
    control = ThreadingHTTPServer((LOOPBACK, int(os.environ[CONTROL_PORT_ENV])), _handler(prototype))
    threading.Thread(target=control.serve_forever, daemon=True).start()
    config = uvicorn.Config(
        prototype.app, host=LOOPBACK, port=int(os.environ[PORT_ENV]), log_level="warning", proxy_headers=False
    )
    uvicorn.Server(config).run()


if __name__ == "__main__":
    main()
