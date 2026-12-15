#!/usr/bin/env python3
#
# tests/middleware/test_security.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Web security: CSRF, Content-Security-Policy, security headers, body limit, rate limit, CSP reports."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from http import HTTPStatus

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api import events as events_api
from app.api.csp_report import MAX_REPORT_BYTES
from app.api.v1 import changes as changes_api
from app.api.v1 import drift as drift_api
from app.api.v1 import errors
from app.api.v1 import system as system_api
from app.auth.cookies import SESSION_COOKIE
from app.main import ALLOWED_ORIGINS_ENV, MAX_BODY_ENV, TRUSTED_PROXIES_ENV, create_app
from app.middleware import rate_limit, server_timing
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER, csrf_token_for
from app.middleware.rate_limit import (
    DEFAULT_RULES,
    RateLimitConfigError,
    RateRule,
    SlidingWindowLimiter,
    group_of,
    rules_from_environment,
)
from app.middleware.route_limit import SPEC_ATTRIBUTE
from app.middleware.route_limit import rate_limit as route_rate_limit
from app.middleware.security_headers import enforced_policy, report_only_policy
from app.runtime import request_memo, request_timing
from app.startup import StartupError
from app.web.views import changes as changes_view
from app.web.views import domains as domains_view
from app.web.views import ip_enrichment as ip_enrichment_view
from app.web.views import onboarding as onboarding_view
from app.web.views import system as system_view
from tests.api.support import build_world

SLOW_ENV = server_timing.SLOW_REQUEST_ENV
KEY = "k8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe"
ORIGIN = "http://testserver"
SESSION = "session-value-of-the-client"
EXPECTED_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "x-frame-options": "DENY",
}
SMALL_BODY = 64
RATE_WINDOW = 60
TRACK_LIMIT = 50
TEXT_PLAIN = {"Content-Type": "text/plain"}


def build(extra_env: dict[str, str] | None = None) -> FastAPI:
    app = create_app({"DMS_MANAGER_SESSION_KEY": KEY, **(extra_env or {})})

    async def echo(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    async def boom() -> None:
        message = "unexpected failure"
        raise RuntimeError(message)

    def connection(request: Request) -> dict[str, str | None]:
        return {"scheme": request.url.scheme, "host": request.url.hostname, "client": request.client.host}

    for path in ("/echo", "/api/v1/echo", "/login"):
        app.add_api_route(path, echo, methods=["POST"])
    app.add_api_route("/page", lambda: {"page": True}, methods=["GET"])
    app.add_api_route("/boom", boom, methods=["GET"])
    app.add_api_route("/connection", connection, methods=["GET"])
    return app


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(build(), raise_server_exceptions=False) as test_client:
        yield test_client


def signed_in(client: TestClient, session: str = SESSION) -> str:
    client.cookies.set(SESSION_COOKIE, session)
    token = csrf_token_for(KEY.encode(), session)
    client.cookies.set(CSRF_COOKIE, token)
    return token


def directives(policy: str) -> dict[str, list[str]]:
    parsed = {}
    for part in policy.split(";"):
        name, *values = part.split()
        parsed[name] = values
    return parsed


# CSRF (Requirements 25.1 and 25.2)


def test_a_session_request_without_a_token_is_refused_with_403(client: TestClient) -> None:
    signed_in(client)
    for headers in ({"Origin": ORIGIN}, {"Origin": ORIGIN, CSRF_HEADER: ""}, {"Origin": ORIGIN, CSRF_HEADER: "forged"}):
        response = client.post("/echo", content=b"x", headers=headers)
        assert response.status_code == HTTPStatus.FORBIDDEN
        body = response.json()
        assert body["code"] == "csrf_failed"
        assert body["correlation_id"]


def test_a_token_that_differs_from_the_cookie_or_the_session_is_refused(client: TestClient) -> None:
    token = signed_in(client)
    other_session_token = csrf_token_for(KEY.encode(), "someone-elses-session")
    client.cookies.set(CSRF_COOKIE, other_session_token)
    assert client.post("/echo", headers={"Origin": ORIGIN, CSRF_HEADER: token}).status_code == HTTPStatus.FORBIDDEN
    assert (
        client.post("/echo", headers={"Origin": ORIGIN, CSRF_HEADER: other_session_token}).status_code
        == HTTPStatus.FORBIDDEN
    )
    client.cookies.set(CSRF_COOKIE, token)
    assert client.post("/echo", headers={"Origin": ORIGIN, CSRF_HEADER: token}).status_code == HTTPStatus.OK


def test_a_token_made_with_another_key_is_refused(client: TestClient) -> None:
    signed_in(client)
    forged = csrf_token_for(b"x" * 40, SESSION)
    client.cookies.set(CSRF_COOKIE, forged)
    response = client.post("/echo", headers={"Origin": ORIGIN, CSRF_HEADER: forged})
    assert response.status_code == HTTPStatus.FORBIDDEN


def test_a_valid_token_and_a_matching_origin_pass(client: TestClient) -> None:
    token = signed_in(client)
    response = client.post("/echo", content=b"abc", headers={"Origin": ORIGIN, CSRF_HEADER: token})
    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"bytes": 3}


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "null",
        "http://testserver.evil.example",
        "https://other",
        "http://[",
        "http://testserver:invalid",
        "ftp://testserver",
        "http://testserver/path",
        "http://testserver?query",
        "http://testserver#fragment",
        "https://testserver",
        "http://testserver:8080",
    ],
)
def test_a_foreign_origin_is_refused_even_with_a_valid_token(client: TestClient, origin: str) -> None:
    token = signed_in(client)
    response = client.post("/echo", headers={"Origin": origin, CSRF_HEADER: token})
    assert response.status_code == HTTPStatus.FORBIDDEN


