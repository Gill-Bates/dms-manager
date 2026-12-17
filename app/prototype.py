#!/usr/bin/env python3
#
# app/prototype.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Start the navigable prototype: ``python -m app.prototype`` (Requirement 33.1, 33.7 to 33.9).
The prototype keeps its database in memory and uses only the simulated adapter, so no real DMS, DMS socket or
DMS directory is reachable; only the confirmed DNS and TLS diagnostics and the GeoIP database
download (started by the application lifespan) contact public hosts.
Sessions, CSRF, CSP, rate limits and the Audit_Log are the ones of the product.
"""

from __future__ import annotations

import logging
import os
import secrets
import sys
from collections.abc import Mapping
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI
from gillbates_logging import LineLog

from app.__main__ import HOST_ENV, LOG_LEVEL_ENV, PORT_ENV
from app.auth.roles import Role
from app.container import Services, build_in_memory_services
from app.db.seed import SeedResult, seed_demo
from app.main import create_app
from app.services.ports import Actor
from app.services.quota_demo import DemoQuotaUsage
from app.startup import SESSION_KEY_ENV, SESSION_KEY_FILE_ENV, parse_port

DEMO_LOGIN_ENV = "DMS_MANAGER_DEMO_PASSWORD"
GENERATED_PASSWORD_BYTES = 18
DEFAULT_PORT = "8000"
ADMIN = "admin"
DEMO_USERS = (("operator", Role.OPERATOR), ("viewer", Role.READ_ONLY))
SESSION_KEY_BYTES = 48
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Prototype:
    app: FastAPI
    services: Services
    password: str
    generated_password: bool
    seed: SeedResult | None


def build_prototype(environ: Mapping[str, str] | None = None) -> Prototype:
    """The application on in-memory services with demo data, the demo users and a fresh session key if none is set."""
    env = dict(os.environ if environ is None else environ)
    if not (env.get(SESSION_KEY_ENV) or env.get(SESSION_KEY_FILE_ENV)):
        env[SESSION_KEY_ENV] = secrets.token_urlsafe(SESSION_KEY_BYTES)
    password = env.get(DEMO_LOGIN_ENV, "")
    generated = not password
    if generated:
        # The suffix guarantees the character classes the password policy asks for.
        password = f"{secrets.token_urlsafe(GENERATED_PASSWORD_BYTES)}-Aa1"
    services = build_in_memory_services()
    services.auth.create_initial_administrator(ADMIN, password)
    admin = services.auth.login(ADMIN, password).principal
    for name, role in DEMO_USERS:
        services.auth.create_user(admin, name, password, role, reauth_password=password)
    seed = seed_demo(services, Actor(ADMIN))
    services.dashboard.use_quota_usage(DemoQuotaUsage())
    return Prototype(create_app(env, services), services, password, generated, seed)


def main() -> None:
    LineLog("dms-manager-prototype").setup(os.environ.get(LOG_LEVEL_ENV, "INFO"))
    prototype = build_prototype()
    host = os.environ.get(HOST_ENV, "127.0.0.1")
    port = parse_port(PORT_ENV, os.environ.get(PORT_ENV, DEFAULT_PORT).strip())
    seed = prototype.seed
    if seed is not None:
        _log.info(
            "Prototype with simulated demo data: %s domains, %s mailboxes, %s aliases (no real DMS)",
            seed.domains,
            seed.mailboxes,
            seed.aliases,
        )
    if prototype.generated_password:
        sys.stdout.write(f"Demo accounts admin, operator, viewer; one-time password: {prototype.password}\n")
        sys.stdout.flush()
    uvicorn.run(prototype.app, host=host, port=port, log_config=None, proxy_headers=False)


if __name__ == "__main__":
    main()
