#!/usr/bin/env python3
#
# app/main.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path

from fastapi import FastAPI
from gillbates_country_flags import bundled_flags_dir
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import __version__
from .adapters.v17.executor_start import register_executor_adapter
from .api import csp_report, events, health
from .api import v1 as api_v1
from .api.v1.dms import TRAINING_BODY_BYTES, TRAINING_PATH
from .api.v1.system import RESTORE_UPLOAD_PATH
from .container import DATABASE_ENV, Services, build_services_from_environment, check_database_setting
from .executor_link import run_probe_loop, run_start_hook
from .middleware.body_limit import DEFAULT_MAX_BODY_BYTES, BodyLimitMiddleware
from .middleware.csrf import CsrfMiddleware
from .middleware.rate_limit import RateLimitConfigError, RateLimitMiddleware, rules_from_environment
from .middleware.security_headers import CSP_REPORT_PATH, SecurityHeadersMiddleware
from .middleware.server_timing import SLOW_REQUEST_ENV, ServerTimingMiddleware, slow_threshold_from_environment
from .runtime.startup_phase import STARTUP
from .security.client_address import PeerRecorderMiddleware
from .services.backup import MAX_UPLOAD_BYTES
from .services.ip_enrichment import IpEnrichment
from .startup import StartupError, load_session_key
from .static_files import CachedStaticFiles
from .web import install as install_web
from .web.multipart import MULTIPART_OVERHEAD_BYTES
from .web.views.system import GUI_RESTORE_UPLOAD_PATH

_LOG = logging.getLogger(__name__)
_STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY_ENV = "DMS_MANAGER_MAX_BODY_BYTES"
ALLOWED_ORIGINS_ENV = "DMS_MANAGER_ALLOWED_ORIGINS"
TRUSTED_PROXIES_ENV = "DMS_MANAGER_TRUSTED_PROXIES"


def create_app(environ: Mapping[str, str] | None = None, services: Services | None = None) -> FastAPI:
    """Build the application; raises StartupError when the session signing key or a limit setting is invalid.

    The Management_API is mounted when ``services`` is given or ``DMS_MANAGER_DATABASE`` names a database
    file. Without either the application serves only health, the report endpoint and static files.
    """
    env = os.environ if environ is None else environ
    session_key = load_session_key(env)
    if services is None:
        check_database_setting(env)
    owned = services is None and bool(env.get(DATABASE_ENV))
    if owned:
        # The v17 adapter must write through staging and the executor before the services are built.
        register_executor_adapter()
        services = build_services_from_environment(env)
    # The framework's own documentation routes stay off: the API documentation is served by api_v1 from local assets.
    app = FastAPI(
        title="DMS Manager",
        version=__version__,
        description=_DESCRIPTION,
        openapi_tags=api_v1.TAGS,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan if services is not None else None,
    )
    app.state.session_key = session_key
    app.state.environ = env
    app.state.services = services
    app.state.owns_services = owned
    app.state.ip_enrichment = IpEnrichment()
    app.state.event_bus = events.EventBus()
    if services is not None:
        bus = app.state.event_bus
        services.notifications.bind(lambda name: bus.publish(events.LiveEvent(name)))
    app.include_router(health.router)
    app.include_router(csp_report.router)
    if services is not None:
        api_v1.install(app)
        app.include_router(events.router)
        install_web(app)
    app.mount("/static/country-flags", CachedStaticFiles(directory=bundled_flags_dir()), name="country-flags")
    app.mount("/static", CachedStaticFiles(directory=_STATIC_DIR), name="static")
    _add_middleware(app, env, session_key)
    return app


