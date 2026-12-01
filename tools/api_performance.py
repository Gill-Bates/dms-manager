#!/usr/bin/env python3
#
# tools/api_performance.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Measure the list endpoints of the Management_API against the 500 ms requirement (Requirement 30.3).

Load: 50 mailboxes over 5 domains and 200 aliases in the simulated adapter. Method: the application runs
in this process behind its complete middleware stack and is called through the ASGI test client, so no
network is involved. The time the DMS_Adapter takes inside a request is measured on its own and
subtracted: the requirement excludes the DMS response time. With the simulated adapter that time is
close to zero; against a real DMS it would be the larger part, which is why it is reported separately.

The run is sequential first (one client, a warm-up that is not counted), then with several clients at
once. The report names the hardware, the machine load before and after the run and the parameters, so
the result can be reproduced and compared. This tool is separate from the test suite on purpose: a
timing assertion in the regular tests would depend on the machine that happens to run them.

    tools/run-limited.sh uv run --no-sync python tools/api_performance.py --output report.json
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import statistics
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import ContextVar
from http import HTTPStatus
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
# The repository root is not on sys.path when the file is started as a script.
sys.path.insert(0, str(ROOT))

LIMIT_MS = 500.0
MAILBOXES = 50
DOMAINS = 5
ALIASES = 200
ENDPOINTS = ("/api/v1/domains", "/api/v1/mailboxes", "/api/v1/aliases", "/api/v1/quotas")
DEFAULT_REQUESTS = 200
DEFAULT_WORKERS = 8
WARMUP = 5
ADMIN = "perf-admin"
ORIGIN = "http://testserver"
_LOGIN = "Performance run login text 1"


_SPENT: ContextVar[list[float] | None] = ContextVar("adapter_time_seconds", default=None)
ADAPTER_TIME_HEADER = "x-adapter-time-ms"


class _TimedAdapter:
    """Wraps the adapter and adds the time spent inside it to the request that is being served."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def run_operation(self, call: Any) -> Any:
        started = time.perf_counter()
        try:
            return self._inner.run_operation(call)
        finally:
            holder = _SPENT.get()
            if holder is not None:
                holder[0] += time.perf_counter() - started


class _AdapterTime:
    """Outermost ASGI layer: opens the per-request adapter timer and reports it in a response header."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        holder = [0.0]
        token = _SPENT.set(holder)

        async def timed_send(message: Any) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message["headers"],
                    (ADAPTER_TIME_HEADER.encode(), f"{holder[0] * 1000:.6f}".encode()),
                ]
            await send(message)

        try:
            await self._app(scope, receive, timed_send)
        finally:
            _SPENT.reset(token)


def _build() -> Any:
    simulated = importlib.import_module("app.adapters.simulated").SimulatedDmsAdapter()
    for number in range(MAILBOXES):
        address = f"user{number:02d}@d{number % DOMAINS}.example.org"
        simulated.state.mailboxes[address] = {"password_hash": "$6$seed$hash", "quota_bytes": (number + 1) * 1000}
    for number in range(ALIASES):
        target = f"user{number % MAILBOXES:02d}@d{(number % MAILBOXES) % DOMAINS}.example.org"
        simulated.state.aliases[("address", f"alias{number:03d}@d{number % DOMAINS}.example.org")] = [target]
    container = importlib.import_module("app.container")
    services = container.build_in_memory_services(container.ServiceParts(adapter=_TimedAdapter(simulated)))
    services.auth.create_initial_administrator(ADMIN, _LOGIN)
    services.drift.refresh_snapshot()
    # The performance run must not be cut off by the rate limit it is not testing.
    environ = {
        "DMS_MANAGER_SESSION_KEY": "p8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe",
        "DMS_MANAGER_RATE_LIMIT_API": "1000000/60",
    }
    return _AdapterTime(importlib.import_module("app.main").create_app(environ, services))


def _client(app: Any, stack: ExitStack) -> TestClient:
    # An entered client keeps one portal and runs the ASGI lifespan, so requests carry no per-call setup.
    client = stack.enter_context(TestClient(app, base_url=ORIGIN))
    answer = client.post("/api/v1/auth/login", json={"name": ADMIN, "password": _LOGIN}, headers={"Origin": ORIGIN})
    if answer.status_code != HTTPStatus.OK:
        message = f"login failed: {answer.status_code}"
        raise RuntimeError(message)
    return client


