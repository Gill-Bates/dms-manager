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

import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import uvicorn

from app.adapters.simulated import SimulatedDmsAdapter
from app.prototype import Prototype, build_prototype
from app.services.drift import TRIGGER_VIEW

LOOPBACK = "127.0.0.1"
PORT_ENV = "DMS_MANAGER_PORT"
CONTROL_PORT_ENV = "DMS_MANAGER_E2E_CONTROL_PORT"


def _handler(prototype: Prototype) -> type[BaseHTTPRequestHandler]:
    adapter = prototype.services.adapter
    assert isinstance(adapter, SimulatedDmsAdapter)

    class Control(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            url = urlparse(self.path)
            query = {name: values[-1] for name, values in parse_qs(url.query).items()}
            if url.path == "/external/quota" and query.get("address") in adapter.state.mailboxes:
                adapter.state.mailboxes[query["address"]]["quota_bytes"] = int(query["bytes"])
                prototype.services.drift.check(TRIGGER_VIEW)
                self._answer(HTTPStatus.OK, {"changed": query["address"]})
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
