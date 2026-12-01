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

import copy
import json
import os
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import uvicorn

from app.adapters.base import Availability
from app.adapters.simulated import SimulatedDmsAdapter
from app.adapters.v17.definitions import SERVICE_ENV
from app.prototype import Prototype, build_prototype
from app.schemas.capabilities import Capability
from app.services.dms_views import LOG_CATEGORIES
from app.services.drift import TRIGGER_VIEW
from app.services.quota_demo import DemoQuotaUsage

LOOPBACK = "127.0.0.1"
PARTIAL_SOURCES = (
    Capability.SERVICE_STATUS,
    Capability.MAIL_QUEUE_READ,
    Capability.SPAM_STATISTICS,
    Capability.LOG_ACCESS,
)
PORT_ENV = "DMS_MANAGER_PORT"
CONTROL_PORT_ENV = "DMS_MANAGER_E2E_CONTROL_PORT"


def _handler(prototype: Prototype) -> type[BaseHTTPRequestHandler]:
    adapter = prototype.services.adapter
    assert isinstance(adapter, SimulatedDmsAdapter)
    original = {item.capability: item.state for item in adapter.detect_capabilities()}
    original_operational = dict(adapter.state.operational)
    baseline: dict[str, object] = {}
    snapshot_dir = tempfile.TemporaryDirectory(prefix="dms-e2e-baseline-")

    def take_baseline() -> None:
        """Remember database and simulated adapter as they are now; the next reset returns to this state."""
        target = Path(snapshot_dir.name) / f"baseline-{len(list(Path(snapshot_dir.name).iterdir()))}.db"
        prototype.services.database.online_backup(target)
        baseline["database"] = target
        baseline["state"] = copy.deepcopy(adapter.state.__dict__)
        baseline["capabilities"] = {item.capability: item.state for item in adapter.detect_capabilities()}

    def restore_baseline() -> None:
        prototype.services.database.replace_contents(baseline["database"])  # type: ignore[arg-type]
        adapter.state.__dict__.update(copy.deepcopy(baseline["state"]))  # type: ignore[arg-type]
        for capability, availability in baseline["capabilities"].items():  # type: ignore[attr-defined]
            adapter.set_capability(capability, availability)
        prototype.services.dashboard.use_quota_usage(DemoQuotaUsage())
        prototype.services.views.forget_queue_reading()
        prototype.services.drift.refresh_snapshot()

    take_baseline()

    class Control(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            url = urlparse(self.path)
            query = {name: values[-1] for name, values in parse_qs(url.query).items()}
            if url.path == "/external/baseline":
                take_baseline()
                self._answer(HTTPStatus.OK, {"baseline": "taken"})
            elif url.path == "/external/reset":
                restore_baseline()
                self._answer(HTTPStatus.OK, {"reset": "baseline"})
            elif url.path == "/external/quota" and query.get("address") in adapter.state.mailboxes:
                adapter.state.mailboxes[query["address"]]["quota_bytes"] = int(query["bytes"])
                prototype.services.drift.check(TRIGGER_VIEW)
                self._answer(HTTPStatus.OK, {"changed": query["address"]})
            elif url.path == "/external/queue":
                mode = query.get("mode", "")
                if mode == "unsupported":
                    adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
                else:
                    adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.AVAILABLE)
                    adapter.state.queue = (
                        None if mode == "unreadable" else tuple(int(n) for n in query["counts"].split(","))
                    )
                    adapter.state.queue_age_seconds = int(query.get("age", "0"))
                prototype.services.views.forget_queue_reading()
                prototype.services.drift.refresh_snapshot()
                self._answer(HTTPStatus.OK, {"queue": mode or "counts"})
            elif url.path == "/external/logs" and query.get("category") in LOG_CATEGORIES:
                adapter.state.logs[query["category"]] = [
                    f"{query['category']} line {number} from 192.0.2.{number % 250}"
                    for number in range(int(query["count"]))
                ]
                self._answer(HTTPStatus.OK, {"logs": query["category"]})
            elif url.path == "/external/sources" and query.get("mode") in {"partial", "normal", "healthy"}:
                mode = query["mode"]
                for capability in PARTIAL_SOURCES:
                    adapter.set_capability(
                        capability, Availability.UNAVAILABLE if mode == "partial" else original[capability]
                    )
                adapter.state.operational = dict(original_operational)
                if mode == "healthy":
                    adapter.state.operational = dict.fromkeys(SERVICE_ENV, "active")
                prototype.services.dashboard.use_quota_usage(None if mode == "partial" else DemoQuotaUsage())
                prototype.services.views.forget_queue_reading()
                prototype.services.drift.refresh_snapshot()
                self._answer(HTTPStatus.OK, {"sources": mode})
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


def main() -> None:
    prototype = build_prototype()
    control = ThreadingHTTPServer((LOOPBACK, int(os.environ[CONTROL_PORT_ENV])), _handler(prototype))
    threading.Thread(target=control.serve_forever, daemon=True).start()
    config = uvicorn.Config(
        prototype.app, host=LOOPBACK, port=int(os.environ[PORT_ENV]), log_level="warning", proxy_headers=False
    )
    uvicorn.Server(config).run()


if __name__ == "__main__":
    main()