def _timed(client: TestClient, path: str) -> tuple[float, float]:
    """Total and net milliseconds of one request; net excludes the time spent in the adapter."""
    started = time.perf_counter()
    answer = client.get(path)
    total = (time.perf_counter() - started) * 1000
    if answer.status_code != HTTPStatus.OK:
        message = f"{path} answered {answer.status_code}"
        raise RuntimeError(message)
    return total, max(0.0, total - float(answer.headers[ADAPTER_TIME_HEADER]))


def _summary(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    last = len(ordered) - 1
    return {
        "min": round(ordered[0], 3),
        "median": round(statistics.median(ordered), 3),
        "p95": round(ordered[round(0.95 * last)], 3),
        "p99": round(ordered[round(0.99 * last)], 3),
        "max": round(ordered[-1], 3),
    }


def _measure_endpoint(clients: list[TestClient], path: str, requests: int) -> dict[str, Any]:
    totals: list[float] = []
    nets: list[float] = []

    def one(client: TestClient) -> list[tuple[float, float]]:
        return [_timed(client, path) for _ in range(requests)]

    for client in clients:
        for _ in range(WARMUP):
            _timed(client, path)
    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        for result in pool.map(one, clients):
            totals.extend(total for total, _ in result)
            nets.extend(net for _, net in result)
    return {"requests": len(totals), "total_ms": _summary(totals), "net_ms": _summary(nets)}


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def _memory_mb() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def hardware() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_model": _cpu_model(),
        "cpu_count": os.cpu_count(),
        "cpu_affinity": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "memory_mb": _memory_mb(),
    }


def measure(requests: int = DEFAULT_REQUESTS, workers: int = DEFAULT_WORKERS) -> dict[str, Any]:
    """Run the sequential and the concurrent measurement and return the complete report."""
    load_before = os.getloadavg()
    app = _build()
    phases: dict[str, dict[str, Any]] = {}
    with ExitStack() as stack:
        clients = [_client(app, stack) for _ in range(workers)]
        for name, used in (("sequential", clients[:1]), ("concurrent", clients)):
            phases[name] = {
                "clients": len(used),
                "endpoints": {path: _measure_endpoint(used, path, requests) for path in ENDPOINTS},
            }
    worst = max(entry["net_ms"]["max"] for phase in phases.values() for entry in phase["endpoints"].values())
    return {
        "requirement": (
            f"30.3: list requests within {LIMIT_MS:g} ms for {MAILBOXES} mailboxes, {DOMAINS} domains, "
            f"{ALIASES} aliases, without DMS time"
        ),
        "limit_ms": LIMIT_MS,
        "hardware": hardware(),
        "load": {
            "data": {"mailboxes": MAILBOXES, "domains": DOMAINS, "aliases": ALIASES},
            "requests_per_client_and_endpoint": requests,
            "warmup_requests_per_client": WARMUP,
            "concurrent_clients": workers,
            "machine_load_average_before": [round(value, 2) for value in load_before],
            "machine_load_average_after": [round(value, 2) for value in os.getloadavg()],
        },
        "method": (
            "in-process ASGI calls through the complete middleware stack, no network; net = total minus the time "
            "spent inside the DMS_Adapter, measured per request; the adapter is the simulated one"
        ),
        "phases": phases,
        "worst_net_ms": worst,
        "within_limit": worst < LIMIT_MS,
    }


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        message = f"expected a positive integer, got {text!r}"
        raise argparse.ArgumentTypeError(message)
    return value


def main(argv: list[str] | None = None, run: Callable[..., dict[str, Any]] = measure) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--requests", type=_positive_int, default=DEFAULT_REQUESTS, help="requests per client and endpoint"
    )
    parser.add_argument(
        "--workers", type=_positive_int, default=DEFAULT_WORKERS, help="clients of the concurrent phase"
    )
    parser.add_argument("--output", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    report = run(args.requests, args.workers)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0 if report["within_limit"] else 1


if __name__ == "__main__":
    sys.exit(main())