_DESCRIPTION = (
    "Management_API of the DMS Manager. While the simulated adapter answers, every answer that comes from or "
    "acts on DMS is marked simulated (field `simulated` and header `X-DMS-Simulated`); answers of a real "
    "adapter carry no such mark. Functions without a proven integration path answer 501."
)


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the services, the sampler and the drift check; stop them and, if the app built the services, SQLite."""
    services: Services = app.state.services
    try:
        await asyncio.to_thread(services.start)
        # After a container restart DMS stays down until the wizard was completed; start it once that is the case.
        await asyncio.to_thread(run_start_hook)
        # The GeoIP files live on tmpfs, so every container start downloads them again.
        await asyncio.to_thread(app.state.ip_enrichment.start)
        stop = asyncio.Event()
        STARTUP.begin()
        sampler = _watched(asyncio.create_task(_after_setup(services, stop, services.run_sampler), name="sampler"))
        drift = _watched(asyncio.create_task(_after_setup(services, stop, services.run_drift), name="drift check"))
        detection = _watched(
            asyncio.create_task(
                _after_setup(services, stop, lambda _stop: services.run_detection()), name="capability detection"
            )
        )
        live = _watched(asyncio.create_task(_after_setup(services, stop, services.run_live_watch), name="live watch"))
        updates = _watched(
            asyncio.create_task(_after_setup(services, stop, services.run_update_check), name="update check")
        )
        monitor = _watched(asyncio.create_task(services.run_activation_monitor(stop), name="activation monitor"))
        probe = _watched(asyncio.create_task(run_probe_loop(stop), name="executor probe"))
        try:
            yield
        finally:
            stop.set()
            try:
                app.state.event_bus.close()
            finally:
                # All tasks must finish before SQLite closes; the first failure is re-raised afterwards.
                results = await asyncio.gather(
                    sampler, drift, detection, live, updates, monitor, probe, return_exceptions=True
                )
                failures = [result for result in results if isinstance(result, BaseException)]
                if failures:
                    raise failures[0]
    finally:
        STARTUP.end()
        try:
            await asyncio.to_thread(app.state.ip_enrichment.close)
        finally:
            if app.state.owns_services:
                await asyncio.to_thread(services.shutdown)
            else:
                await asyncio.to_thread(services.engine.shutdown)


async def _after_setup(
    services: Services, stop: asyncio.Event, run: Callable[[asyncio.Event], Awaitable[None]]
) -> None:
    """Start a background read only once the setup gate is open; nothing reads DMS before the wizard is done."""
    if await services.await_setup(stop):
        await run(stop)


def _watched(task: asyncio.Task[None]) -> asyncio.Task[None]:
    """Log a crashed background task at once; the web application keeps serving and the task is not restarted.

    The failure is still re-raised at shutdown by the lifespan.
    """

    def report(done: asyncio.Task[None]) -> None:
        if not done.cancelled() and (error := done.exception()) is not None:
            _LOG.error("background task %s stopped: %s", done.get_name(), error, exc_info=error)

    task.add_done_callback(report)
    return task


def _add_middleware(app: FastAPI, env: Mapping[str, str], session_key: bytes) -> None:
    """Innermost first; the proxy-header and peer-recorder middleware sit outside the security headers, so the
    client address is settled before any inner layer reads it."""
    try:
        rules = rules_from_environment(env)
        max_body = _positive_int(env.get(MAX_BODY_ENV, str(DEFAULT_MAX_BODY_BYTES)), MAX_BODY_ENV)
        limits = {
            CSP_REPORT_PATH: csp_report.MAX_REPORT_BYTES,
            RESTORE_UPLOAD_PATH: MAX_UPLOAD_BYTES,
            TRAINING_PATH: TRAINING_BODY_BYTES,
            GUI_RESTORE_UPLOAD_PATH: MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES,
        }
        app.add_middleware(
            CsrfMiddleware,
            secret=session_key,
            allowed_origins=[
                origin.strip() for origin in env.get(ALLOWED_ORIGINS_ENV, "").split(",") if origin.strip()
            ],
        )
        app.add_middleware(RateLimitMiddleware, rules=rules)
        app.add_middleware(BodyLimitMiddleware, max_bytes=max_body, path_limits=limits)
        slow = slow_threshold_from_environment(env.get(SLOW_REQUEST_ENV))
        app.add_middleware(ServerTimingMiddleware, slow_seconds=slow)
    except (RateLimitConfigError, ValueError) as error:
        raise StartupError(str(error)) from error
    app.add_middleware(SecurityHeadersMiddleware, report_uri=CSP_REPORT_PATH)
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=_trusted_proxies(env))
    app.add_middleware(PeerRecorderMiddleware)


def _trusted_proxies(env: Mapping[str, str]) -> list[str]:
    entries = [entry.strip() for entry in env.get(TRUSTED_PROXIES_ENV, "").split(",") if entry.strip()]
    try:
        for entry in entries:
            ipaddress.ip_network(entry)
    except ValueError as error:
        message = f"{TRUSTED_PROXIES_ENV} requires IP addresses or CIDR networks"
        raise StartupError(message) from error
    return entries


def _positive_int(text: str, name: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        message = f"{name} must be a positive number of bytes"
        raise ValueError(message)
    return value