def test_a_session_request_without_origin_is_refused_even_with_a_matching_referer(client: TestClient) -> None:
    token = signed_in(client)
    assert client.post("/echo", headers={CSRF_HEADER: token}).status_code == HTTPStatus.FORBIDDEN
    assert (
        client.post("/echo", headers={CSRF_HEADER: token, "Referer": f"{ORIGIN}/page?x=1"}).status_code
        == HTTPStatus.FORBIDDEN
    )
    assert (
        client.post("/echo", headers={CSRF_HEADER: token, "Referer": "http://evil.example/p"}).status_code
        == HTTPStatus.FORBIDDEN
    )


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_non_ascii_csrf_cookie_is_rejected_or_replaced_without_a_server_error(
    client: TestClient, method: str
) -> None:
    token = signed_in(client)
    headers = {
        "Cookie": f"{SESSION_COOKIE}={SESSION}; {CSRF_COOKIE}=\u00e9".encode("latin-1"),
        "Origin": ORIGIN,
        CSRF_HEADER: token,
    }
    response = client.request(method, "/page" if method == "GET" else "/echo", headers=headers)
    expected = HTTPStatus.OK if method == "GET" else HTTPStatus.FORBIDDEN
    assert response.status_code == expected
    if method == "GET":
        assert f"{CSRF_COOKIE}={token}" in response.headers["set-cookie"]


def test_an_allowed_origin_from_the_configuration_passes() -> None:
    with TestClient(build({ALLOWED_ORIGINS_ENV: "https://manager.example.org, https://other.example"})) as client:
        token = signed_in(client)
        headers = {CSRF_HEADER: token, "Origin": "https://manager.example.org"}
        assert client.post("/echo", headers=headers).status_code == HTTPStatus.OK


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_every_state_changing_method_is_checked(client: TestClient, method: str) -> None:
    signed_in(client)
    app = client.app
    assert isinstance(app, FastAPI)
    app.add_api_route("/any", lambda: {"ok": True}, methods=[method])
    assert client.request(method, "/any", headers={"Origin": ORIGIN}).status_code == HTTPStatus.FORBIDDEN


def test_a_request_without_a_session_needs_no_token(client: TestClient) -> None:
    assert client.post("/login", content=b"x").status_code == HTTPStatus.OK
    assert client.post("/api/v1/echo", headers={"Authorization": "Bearer dmsk_x"}).status_code == HTTPStatus.OK


def test_a_login_from_a_foreign_origin_is_refused(client: TestClient) -> None:
    assert client.post("/login", headers={"Origin": "http://evil.example"}).status_code == HTTPStatus.FORBIDDEN
    assert client.post("/login", headers={"Origin": ORIGIN}).status_code == HTTPStatus.OK


def test_safe_methods_need_no_token_and_hand_out_the_cookie(client: TestClient) -> None:
    client.cookies.set(SESSION_COOKIE, SESSION)
    response = client.get("/page")
    assert response.status_code == HTTPStatus.OK
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{CSRF_COOKIE}={csrf_token_for(KEY.encode(), SESSION)}")
    assert "SameSite=Strict" in cookie
    assert "HttpOnly" not in cookie
    assert "Secure" not in cookie
    assert CSRF_COOKIE not in client.get("/page").headers.get("set-cookie", "")


def test_the_token_cookie_is_secure_over_https() -> None:
    with TestClient(build(), base_url="https://testserver") as client:
        client.cookies.set(SESSION_COOKIE, SESSION)
        assert "Secure" in client.get("/page").headers["set-cookie"]


@pytest.mark.parametrize("trust", ["192.0.2.10", "192.0.2.0/24"])
def test_a_trusted_proxy_preserves_the_external_host_scheme_client_and_csrf(trust: str) -> None:
    with TestClient(build({TRUSTED_PROXIES_ENV: trust}), client=("192.0.2.10", 50000)) as client:
        token = signed_in(client)
        client.cookies.delete(CSRF_COOKIE)
        headers = {"Host": "manager.example.org", "X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.8"}
        response = client.get("/connection", headers=headers)
        assert response.json() == {"scheme": "https", "host": "manager.example.org", "client": "198.51.100.8"}
        assert "Secure" in response.headers["set-cookie"]
        headers.update(
            {
                "Origin": "https://manager.example.org",
                CSRF_HEADER: token,
                "Cookie": f"{SESSION_COOKIE}={SESSION}; {CSRF_COOKIE}={token}",
            }
        )
        assert client.post("/echo", headers=headers).status_code == HTTPStatus.OK
        headers["Origin"] = "https://evil.example.org"
        assert client.post("/echo", headers=headers).status_code == HTTPStatus.FORBIDDEN


def test_the_origin_scheme_must_match_the_request_scheme() -> None:
    with TestClient(build(), base_url="https://testserver") as client:
        token = signed_in(client)
        for origin, status in [
            ("http://testserver", HTTPStatus.FORBIDDEN),
            ("https://testserver", HTTPStatus.OK),
            ("https://testserver:443", HTTPStatus.OK),
        ]:
            assert client.post("/echo", headers={"Origin": origin, CSRF_HEADER: token}).status_code == status
    with TestClient(build(), base_url="https://testserver") as client:
        assert client.post("/login", headers={"Origin": "http://testserver"}).status_code == HTTPStatus.FORBIDDEN
        assert client.post("/login", headers={"Origin": "https://testserver"}).status_code == HTTPStatus.OK


