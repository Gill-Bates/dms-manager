#!/usr/bin/env python3
#
# tests/api/support.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Builders for the Management_API tests: an application on in-memory services and a signed-in client."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any
from urllib.parse import urlencode

from fastapi.testclient import TestClient
from httpx2 import Response

from app.adapters.simulated import SimulatedDmsAdapter
from app.auth.roles import Role
from app.auth.service import AuthOptions
from app.container import ServiceOptions, ServiceParts, Services, build_in_memory_services, build_services
from app.db.sqlite.connection import Database
from app.main import create_app
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER
from tests.services.doubles import FastPasswordParameters

KEY = "k8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe"
ORIGIN = "http://testserver"
LOGIN = "Correct horse battery 1"
FAST_ROUNDS = 1000
API = "/api/v1"
OPEN_STATUS = 200
SIMULATED_HEADER = "x-dms-simulated"
FORM = "application/x-www-form-urlencoded"


def fast_options() -> ServiceOptions:
    return ServiceOptions(auth=AuthOptions(passwords=FastPasswordParameters(FAST_ROUNDS)), dms_hash_rounds=FAST_ROUNDS)


@dataclass
class Api:
    """A client that sends the Origin and CSRF token a signed-in browser session sends."""

    client: TestClient

    def request(self, method: str, path: str, **kwargs: Any) -> Response:
        headers = dict(kwargs.pop("headers", {}))
        if method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            headers.setdefault("Origin", ORIGIN)
            token = self.client.cookies.get(CSRF_COOKIE)
            if token:
                headers.setdefault(CSRF_HEADER, token)
        return self.client.request(method, f"{API}{path}" if path.startswith("/") else path, headers=headers, **kwargs)

    def get(self, path: str, **kwargs: Any) -> Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, json: Any = None, **kwargs: Any) -> Response:
        return self.request("POST", path, json=json, **kwargs)

    def put(self, path: str, json: Any = None, **kwargs: Any) -> Response:
        return self.request("PUT", path, json=json, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Response:
        return self.request("DELETE", path, **kwargs)

    def login(self, name: str, password: str = LOGIN) -> Response:
        headers = {"Origin": ORIGIN}
        token = self.client.cookies.get(CSRF_COOKIE)
        if token:
            headers[CSRF_HEADER] = token
        return self.client.post(f"{API}/auth/login", json={"name": name, "password": password}, headers=headers)


@dataclass
class ApiWorld:
    services: Services
    app: Any
    adapter: SimulatedDmsAdapter

    def client(self) -> Api:
        return Api(TestClient(self.app, base_url=ORIGIN, raise_server_exceptions=False))

    def signed_in(self, name: str = "root") -> Api:
        api = self.client()
        assert api.login(name).status_code == OPEN_STATUS
        return api

    def refresh(self) -> None:
        """Publish the adapter state to the request path, as the background reading does."""
        self.services.drift.refresh_snapshot()

    def add_user(self, name: str, role: Role) -> None:
        admin = self.services.auth.login("root", LOGIN).principal
        self.services.auth.create_user(admin, name, LOGIN, role, reauth_password=LOGIN)

    def rows(self, query: str) -> list[dict[str, Any]]:
        """The rows of a literal SELECT statement of the test."""
        return [dict(row) for row in self.services.database.query_all(query)]


def build_world(
    mailboxes: Mapping[str, int | None] | None = None,
    users: Mapping[str, Role] | None = None,
    parts: ServiceParts | None = None,
    database: Database | None = None,
) -> ApiWorld:
    """Services on an in-memory database, the initial Administrator `root` and optional users and mailboxes."""
    adapter = SimulatedDmsAdapter()
    for address, quota in (mailboxes or {}).items():
        adapter.state.mailboxes[address] = {"password_hash": "$6$seed$hash", "quota_bytes": quota}
    given = parts or ServiceParts()
    wired = ServiceParts(
        adapter=given.adapter or adapter,
        matrix=given.matrix,
        backup=given.backup,
        diagnostics=given.diagnostics,
    )
    services = (
        build_in_memory_services(wired, fast_options())
        if database is None
        else build_services(database, wired, fast_options())
    )
    services.auth.create_initial_administrator("root", LOGIN)
    services.drift.refresh_snapshot()
    world = ApiWorld(services, create_app({"DMS_MANAGER_SESSION_KEY": KEY}, services), adapter)
    for name, role in (users or {}).items():
        world.add_user(name, role)
    return world


class SignedInBrowser:
    """A signed-in browser: the session cookie, and for HTMX actions the Origin and CSRF token."""

    def __init__(self, world: ApiWorld, name: str = "root") -> None:
        self.world = world
        self.client = TestClient(world.app, base_url=ORIGIN, raise_server_exceptions=False)
        answer = self.sign_in(name)
        assert answer.status_code == HTTPStatus.SEE_OTHER

    def sign_in(self, name: str, password: str = LOGIN) -> Response:
        return self.client.post(
            "/ui/login",
            content=urlencode({"name": name, "password": password}),
            headers={"Origin": ORIGIN, "content-type": FORM},
            follow_redirects=False,
        )

    def get(self, path: str, **headers: str) -> Response:
        return self.client.get(path, headers=headers)

    def post(self, path: str, **fields: str) -> Response:
        return self.client.post(
            path,
            content=urlencode(fields, doseq=True),
            headers={
                "Origin": ORIGIN,
                "content-type": FORM,
                "HX-Request": "true",
                CSRF_HEADER: self.client.cookies.get(CSRF_COOKIE, ""),
            },
        )
