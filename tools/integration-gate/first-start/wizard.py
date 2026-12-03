#!/usr/bin/env python3
#
# tools/integration-gate/first-start/wizard.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Drives the setup wizard of a fresh manager over HTTP, the way the browser does, and waits for the measured result.

Runs inside the manager image on the compose network, standard library only. One result per line:
``<id>\t<pass|fail|info>\t<detail>``. Passwords come from the environment and are never printed.
"""

import http.client
import json
import os
import re
import sys
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

REQUEST_TIMEOUT = 30
POLL_SECONDS = 3
HEALTH_WAIT = 90
CREDENTIALS_FILE = "/var/lib/dms-manager/.bootstrap-admin-credentials"
CSRF_COOKIE = "dms_csrf"
HTTP_OK = 200
HTTP_REFUSED = 400
MAX_REDIRECTS = 5
HTTP_SEE_OTHER = 303
HTTP_TEMPORARY_REDIRECT = 307
HTTP_PERMANENT_REDIRECT = 308
REDIRECTS = frozenset({301, 302, 303, 307, 308})
Result = tuple[str, str, str]


class WizardError(Exception):
    """A step the wizard refused or could not reach; the text names the step and the answer."""


class Browser:
    """A cookie-keeping client that sends the Origin and CSRF headers like the page script."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.host = urllib.parse.urlsplit(base).netloc
        self.cookies: dict[str, str] = {}

    def _remember(self, response: http.client.HTTPResponse) -> None:
        for header in response.headers.get_all("Set-Cookie") or []:
            name, _, rest = header.partition("=")
            value = rest.partition(";")[0]
            if "Max-Age=0" in header or "expires=Thu, 01 Jan 1970" in header:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value

    def _follow(
        self, method: str, body: str | None, path: str, status: int, location: str
    ) -> tuple[str, str | None, str]:
        """The next request like a browser sends it; a redirect to another origin is refused, never rewritten."""
        target = urllib.parse.urlsplit(urllib.parse.urljoin(f"http://{self.host}{path}", location))
        if target.netloc != self.host:
            message = f"redirect from {path} leaves the manager origin: {location}"
            raise WizardError(message)
        next_path = urllib.parse.urlunsplit(("", "", target.path or "/", target.query, ""))
        if status in {HTTP_TEMPORARY_REDIRECT, HTTP_PERMANENT_REDIRECT}:
            return method, body, next_path
        if status == HTTP_SEE_OTHER or method == "POST":
            return "GET", None, next_path
        return method, body, next_path

    def call(self, method: str, path: str, fields: dict[str, str] | None = None) -> tuple[int, str]:
        body = None if fields is None else urllib.parse.urlencode(fields)
        for _ in range(MAX_REDIRECTS):
            headers = {"Origin": self.base}
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
            if CSRF_COOKIE in self.cookies:
                headers["X-CSRF-Token"] = self.cookies[CSRF_COOKIE]
            if body is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection = http.client.HTTPConnection(self.host, timeout=REQUEST_TIMEOUT)
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                text = response.read().decode("utf-8", "replace")
                self._remember(response)
                location = response.headers.get("Location")
            finally:
                connection.close()
            if response.status not in REDIRECTS or not location:
                return response.status, text
            method, body, path = self._follow(method, body, path, response.status, location)
        message = f"too many redirects at {path}"
        raise WizardError(message)

    def step(self, name: str, method: str, path: str, fields: dict[str, str] | None = None) -> str:
        status, body = self.call(method, path, fields)
        if status >= HTTP_REFUSED:
            message = f"{name}: {method} {path} answered {status}: {' '.join(body.split())[:300]}"
            raise WizardError(message)
        return body


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        message = f"wizard: environment variable {name} is required"
        raise SystemExit(message)
    return value


def _wait_for_manager(browser: Browser) -> None:
    deadline = time.monotonic() + HEALTH_WAIT
    while time.monotonic() < deadline:
        try:
            if browser.call("GET", "/health")[0] == HTTP_OK:
                return
        except OSError:
            pass
        time.sleep(POLL_SECONDS)
    message = "the manager did not answer /health"
    raise WizardError(message)


def _log_in(browser: Browser, name: str, password: str) -> None:
    browser.step("login", "POST", "/ui/login", {"name": name, "password": password})


def _first_login(browser: Browser, admin_password: str) -> None:
    """The generated one-time password only allows the forced change; the real login follows it."""
    with Path(os.environ.get("WIZARD_CREDENTIALS", CREDENTIALS_FILE)).open(encoding="utf-8") as stream:
        credentials = json.load(stream)
    _log_in(browser, credentials["username"], credentials["password"])
    browser.step(
        "change-password",
        "POST",
        "/ui/change-password",
        {"new_password": admin_password, "confirm_password": admin_password},
    )
    _log_in(browser, credentials["username"], admin_password)