@pytest.mark.parametrize("trust", ["", "192.0.2.11"])
def test_an_untrusted_peer_cannot_spoof_the_scheme_or_client_ip(trust: str) -> None:
    with TestClient(build({TRUSTED_PROXIES_ENV: trust}), client=("192.0.2.10", 50000)) as client:
        headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.8"}
        response = client.get("/connection", headers=headers)
        assert response.json() == {"scheme": "http", "host": "testserver", "client": "192.0.2.10"}


def test_the_forwarded_client_chain_stops_at_the_nearest_untrusted_peer() -> None:
    with TestClient(build({TRUSTED_PROXIES_ENV: "192.0.2.0/24"}), client=("192.0.2.10", 50000)) as client:
        response = client.get("/connection", headers={"X-Forwarded-For": "203.0.113.1, 198.51.100.8, 192.0.2.11"})
        assert response.json()["client"] == "198.51.100.8"


@pytest.mark.parametrize("trust", ["*", "caddy", "192.0.2.999", "192.0.2.10/99"])
def test_invalid_proxy_trust_configuration_prevents_startup(trust: str) -> None:
    with pytest.raises(StartupError, match=TRUSTED_PROXIES_ENV):
        build({TRUSTED_PROXIES_ENV: trust})


def test_the_report_endpoint_is_exempt_from_the_token(client: TestClient) -> None:
    signed_in(client)
    response = client.post("/csp-report", json={"csp-report": {}}, headers={"Content-Type": "application/csp-report"})
    assert response.status_code == HTTPStatus.NO_CONTENT


# Content-Security-Policy and security headers (Requirements 25.3, 25.7, 25.8)


def assert_secure_headers(response_headers: dict[str, str]) -> None:
    for name, value in EXPECTED_HEADERS.items():
        assert response_headers[name] == value
    enforced = directives(response_headers["content-security-policy"])
    assert "'unsafe-inline'" not in enforced["script-src"]
    assert "'unsafe-eval'" not in enforced["script-src"]
    assert "'unsafe-inline'" not in enforced["style-src"]
    assert enforced["script-src"] == ["'self'"]
    assert enforced["style-src"] == ["'self'"]
    assert enforced["frame-ancestors"] == ["'none'"]
    assert "content-security-policy-report-only" in response_headers


def test_the_enforced_policy_has_no_unsafe_script_or_style_sources() -> None:
    parsed = directives(enforced_policy())
    assert set(parsed["script-src"]) == {"'self'"}
    assert set(parsed["style-src"]) == {"'self'"}
    for values in parsed.values():
        assert "'unsafe-eval'" not in values
        assert "'unsafe-inline'" not in values
    assert "*" not in {value for values in parsed.values() for value in values}


def test_the_report_only_policy_is_the_enforced_one_plus_the_report_endpoint() -> None:
    assert report_only_policy("/csp-report") == f"{enforced_policy()}; report-uri /csp-report"
    assert directives(report_only_policy())["report-uri"] == ["/csp-report"]


@pytest.mark.parametrize(
    ("method", "path", "kwargs", "status"),
    [
        ("GET", "/health", {}, HTTPStatus.OK),
        ("GET", "/static/vendor/MANIFEST.json", {}, HTTPStatus.OK),
        ("GET", "/does-not-exist", {}, HTTPStatus.NOT_FOUND),
        ("POST", "/echo", {"content": b"x", "headers": {"Origin": "http://evil.example"}}, HTTPStatus.OK),
        ("GET", "/boom", {}, HTTPStatus.INTERNAL_SERVER_ERROR),
        (
            "POST",
            "/csp-report",
            {"content": b"x", "headers": {"Content-Type": "text/plain"}},
            HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
        ),
    ],
)
def test_every_answer_carries_the_security_headers(
    client: TestClient, method: str, path: str, kwargs: dict, status: int
) -> None:
    if method == "POST" and path == "/echo":
        client.cookies.set(SESSION_COOKIE, SESSION)  # a refused 403 from the CSRF layer
        status = HTTPStatus.FORBIDDEN
    response = client.request(method, path, **kwargs)
    assert response.status_code == status
    assert_secure_headers(response.headers)


def test_the_answers_of_the_limit_middleware_carry_the_headers() -> None:
    env = {MAX_BODY_ENV: str(SMALL_BODY), "DMS_MANAGER_RATE_LIMIT_HEALTH": "1/60"}
    with TestClient(build(env)) as client:
        too_large = client.post("/echo", content=b"x" * (SMALL_BODY + 1))
        assert too_large.status_code == HTTPStatus.CONTENT_TOO_LARGE
        assert_secure_headers(too_large.headers)
        assert client.get("/health").status_code == HTTPStatus.OK
        limited = client.get("/health")
        assert limited.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert_secure_headers(limited.headers)


def test_an_unhandled_error_answers_500_without_internals(client: TestClient) -> None:
    response = client.get("/boom")
    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "unexpected failure" not in response.text
    assert response.json()["code"] == "internal_error"


# Body limit (Requirement 25.6)


def test_a_declared_body_above_the_limit_gets_413_without_being_read() -> None:
    with TestClient(build({MAX_BODY_ENV: str(SMALL_BODY)})) as client:
        response = client.post("/echo", content=b"x" * (SMALL_BODY + 1))
        assert response.status_code == HTTPStatus.CONTENT_TOO_LARGE
        assert response.json()["code"] == "body_too_large"
        assert client.post("/echo", content=b"x" * SMALL_BODY).status_code == HTTPStatus.OK


def test_a_chunked_body_above_the_limit_gets_413() -> None:
    def chunks(total: int) -> Iterator[bytes]:
        for _ in range(total // 16):
            yield b"y" * 16

    with TestClient(build({MAX_BODY_ENV: str(SMALL_BODY)})) as client:
        assert client.post("/echo", content=chunks(SMALL_BODY * 4)).status_code == HTTPStatus.CONTENT_TOO_LARGE
        assert client.post("/echo", content=chunks(SMALL_BODY)).status_code == HTTPStatus.OK


def test_the_default_limit_is_one_mebibyte(client: TestClient) -> None:
    assert client.post("/echo", content=b"x" * 1024 * 1024).status_code == HTTPStatus.OK
    assert client.post("/echo", content=b"x" * (1024 * 1024 + 1)).status_code == HTTPStatus.CONTENT_TOO_LARGE


def test_an_overlong_content_length_gets_413(client: TestClient) -> None:
    response = client.post("/echo", content=b"x", headers={"Content-Length": "9" * 5000})
    assert response.status_code == HTTPStatus.CONTENT_TOO_LARGE


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("0" * 5000, HTTPStatus.OK),
        ("0" * 5000 + "1", HTTPStatus.OK),
        ("0" * 5000 + str(1024 * 1024), HTTPStatus.OK),
        ("0" * 5000 + str(1024 * 1024 + 1), HTTPStatus.CONTENT_TOO_LARGE),
    ],
)
def test_a_zero_padded_content_length_is_judged_by_its_value(
    client: TestClient, declared: str, expected: HTTPStatus
) -> None:
    assert client.post("/echo", content=b"x", headers={"Content-Length": declared}).status_code == expected


def test_a_malformed_content_length_is_a_client_error(client: TestClient) -> None:
    response = client.post("/echo", content=b"x", headers={"Content-Length": "12abc"})
    assert response.status_code in {HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY}


@pytest.mark.parametrize("value", ["0", "-1", "nope"])
def test_an_invalid_body_limit_setting_stops_the_start(value: str) -> None:
    with pytest.raises(StartupError):
        create_app({"DMS_MANAGER_SESSION_KEY": KEY, MAX_BODY_ENV: value})


# Server-Timing and the slow-request log


def _timed_app(env: dict[str, str] | None = None) -> FastAPI:
    app = build(env)

    def page() -> dict[str, bool]:
        request_timing.record_executor_call(0.25)
        request_timing.record_executor_call(0.25)
        request_timing.record_probe(0.1)
        return {"page": True}

    app.add_api_route("/ui/timed", page, methods=["GET"])
    app.add_api_route("/ui/events/timed", page, methods=["GET"])
    return app


def test_ui_responses_carry_the_server_timing_of_the_request() -> None:
    with TestClient(_timed_app()) as client:
        header = client.get("/ui/timed").headers["server-timing"]
        assert 'executor;dur=500.0;desc="2 calls"' in header
        assert "probe;dur=100.0" in header
        assert re.match(r"total;dur=\d+\.\d, ", header)
        assert "server-timing" not in client.get("/page").headers
        assert "server-timing" not in client.get("/ui/events/timed").headers


def test_a_read_request_computes_a_memoized_value_once_and_a_write_every_time() -> None:
    calls: list[int] = []
    app = build()

    def compute() -> int:
        return request_memo.once("value", lambda: calls.append(1) or len(calls))

    def page() -> dict[str, list[int]]:
        return {"seen": [compute(), compute(), compute()]}

    app.add_api_route("/ui/memo", page, methods=["GET", "POST"])
    with TestClient(app) as client:
        assert client.get("/ui/memo").json() == {"seen": [1, 1, 1]}
        assert client.get("/ui/memo").json() == {"seen": [2, 2, 2]}
        assert client.post("/ui/memo", headers={"Origin": ORIGIN, CSRF_HEADER: signed_in(client)}).json() == {
            "seen": [3, 4, 5]
        }


def test_a_request_over_the_threshold_is_logged_with_its_executor_share(caplog: pytest.LogCaptureFixture) -> None:
    with (
        caplog.at_level(logging.WARNING, logger=server_timing.log.name),
        TestClient(_timed_app({SLOW_ENV: "0.0001"})) as client,
    ):
        client.get("/ui/timed")
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert "GET /ui/timed" in messages[0]
    assert "0.50 s in 2 executor calls" in messages[0]


def test_a_request_under_the_threshold_or_with_the_log_off_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=server_timing.log.name):
        for value in ("60", "0"):
            with TestClient(_timed_app({SLOW_ENV: value})) as client:
                client.get("/ui/timed")
    assert caplog.records == []


@pytest.mark.parametrize("value", ["-1", "nope", "nan", "inf"])
def test_an_invalid_slow_request_setting_stops_the_start(value: str) -> None:
    with pytest.raises(StartupError):
        create_app({"DMS_MANAGER_SESSION_KEY": KEY, SLOW_ENV: value})


# Rate limit (Requirement 25.5)


def test_requests_above_the_limit_get_429_with_retry_after() -> None:
    with TestClient(build({"DMS_MANAGER_RATE_LIMIT_API": "3/60"})) as client:
        statuses = [client.post("/api/v1/echo").status_code for _ in range(5)]
        assert statuses == [200, 200, 200, 429, 429]
        limited = client.post("/api/v1/echo")
        assert limited.json()["code"] == "rate_limited"
        assert 1 <= int(limited.headers["retry-after"]) <= RATE_WINDOW
        assert client.get("/health").status_code == HTTPStatus.OK  # another endpoint group