def _answers(browser: Browser, hostname: str, domain: str, password: str) -> None:
    browser.step("setup", "GET", "/ui/setup/step")
    identity = {
        "hostname": hostname,
        "mail_domain": domain,
        "postmaster_address": f"postmaster@{domain}",
        "postmaster_password": password,
    }
    browser.step("identity", "POST", "/ui/setup/identity", identity)
    browser.step("tls", "POST", "/ui/setup/tls", {"mode": "self_signed", "acknowledge_untrusted": "on"})
    browser.step("profile", "POST", "/ui/setup/profile")
    browser.step("recovery-export", "POST", "/ui/setup/recovery/export")
    browser.step("recovery-confirm", "POST", "/ui/setup/recovery/confirm", {"saved": "on"})


def _activate_and_wait(browser: Browser, timeout: float) -> dict:
    progress = json.loads(browser.step("activate", "POST", "/ui/setup/activate"))
    deadline = time.monotonic() + timeout
    while progress["phase"] == "checking" and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        progress = json.loads(browser.step("progress", "GET", "/ui/setup/activation/progress"))
    return progress


CORE_CHECKS_DEADLINE = 120.0
CORE_CHECKS_FULL = "3 of 3 confirmed"
_CORE_CHECKS = re.compile(r"Core checks:\s*([^<·]*?)\s*(?:·|<)")
_STATE = re.compile(r'data-overview-state="([a-z_]+)"')


def parse_core_checks(html: str) -> tuple[str | None, str | None]:
    """The core check value and the operating state of a dashboard overview fragment; None when a part is missing."""
    checks, state = _CORE_CHECKS.search(html), _STATE.search(html)
    return (checks.group(1) if checks else None, state.group(1) if state else None)


def _wait_for_core_checks(browser: Browser, deadline: float) -> tuple[str | None, str | None]:
    """Polls the dashboard until every core check is confirmed or the deadline passes; returns the last reading."""
    while True:
        reading = parse_core_checks(browser.step("dashboard-overview", "GET", "/ui/dashboard/overview"))
        if reading[0] == CORE_CHECKS_FULL or time.monotonic() >= deadline:
            return reading
        time.sleep(POLL_SECONDS)


def core_check_results(value: str | None, state: str | None) -> Iterator[Result]:
    """Running dashboard health after the activation: the core protocol checks, never the onboarding result."""
    yield (
        "wizard-dashboard-core-checks",
        "pass" if value == CORE_CHECKS_FULL else "fail",
        f"Core checks: {value or 'missing'}",
    )
    yield "wizard-dashboard-state", "info", state or "missing"


def report_results(progress: dict) -> Iterator[Result]:
    for item in progress["items"]:
        name = item["name"]
        # Only a passed item is a pass; waiting, checking, pending and action_required are not.
        yield (
            f"wizard-item-{name}",
            "pass" if item["state"] == "passed" else "fail",
            item["detail"] or item["state"],
        )
    error = progress["error"]
    message = progress.get("message") or (error and error["cause"]) or "no message"
    yield "wizard-finished", "pass" if progress["finished"] else "fail", message
    yield "wizard-mail-server-running", "pass" if progress["mail_server_running"] else "fail", progress["mail_server"]
    # A self-signed certificate is a running server but never a production-ready one; the two must stay apart.
    distinct = progress["mail_server_running"] and not progress["production_ready"]
    detail = "; ".join(progress["production_blockers"]) or "no blocker reported"
    yield "wizard-production-readiness-separate", "pass" if distinct else "fail", detail
    for check in progress["checks"]:
        yield f"wizard-check-{check['name']}", "info", f"{check['result']}: {check['detail']}"
    if error:
        yield "wizard-problem", "info", f"{error['cause']} | {error['value']} | {error['correction']}"
    for line in (progress.get("technical") or {}).get("lines", []):
        yield "wizard-technical", "info", line


def main() -> int:
    browser = Browser(_env("WIZARD_BASE"))
    timeout = float(os.environ.get("WIZARD_TIMEOUT", "420"))
    try:
        _wait_for_manager(browser)
        _first_login(browser, _env("WIZARD_ADMIN_PASSWORD"))
        _answers(
            browser,
            _env("WIZARD_HOSTNAME"),
            _env("WIZARD_DOMAIN"),
            _env("WIZARD_PASSWORD"),
        )
        progress = _activate_and_wait(browser, timeout)
        core_checks, state = _wait_for_core_checks(browser, time.monotonic() + CORE_CHECKS_DEADLINE)
    except (WizardError, OSError, KeyError, ValueError) as error:
        print(f"wizard-driver\tfail\t{type(error).__name__}: {error}", flush=True)
        return 1
    failed = False
    for check_id, status, detail in (*report_results(progress), *core_check_results(core_checks, state)):
        failed = failed or status == "fail"
        print(f"{check_id}\t{status}\t{detail}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