def test_the_login_group_is_limited_apart_from_the_rest() -> None:
    with TestClient(build({"DMS_MANAGER_RATE_LIMIT_LOGIN": "2/60"})) as client:
        assert [client.post("/login").status_code for _ in range(3)] == [200, 200, 429]
        assert client.get("/page").status_code == HTTPStatus.OK


def test_the_limit_is_kept_per_client() -> None:
    app = build({"DMS_MANAGER_RATE_LIMIT_API": "1/60"})
    with TestClient(app, client=("10.0.0.1", 1000)) as first, TestClient(app, client=("10.0.0.2", 1000)) as second:
        assert first.post("/api/v1/echo").status_code == HTTPStatus.OK
        assert first.post("/api/v1/echo").status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert second.post("/api/v1/echo").status_code == HTTPStatus.OK


class Ticker:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_window_slides() -> None:
    ticker = Ticker()
    limiter = SlidingWindowLimiter({"api": RateRule(2, 10)}, ticker)
    assert limiter.check("a", "api") is None
    ticker.now += 4
    assert limiter.check("a", "api") is None
    assert limiter.check("a", "api") == pytest.approx(6)
    ticker.now += 6
    assert limiter.check("a", "api") is None
    assert limiter.check("a", "api") == pytest.approx(4)


def test_a_full_client_table_refuses_new_clients_and_keeps_live_counters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "MAX_TRACKED_KEYS", TRACK_LIMIT)
    ticker = Ticker()
    limiter = SlidingWindowLimiter({"api": RateRule(2, 60)}, ticker)
    assert limiter.check("active", "api") is None
    assert limiter.check("active", "api") is None
    for index in range(TRACK_LIMIT - 1):
        limiter.check(f"client-{index}", "api")
    for index in range(500):
        with pytest.raises(rate_limit.CapacityExhaustedError) as full:
            limiter.check(f"flood-{index}", "api")
        assert 1 <= full.value.retry_after <= rate_limit.MAX_RETRY_AFTER_SECONDS
    assert limiter.tracked_keys() == TRACK_LIMIT
    assert limiter.check("active", "api") == pytest.approx(60)  # the counter survived and still refuses
    ticker.now += 61
    assert limiter.check("flood-0", "api") is None  # expired counters are swept, then a new client fits


def test_the_sweep_of_a_full_table_runs_at_most_once_per_second(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "MAX_TRACKED_KEYS", TRACK_LIMIT)
    ticker = Ticker()
    limiter = SlidingWindowLimiter({"api": RateRule(2, 0.5)}, ticker)
    for index in range(TRACK_LIMIT):
        limiter.check(f"client-{index}", "api")
    ticker.now += 0.6  # all expired, but the table was never swept: the first full-table check sweeps
    assert limiter.check("new-1", "api") is None
    for index in range(TRACK_LIMIT - 1):
        assert limiter.check(f"again-{index}", "api") is None
    ticker.now += 0.6  # expired again, yet less than a second since the sweep
    with pytest.raises(rate_limit.CapacityExhaustedError):
        limiter.check("new-2", "api")
    ticker.now += 0.5
    assert limiter.check("new-2", "api") is None


def test_a_full_client_table_answers_429_with_a_capped_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "MAX_TRACKED_KEYS", TRACK_LIMIT)
    app = build({"DMS_MANAGER_RATE_LIMIT_LOGIN": "2/3600"})
    with TestClient(app, client=("198.51.100.1", 1000)) as active:
        assert active.post("/login").status_code == HTTPStatus.OK
        for index in range(TRACK_LIMIT):
            with TestClient(app, client=(f"203.0.113.{index}", 1000)) as other:
                other.get("/health")
        flooded = active.get("/page")  # a new (client, group) pair while the table is full
        assert flooded.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert 1 <= int(flooded.headers["retry-after"]) <= int(rate_limit.MAX_RETRY_AFTER_SECONDS)
        assert active.post("/login").status_code == HTTPStatus.OK  # the live login counter was not reset
        assert active.post("/login").status_code == HTTPStatus.TOO_MANY_REQUESTS  # and still refuses over budget


def test_an_internal_limiter_error_answers_429_and_is_logged_once_per_minute(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: object) -> float | None:
        raise RuntimeError("boom")

    monkeypatch.setattr(SlidingWindowLimiter, "check", broken)
    ticker = Ticker()
    app = FastAPI()
    app.add_middleware(rate_limit.RateLimitMiddleware, clock=ticker)
    with caplog.at_level(logging.ERROR, logger=rate_limit.__name__), TestClient(app) as client:
        assert [client.get("/page").status_code for _ in range(2)] == [HTTPStatus.TOO_MANY_REQUESTS] * 2
        ticker.now += 30
        assert client.get("/page").status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert len(caplog.records) == 1
        ticker.now += 31
        assert client.get("/page").status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert len(caplog.records) == 1 + 1


def test_two_addresses_of_one_ipv6_prefix_share_a_budget() -> None:
    app = build({"DMS_MANAGER_RATE_LIMIT_API": "1/60"})
    with (
        TestClient(app, client=("2001:db8:1:2::1", 1000)) as first,
        TestClient(app, client=("2001:db8:1:2:ffff::9", 1000)) as same_prefix,
        TestClient(app, client=("2001:db8:1:3::1", 1000)) as other_prefix,
    ):
        assert first.post("/api/v1/echo").status_code == HTTPStatus.OK
        assert same_prefix.post("/api/v1/echo").status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert other_prefix.post("/api/v1/echo").status_code == HTTPStatus.OK


def test_an_ipv4_mapped_address_shares_the_budget_of_its_ipv4_form() -> None:
    app = build({"DMS_MANAGER_RATE_LIMIT_API": "1/60"})
    with (
        TestClient(app, client=("::ffff:192.0.2.1", 1000)) as mapped,
        TestClient(app, client=("192.0.2.1", 1000)) as plain,
    ):
        assert mapped.post("/api/v1/echo").status_code == HTTPStatus.OK
        assert plain.post("/api/v1/echo").status_code == HTTPStatus.TOO_MANY_REQUESTS


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded"])
def test_an_untrusted_private_peer_with_proxy_headers_is_warned_about_once(
    caplog: pytest.LogCaptureFixture, header: str
) -> None:
    value = "203.0.113.7" if header == "X-Forwarded-For" else "for=203.0.113.7"
    with (
        caplog.at_level(logging.WARNING, logger=rate_limit.__name__),
        TestClient(build(), client=("172.18.0.1", 50000)) as client,
    ):
        client.get("/page")  # no header: no warning
        assert not caplog.records
        for _ in range(3):
            client.get("/page", headers={header: value})
        # the header is never trusted: the budget stays that of the peer
        assert client.get("/connection", headers={header: value}).json()["client"] == "172.18.0.1"
    warnings = [record for record in caplog.records if TRUSTED_PROXIES_ENV in record.getMessage()]
    assert len(warnings) == 1
    assert "172.18.0.1" in warnings[0].getMessage()


def test_a_trusted_proxy_or_a_public_peer_triggers_no_proxy_warning(caplog: pytest.LogCaptureFixture) -> None:
    headers = {"X-Forwarded-For": "10.1.2.3"}
    with caplog.at_level(logging.WARNING, logger=rate_limit.__name__):
        with TestClient(build({TRUSTED_PROXIES_ENV: "172.18.0.1"}), client=("172.18.0.1", 50000)) as proxied:
            proxied.get("/page", headers=headers)
        with TestClient(build(), client=("203.0.113.9", 50000)) as public:
            public.get("/page", headers=headers)
    assert not caplog.records


@pytest.mark.parametrize(
    ("path", "group"),
    [
        ("/login", "login"),
        ("/api/v1/auth/login", "login"),
        ("/api/v1/mailboxes", "api"),
        ("/health", "health"),
        ("/csp-report", "csp-report"),
        ("/static/app.css", "static"),
        ("/mailboxes", "ui"),
        ("/ui/login", "ui"),
    ],
)
def test_paths_map_to_endpoint_groups(path: str, group: str) -> None:
    assert group_of(path) == group
    assert group in DEFAULT_RULES


def test_submitting_the_login_form_counts_as_a_login_attempt() -> None:
    assert group_of("/ui/login", "POST") == "login"


@pytest.mark.parametrize("value", ["", "10", "0/60", "10/0", "-1/5", "a/b", "10/-3", "10/nan", "10/inf", "10/-inf"])
def test_an_invalid_rate_setting_is_rejected(value: str) -> None:
    with pytest.raises(RateLimitConfigError):
        rules_from_environment({"DMS_MANAGER_RATE_LIMIT_API": value})
    with pytest.raises(StartupError):
        create_app({"DMS_MANAGER_SESSION_KEY": KEY, "DMS_MANAGER_RATE_LIMIT_API": value})


def test_a_rate_setting_replaces_only_its_group() -> None:
    rules = rules_from_environment({"DMS_MANAGER_RATE_LIMIT_CSP_REPORT": "5/10"})
    assert rules["csp-report"] == RateRule(5, 10)
    assert rules["api"] == DEFAULT_RULES["api"]


# Report endpoint of the Report-Only policy


def test_a_violation_report_is_logged_without_query_strings_or_samples(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    report = {
        "csp-report": {
            "document-uri": f"{ORIGIN}/dashboard?token=secret-in-query",
            "violated-directive": "style-src-attr",
            "effective-directive": "style-src-attr",
            "blocked-uri": "inline",
            "script-sample": "alert('sample must not be logged')",
        }
    }
    with caplog.at_level(logging.WARNING):
        response = client.post("/csp-report", json=report, headers={"Content-Type": "application/csp-report"})
    assert response.status_code == HTTPStatus.NO_CONTENT
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "style-src-attr" in text
    assert "/dashboard" in text
    assert "secret-in-query" not in text
    assert "sample must not be logged" not in text


def test_a_report_in_the_reporting_api_format_is_understood(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    body = [{"type": "csp-violation", "body": {"effectiveDirective": "script-src-elem", "blockedURL": "inline"}}]
    with caplog.at_level(logging.WARNING):
        response = client.post("/csp-report", json=body, headers={"Content-Type": "application/reports+json"})
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert "script-src-elem" in " ".join(record.getMessage() for record in caplog.records)


def test_the_report_endpoint_refuses_other_content_and_large_bodies(client: TestClient) -> None:
    as_json = {"Content-Type": "application/json"}
    wrong_type = client.post("/csp-report", content=b"x", headers={"Content-Type": "text/html"})
    assert wrong_type.status_code == HTTPStatus.UNSUPPORTED_MEDIA_TYPE
    assert client.post("/csp-report", content=b"not json", headers=as_json).status_code == HTTPStatus.BAD_REQUEST
    big = b"[" + b"0," * 20000 + b"0]"
    assert client.post("/csp-report", content=big, headers=as_json).status_code == HTTPStatus.CONTENT_TOO_LARGE
    at_limit = b"[" + b" " * (MAX_REPORT_BYTES - 2) + b"]"
    assert client.post("/csp-report", content=at_limit, headers=as_json).status_code == HTTPStatus.NO_CONTENT
    over = at_limit + b" "
    assert client.post("/csp-report", content=over, headers=as_json).status_code == HTTPStatus.CONTENT_TOO_LARGE


@pytest.mark.parametrize(
    ("uri", "logged"),
    [
        ("https://user:pw@cdn.example.org:8443/lib.js?token=q1#frag", "https://cdn.example.org:8443/lib.js"),
        ("//user:pw@cdn.example.org/lib.js?token=q1", "//cdn.example.org/lib.js"),
        ("/dashboard?token=q1#frag", "/dashboard"),
        ("https://[broken", "[unparsable]"),
    ],
)
def test_a_reported_url_is_logged_without_credentials_query_or_fragment(
    client: TestClient, caplog: pytest.LogCaptureFixture, uri: str, logged: str
) -> None:
    report = {"csp-report": {"effective-directive": "script-src-elem", "blocked-uri": uri, "document-uri": uri}}
    with caplog.at_level(logging.WARNING):
        response = client.post("/csp-report", json=report, headers={"Content-Type": "application/csp-report"})
    assert response.status_code == HTTPStatus.NO_CONTENT
    text = " ".join(record.getMessage() for record in caplog.records)
    assert f"blocked={logged} document={logged}" in text
    for secret in ("user", "pw", "q1", "frag"):
        assert secret not in text


# Route budgets (rate_limit dependency)
def limited_app(spec: str = "2/minute") -> FastAPI:
    app = build()
    errors.install(app)
    app.add_api_route(
        "/ui/budgeted", lambda: {"ok": True}, methods=["POST"], dependencies=[Depends(route_rate_limit(spec))]
    )
    app.add_api_route(
        "/ui/other", lambda: {"ok": True}, methods=["POST"], dependencies=[Depends(route_rate_limit(spec))]
    )
    return app


def test_a_route_budget_answers_429_in_the_api_error_format_with_retry_after() -> None:
    with TestClient(limited_app()) as client:
        assert [client.post("/ui/budgeted").status_code for _ in range(2)] == [HTTPStatus.OK] * 2
        limited = client.post("/ui/budgeted")
    assert limited.status_code == HTTPStatus.TOO_MANY_REQUESTS
    body = limited.json()
    assert body["code"] == "rate_limited"
    assert set(body) == {"code", "message", "correlation_id"}
    assert limited.headers["x-correlation-id"] == body["correlation_id"]
    assert 1 <= int(limited.headers["retry-after"]) <= RATE_WINDOW


def test_a_route_budget_counts_per_route_and_per_client_bucket() -> None:
    app = limited_app()
    with (
        TestClient(app, client=("203.0.113.1", 1000)) as first,
        TestClient(app, client=("203.0.113.2", 1000)) as second,
        TestClient(app, client=("2001:db8:1:2::1", 1000)) as v6_one,
        TestClient(app, client=("2001:db8:1:2:ffff::9", 1000)) as v6_other,
    ):
        assert [first.post("/ui/budgeted").status_code for _ in range(3)][-1] == HTTPStatus.TOO_MANY_REQUESTS
        assert first.post("/ui/other").status_code == HTTPStatus.OK  # another route owns its window
        assert second.post("/ui/budgeted").status_code == HTTPStatus.OK  # another client bucket
        assert [v6_one.post("/ui/budgeted").status_code for _ in range(2)] == [HTTPStatus.OK] * 2
        assert v6_other.post("/ui/budgeted").status_code == HTTPStatus.TOO_MANY_REQUESTS  # same /64


def test_a_route_budget_starts_empty_in_a_new_application() -> None:
    for _ in range(2):
        with TestClient(limited_app("1/minute")) as client:
            assert client.post("/ui/budgeted").status_code == HTTPStatus.OK


def test_the_route_budget_window_slides() -> None:
    ticker = Ticker()
    app = build()
    errors.install(app)

    def slide() -> dict[str, bool]:
        return {"ok": True}

    app.add_api_route(
        "/ui/slide", slide, methods=["POST"], dependencies=[Depends(route_rate_limit("1/minute", clock=ticker))]
    )
    with TestClient(app) as client:
        assert client.post("/ui/slide").status_code == HTTPStatus.OK
        assert client.post("/ui/slide").status_code == HTTPStatus.TOO_MANY_REQUESTS
        ticker.now += RATE_WINDOW + 1
        assert client.post("/ui/slide").status_code == HTTPStatus.OK


def test_a_full_route_table_refuses_a_new_client_and_keeps_live_counters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "MAX_TRACKED_KEYS", 1)
    app = limited_app("1/minute")
    with TestClient(app, client=("203.0.113.1", 1000)) as first, TestClient(app, client=("203.0.113.2", 1000)) as new:
        assert first.post("/ui/budgeted").status_code == HTTPStatus.OK
        refused = new.post("/ui/budgeted")
        assert refused.status_code == HTTPStatus.TOO_MANY_REQUESTS
        assert 1 <= int(refused.headers["retry-after"]) <= RATE_WINDOW
        assert first.post("/ui/budgeted").status_code == HTTPStatus.TOO_MANY_REQUESTS


def test_an_invalid_route_budget_fails_at_registration() -> None:
    for spec in ("0/minute", "5/min", "5 /minute", "05/minute", ""):
        with pytest.raises(ValueError, match="invalid rate limit"):
            route_rate_limit(spec)


API_BUDGETS = {
    (system_api, "POST", "/backups/restore"): "3/minute",
    (system_api, "POST", "/import/dms-objects"): "3/minute",
    (system_api, "POST", "/import/management-data"): "3/minute",
    (system_api, "POST", "/backups"): "10/minute",
    (system_api, "GET", "/export"): "10/minute",
    (system_api, "POST", "/diagnostics/dns"): "10/minute",
    (system_api, "POST", "/diagnostics/tls"): "10/minute",
    (system_api, "POST", "/compatibility/detect"): "10/minute",
    (changes_api, "DELETE", "/change-sets/{change_set_id}"): "60/minute",
    (changes_api, "POST", "/change-sets/{change_set_id}/apply"): "10/minute",
    (changes_api, "POST", "/change-sets/{change_set_id}/rebase"): "10/minute",
    (changes_api, "POST", "/change-sets/{change_set_id}/recheck"): "10/minute",
    (drift_api, "POST", "/drift/adopt"): "10/minute",
    (drift_api, "POST", "/drift/keep"): "10/minute",
    (drift_api, "POST", "/drift/restore"): "10/minute",
    (system_view, "POST", "/system/backup/restore"): "3/minute",
    (system_view, "POST", "/system/backup"): "10/minute",
    (system_view, "POST", "/system/services"): "60/minute",
    (domains_view, "POST", "/domains/dkim-generate"): "5/minute",
    (onboarding_view, "POST", "/setup/activation/postmaster-login"): "5/minute",
    (domains_view, "POST", "/domains/dns-refresh"): "10/minute",
    (domains_view, "POST", "/domains/dkim-recheck"): "10/minute",
    (domains_view, "POST", "/domains/spf-recheck"): "10/minute",
    (domains_view, "POST", "/domains/spf-build"): "10/minute",
    (changes_view, "POST", "/changes/{change_set_id}/confirm"): "10/minute",
    (changes_view, "POST", "/changes/{change_set_id}/rebase"): "10/minute",
    (changes_view, "POST", "/changes/{change_set_id}/recheck"): "10/minute",
    (changes_view, "POST", "/changes/{change_set_id}/reverify"): "10/minute",
    (changes_view, "POST", "/changes/deviations/adopt"): "10/minute",
    (changes_view, "POST", "/changes/deviations/keep"): "10/minute",
    (changes_view, "POST", "/changes/deviations/restore"): "10/minute",
    (ip_enrichment_view, "POST", "/ip-enrichment"): "60/minute",
}
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def route_budgets() -> dict[tuple[object, str, str], str | None]:
    found: dict[tuple[object, str, str], str | None] = {}
    for module in {key[0] for key in API_BUDGETS}:
        for route in module.router.routes:
            if not isinstance(route, APIRoute):
                continue
            specs = [getattr(dep.dependency, SPEC_ATTRIBUTE, None) for dep in route.dependencies]
            spec = next((item for item in specs if item), None)
            for method in route.methods:
                found[module, method, route.path] = spec
    return found


def test_every_listed_route_carries_its_budget() -> None:
    found = route_budgets()
    for key, spec in API_BUDGETS.items():
        assert found.get(key) == spec, key


def test_event_stream_starts_have_no_route_budget_so_page_loads_from_one_address_are_not_refused() -> None:
    route = next(r for r in events_api.router.routes if isinstance(r, APIRoute) and r.path == "/ui/events")
    assert not any(getattr(dep.dependency, SPEC_ATTRIBUTE, None) for dep in route.dependencies)
    world = build_world()
    api = world.signed_in()
    world.app.state.event_bus.close()
    try:
        answers = [api.client.get("/ui/events") for _ in range(60)]
    finally:
        api.client.close()
        world.services.shutdown()
    assert {a.status_code for a in answers} == {HTTPStatus.SERVICE_UNAVAILABLE}


def test_a_mutating_route_in_a_budgeted_module_needs_a_budget_or_an_exemption() -> None:
    unbudgeted = {
        (module.__name__, method, path)
        for (module, method, path), spec in route_budgets().items()
        if spec is None and method in MUTATING and (module, method, path) not in API_BUDGETS
    }
    assert unbudgeted == UNBUDGETED_MUTATING_ROUTES


UNBUDGETED_MUTATING_ROUTES = {
    ("app.api.v1.changes", "POST", "/change-sets"),
    ("app.api.v1.changes", "POST", "/change-sets/{change_set_id}/changes"),
    ("app.api.v1.changes", "POST", "/change-sets/{change_set_id}/passwords"),
    ("app.api.v1.changes", "PUT", "/change-sets/{change_set_id}/changes/{item_id}"),
    ("app.api.v1.changes", "DELETE", "/change-sets/{change_set_id}/changes/{item_id}"),
    ("app.api.v1.changes", "POST", "/change-sets/{change_set_id}/review"),
    ("app.api.v1.drift", "POST", "/drift/initialize"),
    ("app.web.views.changes", "POST", "/changes/{change_set_id}/prepare"),
    ("app.web.views.changes", "POST", "/changes/{change_set_id}/discard"),
    ("app.web.views.changes", "POST", "/changes/{change_set_id}/discard-items"),
    ("app.web.views.changes", "POST", "/changes/starting-point"),
    ("app.web.views.domains", "POST", "/domains/add"),
    ("app.web.views.domains", "POST", "/domains/remove"),
    ("app.web.views.onboarding", "POST", "/setup/identity"),
    ("app.web.views.onboarding", "POST", "/setup/tls"),
    ("app.web.views.onboarding", "POST", "/setup/recovery/export"),
    ("app.web.views.onboarding", "POST", "/setup/recovery/confirm"),
    ("app.web.views.onboarding", "POST", "/setup/activate"),
    ("app.web.views.onboarding", "POST", "/setup/activation/retry"),
    ("app.web.views.onboarding", "POST", "/setup/cancel"),
    ("app.web.views.onboarding", "POST", "/setup/take-over"),
}
