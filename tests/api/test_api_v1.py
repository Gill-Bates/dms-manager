#!/usr/bin/env python3
#
# tests/api/test_api_v1.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Management_API /api/v1: error format, permissions, simulation marks, areas, change flow, documentation.

The 500 ms requirement (Requirement 30.3) is measured by `tools/api_performance.py`, not here: a timing
assertion in the regular suite would depend on the machine that happens to run it.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any

import api_performance
import pytest
from fastapi.testclient import TestClient

from app.adapters.base import Availability
from app.adapters.simulated import SimulatedDmsAdapter
from app.api.v1 import TAGS
from app.auth.roles import Role
from app.container import ServiceParts
from app.db.sqlite.connection import Database
from app.db.sqlite.schema import initialize_schema
from app.main import create_app
from app.metrics.tsdb import MetricStore
from app.middleware.body_limit import DEFAULT_MAX_BODY_BYTES
from app.schemas.capabilities import Capability
from app.security.crypto import EncryptionKey, KeyRing
from app.services.backup import BackupConfig, BackupService
from app.services.dms_views import MAX_LOG_LINES, MAX_LOG_PAGE, mask_secrets
from app.services.readiness import ReadinessFacts, connection
from app.startup import StartupError
from tests.api.support import API, KEY, LOGIN, ORIGIN, SIMULATED_HEADER, Api, ApiWorld, build_world
from tests.conftest import KEY_TEXT

CORRELATION_HEADER = "x-correlation-id"
MAILBOXES = 50
DOMAINS = 5
ALIASES = 200
EXPECTED_AREAS = {
    "domains",
    "mailboxes",
    "aliases",
    "quotas",
    "dkim",
    "dns-diagnostics",
    "rspamd",
    "spam-learning",
    "filter-rules",
    "mail-queue",
    "logs",
    "monitoring",
    "services",
    "change-sets",
    "drift",
    "users",
    "backup",
    "system",
    "compatibility",
}
CHANGE_SETS_SQL = "SELECT * FROM change_sets"
AUDIT_SQL = "SELECT * FROM audit_log ORDER BY id"
USERS_SQL = "SELECT name, role FROM app_users ORDER BY name"
SNAPSHOTS_SQL = "SELECT * FROM desired_state_snapshots ORDER BY revision"
ANNA = "anna@example.org"
BOB = "bob@example.org"
QUOTA = "mailbox.anna@example.org.quota"
TEST_LOGIN_TEXT = "A long enough passphrase 1"
NEW_QUOTA = 4096
EDITED_QUOTA = 20
BASELINE_AND_APPLY = 2
SAMPLER_WAIT_SECONDS = 10.0
LOG_TOTAL = 603
SPAM_RULES = {
    "allow": {"score": -10, "entries": [{"kind": "sender", "value": "Friend@Example.org"}]},
    "block": {
        "score": 8.5,
        "entries": [{"kind": "ip", "value": "192.0.2.0/24"}, {"kind": "domain", "value": "x.test"}],
    },
}


@pytest.fixture
def world() -> ApiWorld:
    return build_world(
        {ANNA: None, BOB: 1000},
        users={"clerk": Role.OPERATOR, "viewer": Role.READ_ONLY},
    )


def initialize(api: Api) -> None:
    digest = api.get("/drift/baseline").json()["digest"]
    assert api.post("/drift/initialize", {"digest": digest}).status_code == HTTPStatus.OK


def assert_unified(answer: Any, status: HTTPStatus, code: str) -> dict[str, Any]:
    body = answer.json()
    assert answer.status_code == status, body
    assert body["code"] == code
    assert body["message"]
    assert body["correlation_id"] == answer.headers[CORRELATION_HEADER]
    return body


def test_an_unauthenticated_call_is_answered_with_the_unified_error(world: ApiWorld) -> None:
    assert_unified(world.client().get("/mailboxes"), HTTPStatus.UNAUTHORIZED, "unauthenticated")


def test_an_unknown_route_and_a_wrong_method_use_the_unified_error(admin: Api) -> None:
    assert_unified(admin.get("/nothing-here"), HTTPStatus.NOT_FOUND, "not_found")
    assert_unified(admin.delete("/mailboxes"), HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed")


def test_a_schema_violation_is_422_with_a_machine_readable_description_and_no_input_value(admin: Api) -> None:
    needle = "sup3r-secret-value"
    answer = admin.post("/change-sets/1/passwords", {"address": "not-an-address", "password": needle, "extra": 1})

    body = assert_unified(answer, HTTPStatus.UNPROCESSABLE_CONTENT, "validation_error")
    errors = body["details"]["errors"]
    assert {tuple(item["loc"]) for item in errors} >= {("body", "address"), ("body", "extra")}
    assert all(set(item) == {"loc", "msg", "type"} for item in errors)
    assert needle not in answer.text


def test_each_correlation_id_is_unique(admin: Api) -> None:
    first = admin.get("/nothing-here").json()["correlation_id"]
    second = admin.get("/nothing-here").json()["correlation_id"]

    assert first != second


def test_a_conflict_is_409_and_a_missing_object_is_404(admin: Api) -> None:
    missing = admin.get("/change-sets/999")
    assert_unified(missing, HTTPStatus.NOT_FOUND, "change_set_not_found")

    created = admin.post("/change-sets").json()["id"]
    assert admin.delete(f"/change-sets/{created}").status_code == HTTPStatus.OK
    assert_unified(
        admin.post(f"/change-sets/{created}/changes", {"key": QUOTA, "value": 5}),
        HTTPStatus.CONFLICT,
        "status_conflict",
    )


def test_a_read_only_user_gets_403_for_staging_and_nothing_changes(world: ApiWorld) -> None:
    viewer = world.signed_in("viewer")
    before = (world.rows(CHANGE_SETS_SQL), world.adapter.state.snapshot())

    answer = viewer.post("/change-sets")

    assert_unified(answer, HTTPStatus.FORBIDDEN, "forbidden")
    assert (world.rows(CHANGE_SETS_SQL), world.adapter.state.snapshot()) == before
    assert viewer.get("/mailboxes").status_code == HTTPStatus.OK


def test_an_operator_cannot_apply_and_the_set_stays_as_it_was(world: ApiWorld, admin: Api) -> None:
    initialize(admin)
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    package = admin.post(f"/change-sets/{change_set}/review").json()
    confirmation = {
        "content_digest": package["change_set"]["content_digest"],
        "base_revision": package["change_set"]["base_revision"],
        "plan_id": package["plan"]["plan_id"],
    }
    clerk = world.signed_in("clerk")
    snapshot = world.adapter.state.snapshot()

    answer = clerk.post(f"/change-sets/{change_set}/apply", confirmation)

    assert_unified(answer, HTTPStatus.FORBIDDEN, "forbidden")
    assert world.adapter.state.snapshot() == snapshot
    assert admin.get(f"/change-sets/{change_set}").json()["status"] == "in_review"


def test_user_administration_without_the_permission_changes_nothing(world: ApiWorld) -> None:
    clerk = world.signed_in("clerk")
    before = world.rows(USERS_SQL)

    created = clerk.post(
        "/users", {"name": "mallory", "password": LOGIN, "role": "administrator", "reauth_password": LOGIN}
    )
    promoted = clerk.put("/users/2/role", {"role": "administrator", "reauth_password": LOGIN})
    audit = clerk.get("/audit")

    for answer in (created, promoted, audit):
        assert_unified(answer, HTTPStatus.FORBIDDEN, "forbidden")
    assert world.rows(USERS_SQL) == before


def test_a_session_call_without_the_csrf_token_is_403_and_changes_nothing(world: ApiWorld, admin: Api) -> None:
    answer = admin.client.post(f"{API}/change-sets", headers={"Origin": ORIGIN})

    assert_unified(answer, HTTPStatus.FORBIDDEN, "csrf_failed")
    assert world.rows(CHANGE_SETS_SQL) == []


def test_the_audit_period_needs_a_time_zone(admin: Api) -> None:
    assert_unified(admin.get("/audit?since=2026-01-01T00:00:00"), HTTPStatus.UNPROCESSABLE_CONTENT, "invalid_time")
    assert_unified(admin.get("/audit?until=2026-01-01"), HTTPStatus.UNPROCESSABLE_CONTENT, "invalid_time")
    zoned = admin.get("/audit?since=2026-01-01T00:00:00%2B02:00&until=2099-01-01T00:00:00Z")
    assert zoned.status_code == HTTPStatus.OK


def test_the_audit_is_paged_by_keyset_without_losing_entries(admin: Api) -> None:
    everything = admin.get("/audit").json()
    assert everything["next_after_id"] is None
    paged: list[int] = []
    after = None
    while True:
        page = admin.get("/audit?limit=1" + ("" if after is None else f"&after_id={after}")).json()
        paged.extend(entry["id"] for entry in page["items"])
        after = page["next_after_id"]
        if after is None:
            break
    assert paged == [entry["id"] for entry in everything["items"]]
    assert admin.get("/audit?limit=0").status_code == HTTPStatus.UNPROCESSABLE_CONTENT


def test_a_security_critical_change_needs_the_re_authentication(world: ApiWorld, admin: Api) -> None:
    without = admin.post("/users", {"name": "newbie", "password": LOGIN, "role": "operator"})
    wrong = admin.post(
        "/users", {"name": "newbie", "password": LOGIN, "role": "operator", "reauth_password": "wrong password!"}
    )
    right = admin.post("/users", {"name": "newbie", "password": LOGIN, "role": "operator", "reauth_password": LOGIN})

    assert_unified(without, HTTPStatus.FORBIDDEN, "reauth_required")
    assert_unified(wrong, HTTPStatus.FORBIDDEN, "reauth_failed")
    assert right.status_code == HTTPStatus.CREATED
    assert [row["name"] for row in world.rows(USERS_SQL)].count("newbie") == 1


def test_the_last_administrator_cannot_be_deactivated(admin: Api) -> None:
    assert_unified(admin.put("/users/1/active", {"active": False}), HTTPStatus.CONFLICT, "last_administrator")


def test_a_deactivated_user_is_reactivated_only_with_the_re_authentication(admin: Api) -> None:
    created = admin.post("/users", {"name": "newbie", "password": LOGIN, "role": "operator", "reauth_password": LOGIN})
    user_id = created.json()["id"]
    assert admin.put(f"/users/{user_id}/active", {"active": False}).status_code == HTTPStatus.NO_CONTENT
    without = admin.put(f"/users/{user_id}/active", {"active": True})
    wrong = admin.put(f"/users/{user_id}/active", {"active": True, "reauth_password": "wrong password!"})
    right = admin.put(f"/users/{user_id}/active", {"active": True, "reauth_password": LOGIN})
    assert_unified(without, HTTPStatus.FORBIDDEN, "reauth_required")
    assert_unified(wrong, HTTPStatus.FORBIDDEN, "reauth_failed")
    assert right.status_code == HTTPStatus.NO_CONTENT


def test_an_unknown_tls_mode_is_a_validation_error_and_the_known_modes_pass_validation(
    world: ApiWorld, admin: Api
) -> None:
    viewer = world.signed_in("viewer")

    def post(api: Api, mode: str) -> Any:
        endpoint = {"service": "smtp", "host": "mail.example.org", "port": 25, "mode": mode}
        return api.post("/diagnostics/tls", {"domain": "example.org", "endpoints": [endpoint]})

    assert_unified(post(admin, "invalid"), HTTPStatus.UNPROCESSABLE_CONTENT, "validation_error")
    for mode in ("implicit", "smtp-starttls", "imap-starttls"):
        # A read-only user passes validation and is refused before any network probe.
        assert_unified(post(viewer, mode), HTTPStatus.FORBIDDEN, "forbidden")


def test_login_sets_a_hardened_session_cookie_and_logout_ends_the_session(world: ApiWorld) -> None:
    api = world.client()
    answer = api.login("root")

    cookie = next(value for value in answer.headers.get_list("set-cookie") if value.startswith("dms_session="))
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert api.get("/me").json()["name"] == "root"

    assert api.post("/auth/logout").status_code == HTTPStatus.NO_CONTENT
    assert_unified(api.get("/me"), HTTPStatus.UNAUTHORIZED, "unauthenticated")


def test_logout_with_an_api_key_and_a_session_cookie_ends_the_session(world: ApiWorld, admin: Api) -> None:
    key = admin.post("/api-keys", {"role": "operator", "label": "automation", "reauth_password": LOGIN}).json()["key"]
    session = world.client()
    session.login("root")
    stale = dict(session.client.cookies)

    answer = session.post("/auth/logout", headers={"Authorization": f"Bearer {key}"})

    assert answer.status_code == HTTPStatus.NO_CONTENT
    replay = world.client()
    for name, value in stale.items():
        replay.client.cookies.set(name, value)
    assert_unified(replay.get("/me"), HTTPStatus.UNAUTHORIZED, "unauthenticated")


def test_api_bootstrap_session_is_limited_until_password_change(world: ApiWorld) -> None:
    world.services.database.execute("UPDATE app_users SET must_change_password = 1 WHERE name = 'root'")
    api = world.client()

    login = api.login("root", LOGIN)
    assert login.status_code == HTTPStatus.OK
    assert login.json()["must_change_password"] is True
    assert api.get("/users").status_code == HTTPStatus.PRECONDITION_REQUIRED
    assert api.get("/me").json()["must_change_password"] is True

    changed = api.post("/me/complete-required-change", {"new_password": "New administrator password 1"})
    assert changed.status_code == HTTPStatus.NO_CONTENT
    assert_unified(api.get("/me"), HTTPStatus.UNAUTHORIZED, "unauthenticated")

    assert api.login("root", "New administrator password 1").json()["must_change_password"] is False
    assert_unified(api.login("root", LOGIN), HTTPStatus.UNAUTHORIZED, "invalid_credentials")


def test_a_wrong_password_is_401_and_repeated_failures_lock_with_retry_after(world: ApiWorld) -> None:
    api = world.client()
    for _ in range(5):
        assert_unified(api.login("root", "wrong password!!"), HTTPStatus.UNAUTHORIZED, "invalid_credentials")

    locked = api.login("root")

    assert_unified(locked, HTTPStatus.TOO_MANY_REQUESTS, "locked")
    assert int(locked.headers["retry-after"]) > 0


def test_an_api_key_authenticates_without_a_session_and_without_csrf(world: ApiWorld, admin: Api) -> None:
    created = admin.post("/api-keys", {"role": "operator", "label": "automation", "reauth_password": LOGIN})
    assert created.status_code == HTTPStatus.CREATED
    key = created.json()["key"]
    automation = world.client()
    headers = {"Authorization": f"Bearer {key}"}

    assert automation.get("/me", headers=headers).json()["kind"] == "api_key"
    assert automation.client.post(f"{API}/change-sets", headers=headers).status_code == HTTPStatus.CREATED
    assert_unified(
        automation.get("/me", headers={"Authorization": "Bearer dmsk_wrong"}),
        HTTPStatus.UNAUTHORIZED,
        "unauthenticated",
    )
    listed = admin.get("/api-keys").text
    assert key not in listed
    assert "hash" not in listed


def test_an_api_key_cannot_re_authenticate_security_critical_changes(world: ApiWorld, admin: Api) -> None:
    key = admin.post("/api-keys", {"role": "administrator", "reauth_password": LOGIN}).json()["key"]

    answer = world.client().client.post(
        f"{API}/users",
        json={"name": "viaKey", "password": LOGIN, "role": "operator", "reauth_password": LOGIN},
        headers={"Authorization": f"Bearer {key}"},
    )

    assert_unified(answer, HTTPStatus.FORBIDDEN, "reauth_unavailable")
    assert all(row["name"] != "viaKey" for row in world.rows(USERS_SQL))


DMS_BACKED = [
    "/domains",
    "/mailboxes",
    "/aliases",
    "/quotas",
    "/services",
    "/capabilities",
    "/rspamd/statistics",
    "/logs/smtp",
    "/dkim/example.org",
    "/system/status",
    "/compatibility",
    "/drift/state",
    "/dashboard/tiles",
    "/export",
]
NOT_DMS_BACKED = ["/me", "/users", "/roles", "/api-keys", "/audit", "/change-sets"]


@pytest.mark.parametrize("path", DMS_BACKED)
def test_a_dms_backed_answer_is_marked_simulated_in_header_and_body(admin: Api, path: str) -> None:
    answer = admin.get(path)

    assert answer.status_code == HTTPStatus.OK, answer.text
    assert answer.headers[SIMULATED_HEADER] == "true"
    body = answer.json()
    if isinstance(body, dict) and "simulated" in body:
        assert body["simulated"] is True


@pytest.mark.parametrize("path", NOT_DMS_BACKED)
def test_an_answer_about_management_data_carries_no_simulation_mark(admin: Api, path: str) -> None:
    answer = admin.get(path)

    assert answer.status_code == HTTPStatus.OK
    assert SIMULATED_HEADER not in answer.headers


def test_review_and_apply_answers_are_marked_and_an_error_of_a_marked_route_keeps_the_mark(admin: Api) -> None:
    initialize(admin)
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})

    review = admin.post(f"/change-sets/{change_set}/review")
    refused = admin.post(
        f"/change-sets/{change_set}/apply", {"content_digest": "x", "base_revision": 1, "plan_id": "y"}
    )

    assert review.headers[SIMULATED_HEADER] == "true"
    assert review.json()["plan"]["simulated"] is True
    assert refused.status_code == HTTPStatus.CONFLICT
    assert refused.headers[SIMULATED_HEADER] == "true"


def big_world() -> ApiWorld:
    mailboxes = {f"user{n:02d}@d{n % DOMAINS}.example.org": (n + 1) * 1000 for n in range(MAILBOXES)}
    world = build_world(mailboxes)
    for number in range(ALIASES):
        domain = f"d{number % DOMAINS}.example.org"
        target = f"user{number % MAILBOXES:02d}@d{(number % MAILBOXES) % DOMAINS}.example.org"
        world.adapter.state.aliases[("address", f"alias{number:03d}@{domain}")] = [target]
    world.refresh()
    return world


def test_the_lists_answer_completely_for_50_mailboxes_5_domains_and_200_aliases() -> None:
    api = big_world().signed_in()

    domains = api.get("/domains").json()
    mailboxes = api.get("/mailboxes").json()
    aliases = api.get("/aliases").json()
    quotas = api.get("/quotas").json()

    assert domains["total"] == DOMAINS
    assert mailboxes["total"] == MAILBOXES
    assert aliases["total"] == ALIASES
    assert quotas["total"] == MAILBOXES
    assert {item["name"] for item in domains["items"]} == {f"d{n}.example.org" for n in range(DOMAINS)}
    assert {item["quota"]["limit_bytes"] for item in mailboxes["items"]} == {(n + 1) * 1000 for n in range(MAILBOXES)}
    assert len({item["source"] for item in aliases["items"]}) == ALIASES
    assert all(set(item) == {"address", "limit_bytes"} for item in quotas["items"])


def test_no_answer_contains_a_password_or_a_hash(admin: Api) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    staged = admin.post(f"/change-sets/{change_set}/passwords", {"address": ANNA, "password": TEST_LOGIN_TEXT})
    assert staged.status_code == HTTPStatus.CREATED

    seen = [
        staged.text,
        admin.get(f"/change-sets/{change_set}").text,
        admin.get(f"/change-sets/{change_set}/diff").text,
        admin.get("/mailboxes").text,
        admin.get("/audit").text,
    ]

    for text in seen:
        assert TEST_LOGIN_TEXT not in text
        assert "$6$" not in text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/quotas/anna@example.org/usage", None),
        ("POST", "/spam/training", {"message": "Subject: x", "verdict": "spam"}),
        ("GET", "/filter-rules", None),
        ("GET", "/spam/rules", None),
        ("PUT", "/spam/rules", SPAM_RULES),
    ],
)
def test_functions_without_an_integration_path_answer_501_not_supported_without_execution(
    world: ApiWorld, admin: Api, method: str, path: str, body: dict | None
) -> None:
    executed = list(world.adapter.executed)

    answer = admin.request(method, path, json=body)

    problem = assert_unified(answer, HTTPStatus.NOT_IMPLEMENTED, "not_supported")
    assert problem["message"].startswith("unsupported")
    assert world.adapter.executed == executed


def test_the_unsupported_answer_names_the_capability_evidence(admin: Api) -> None:
    details = admin.get("/quotas/anna@example.org/usage").json()["details"]
    assert details["capability"]["capability"] == "quota_usage"
    assert details["simulated"] is True


QUEUE_FIELDS = {
    "simulated",
    "capability",
    "state",
    "reason",
    "stale",
    "measured_at",
    "age_seconds",
    "refresh_interval_seconds",
    "stale_after_seconds",
    "scope",
    "total",
    "deferred",
    "active",
    "hold",
}


def test_the_mail_queue_answers_counts_with_state_time_and_scope(admin: Api) -> None:
    body = admin.get("/mail-queue").json()
    assert set(body) == QUEUE_FIELDS
    assert body["state"] == "zero"
    assert (body["total"], body["deferred"], body["active"], body["hold"]) == (0, 0, 0, 0)
    assert body["scope"] == "combined"
    assert body["stale"] is False
    assert body["measured_at"] is not None
    assert body["capability"]["capability"] == "mail_queue_read"
    assert body["capability"]["evidence"] == "verified"


def test_a_backlog_is_known_with_exact_counts(world: ApiWorld, admin: Api) -> None:
    world.adapter.state.queue = (5, 3, 1, 1)
    body = admin.get("/mail-queue").json()
    assert body["state"] == "known"
    assert (body["total"], body["deferred"], body["active"], body["hold"]) == (5, 3, 1, 1)


def test_an_unreadable_queue_is_unknown_and_never_zero(world: ApiWorld, admin: Api) -> None:
    world.adapter.state.queue = None
    body = admin.get("/mail-queue").json()
    assert body["state"] == "unknown"
    assert body["reason"] is not None
    assert (body["total"], body["deferred"], body["active"], body["hold"]) == (None, None, None, None)


def test_an_unsupported_queue_read_answers_501_with_the_capability(world: ApiWorld, admin: Api) -> None:
    world.adapter.set_capability(Capability.MAIL_QUEUE_READ, Availability.UNAVAILABLE)
    problem = assert_unified(admin.get("/mail-queue"), HTTPStatus.NOT_IMPLEMENTED, "not_supported")
    assert problem["details"]["capability"]["capability"] == "mail_queue_read"


def test_the_mail_queue_offers_no_route_that_changes_it(admin: Api) -> None:
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        answer = admin.request(method, "/mail-queue", json={})
        assert answer.status_code in {HTTPStatus.METHOD_NOT_ALLOWED, HTTPStatus.NOT_FOUND}, method


def test_training_needs_the_operational_action_permission(world: ApiWorld) -> None:
    viewer = world.signed_in("viewer")

    assert_unified(
        viewer.post("/spam/training", {"message": "Subject: x", "verdict": "ham"}), HTTPStatus.FORBIDDEN, "forbidden"
    )


def _verify_spam_functions(world: ApiWorld) -> None:
    for capability in (Capability.SPAM_RULES, Capability.SPAM_TRAINING):
        world.adapter.set_capability(capability, Availability.AVAILABLE)


def test_the_lists_are_replaced_normalized_and_read_back_as_filter_rules(world: ApiWorld, admin: Api) -> None:
    _verify_spam_functions(world)
    applied = admin.put("/spam/rules", SPAM_RULES)
    assert applied.status_code == HTTPStatus.OK, applied.text
    assert applied.json()["applied"] is True
    assert applied.json()["entries"] == len(SPAM_RULES["allow"]["entries"]) + len(SPAM_RULES["block"]["entries"])
    rules = admin.get("/spam/rules").json()
    assert rules["allow"] == {"score": -10.0, "entries": [{"kind": "sender", "value": "friend@example.org"}]}
    assert rules["loaded_symbols"] == rules["expected_symbols"]
    rows = admin.get("/filter-rules").json()["items"]
    assert {(row["list"], row["kind"], row["value"], row["score"], row["loaded"]) for row in rows} == {
        ("allow", "sender", "friend@example.org", -10.0, True),
        ("block", "ip", "192.0.2.0/24", 8.5, True),
        ("block", "domain", "x.test", 8.5, True),
    }


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rules: rules["allow"]["entries"].append({"kind": "ip", "value": "192.0.2.5/24"}),
        lambda rules: rules["allow"]["entries"].append({"kind": "sender", "value": "not an address"}),
        lambda rules: rules["allow"]["entries"].extend([rules["allow"]["entries"][0]] * 1),
        lambda rules: rules["block"].update(entries=[{"kind": "domain", "value": f"d{n}.test"} for n in range(1001)]),
        lambda rules: rules["allow"].update(score=51),
    ],
    ids=["host bits", "bad sender", "duplicate", "too many entries", "score out of range"],
)
def test_a_refused_list_change_is_422_and_changes_nothing(world: ApiWorld, admin: Api, mutate: Any) -> None:
    _verify_spam_functions(world)
    rules = json.loads(json.dumps(SPAM_RULES))
    mutate(rules)
    executed = list(world.adapter.executed)
    assert admin.put("/spam/rules", rules).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.adapter.executed == executed


def test_changing_the_lists_needs_the_settings_permission_and_reading_needs_view(world: ApiWorld) -> None:
    _verify_spam_functions(world)
    clerk = world.signed_in("clerk")
    assert_unified(clerk.put("/spam/rules", SPAM_RULES), HTTPStatus.FORBIDDEN, "forbidden")
    assert clerk.get("/spam/rules").status_code == HTTPStatus.OK


def test_a_verified_training_is_accepted_and_the_message_stays_out_of_the_audit_log(
    world: ApiWorld, admin: Api
) -> None:
    _verify_spam_functions(world)
    message = "From: secret@example.org\n\nsecret-body\n"
    assert admin.post("/spam/training", {"message": message, "verdict": "spam"}).status_code == HTTPStatus.NO_CONTENT
    assert world.adapter.state.trained["spam"] == 1
    assert "secret" not in admin.get("/audit").text


def test_a_near_limit_multi_line_training_message_passes_the_body_limit(world: ApiWorld, admin: Api) -> None:
    _verify_spam_functions(world)
    message = "Subject: x\r\n" + "line\r\n" * ((1024 * 1024 - 20) // 6)
    assert len(json.dumps(message)) > DEFAULT_MAX_BODY_BYTES
    assert admin.post("/spam/training", {"message": message, "verdict": "ham"}).status_code == HTTPStatus.NO_CONTENT
    too_long = message + "x" * 2000
    assert (
        admin.post("/spam/training", {"message": too_long, "verdict": "ham"}).status_code
        == HTTPStatus.UNPROCESSABLE_ENTITY
    )


def test_the_capability_list_names_evidence_and_availability_for_every_capability(admin: Api) -> None:
    items = admin.get("/capabilities").json()["items"]

    assert len(items) == len({item["capability"] for item in items})
    by_capability = {item["capability"]: item for item in items}
    assert by_capability["mail_queue_read"]["availability"] == "available"
    assert by_capability["mail_queue_write"]["availability"] == "unavailable"
    assert by_capability["dkim_status"]["availability"] == "unknown"
    assert by_capability["version_detection"]["evidence"] == "verified"


def test_logs_are_masked_filtered_and_limited_to_500_per_page(world: ApiWorld, admin: Api) -> None:
    world.adapter.append_log("smtp", "AUTH PLAIN dGVzdAB0ZXN0AHNlY3JldA== from 10.0.0.1")
    world.adapter.append_log("smtp", "login password=hunter2 user=anna")
    world.adapter.append_log("smtp", "stored $6$salt$abcdefghijklmnop for anna")
    for number in range(600):
        world.adapter.append_log("smtp", f"line {number}")

    page = admin.get("/logs/smtp?page_size=500").json()
    filtered = admin.get("/logs/smtp?q=PASSWORD").json()

    assert len(page["lines"]) == MAX_LOG_PAGE
    assert page["total"] == LOG_TOTAL
    assert page["truncated"] is False
    text = admin.get("/logs/smtp?page=1&page_size=500").text
    assert "hunter2" not in text
    assert "dGVzdA" not in text
    assert "abcdefghijklmnop" not in text
    assert filtered["total"] == 1
    assert "password=[masked]" in filtered["lines"][0]
    assert admin.get("/logs/smtp?page_size=501").status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert admin.get("/logs/other").status_code == HTTPStatus.UNPROCESSABLE_CONTENT


@pytest.mark.parametrize(
    ("line", "secret", "kept"),
    [
        ('request {"user": "anna", "password": "s3 cr\\"et"}', "s3 cr", '"password": "[masked]"'),
        ("GET /api Authorization: Bearer eyJhbGciOi.payload", "eyJhbGciOi", "Bearer [masked]"),
        ("Authorization: Basic YW5uYTpzZWNyZXQ=", "YW5uYTpz", "Basic [masked]"),
        ("C: AUTH PLAIN AGFubmEAc2VjcmV0", "AGFubmEA", "AUTH PLAIN [masked]"),
        ("login password=[masked] user=anna", "never-present", "password=[masked] user=anna"),
        ("auth ok access_token=DEMO_VALUE user=anna", "DEMO_VALUE", "access_token=[masked] user=anna"),
        ("refresh_token=DEMO_VALUE", "DEMO_VALUE", "refresh_token=[masked]"),
        ("secret_key=DEMO_VALUE", "DEMO_VALUE", "secret_key=[masked]"),
        ("client_secret: DEMO_VALUE", "DEMO_VALUE", "client_secret: [masked]"),
        ("relay db_password=DEMO_VALUE ok", "DEMO_VALUE", "db_password=[masked] ok"),
        ("smtp_passphrase=DEMO_VALUE", "DEMO_VALUE", "smtp_passphrase=[masked]"),
        ("private_key=DEMO_VALUE", "DEMO_VALUE", "private_key=[masked]"),
        ("X-Api-Key: DEMO_VALUE", "DEMO_VALUE", "X-Api-Key: [masked]"),
        ("session_id=DEMO_VALUE", "DEMO_VALUE", "session_id=[masked]"),
        ('{"access_token": "DEMO VALUE", "ok": 1}', "DEMO VALUE", '"access_token": "[masked]"'),
        ("Proxy-Authorization: Basic DEMO_VALUE", "DEMO_VALUE", "Basic [masked]"),
        ("Authorization: Token DEMO_VALUE", "DEMO_VALUE", "Token [masked]"),
        ("bypass=1 compass=north", "never-present", "bypass=1 compass=north"),
        ("dsn smtp://anna:pa ss word@relay/x", "ss word", "smtp://anna:[masked]@relay/x"),
    ],
)
def test_log_masking_removes_secrets_in_json_bearer_and_sasl_forms(line: str, secret: str, kept: str) -> None:
    masked = mask_secrets(line)

    assert secret not in masked
    assert kept in masked
    assert mask_secrets(masked) == masked


def test_a_log_read_at_the_adapter_line_limit_is_marked_as_truncated(world: ApiWorld, admin: Api) -> None:
    for number in range(MAX_LOG_LINES + 5):
        world.adapter.append_log("imap", f"line {number}")

    page = admin.get("/logs/imap").json()

    assert page["truncated"] is True
    assert page["total"] == MAX_LOG_LINES


def test_stage_review_apply_and_the_drift_view_through_the_api(world: ApiWorld, admin: Api) -> None:
    initialize(admin)
    change_set = admin.post("/change-sets").json()["id"]
    staged = admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    assert staged.status_code == HTTPStatus.CREATED
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] is None, "staging must not touch DMS"
    assert admin.get(f"/change-sets/{change_set}/diff").json()[0]["logical_key"] == QUOTA

    package = admin.post(f"/change-sets/{change_set}/review").json()
    assert package["ready"] is True
    confirmation = {
        "content_digest": package["change_set"]["content_digest"],
        "base_revision": package["change_set"]["base_revision"],
        "plan_id": package["plan"]["plan_id"],
        "risk_acknowledged": False,
    }
    outcome = admin.post(f"/change-sets/{change_set}/apply", confirmation)

    assert outcome.status_code == HTTPStatus.OK, outcome.text
    assert outcome.json()["status"] == "succeeded"
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] == NEW_QUOTA
    assert len(world.rows(SNAPSHOTS_SQL)) == BASELINE_AND_APPLY
    actions = [row["action"] for row in world.rows(AUDIT_SQL)]
    assert "changeset.stage" in actions
    assert any(action.startswith("apply") for action in actions)
    state = admin.get("/drift/state").json()
    assert state["desired"]["values"][QUOTA] == NEW_QUOTA


def test_a_changed_plan_voids_the_confirmation_with_409(world: ApiWorld, admin: Api) -> None:
    initialize(admin)
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    package = admin.post(f"/change-sets/{change_set}/review").json()
    confirmation = {
        "content_digest": package["change_set"]["content_digest"],
        "base_revision": package["change_set"]["base_revision"],
        "plan_id": "0" * 64,
    }

    answer = admin.post(f"/change-sets/{change_set}/apply", confirmation)

    assert answer.status_code == HTTPStatus.CONFLICT
    assert world.adapter.state.mailboxes[ANNA]["quota_bytes"] is None


def test_an_unregistered_setting_is_refused_with_422_and_a_duplicate_address_with_409(admin: Api) -> None:
    change_set = admin.post("/change-sets").json()["id"]

    unmanaged = admin.post(f"/change-sets/{change_set}/changes", {"key": "no.such.key", "value": 1})
    duplicate = admin.post(f"/change-sets/{change_set}/changes", {"key": f"mailbox.{ANNA}.exists", "value": True})

    assert_unified(unmanaged, HTTPStatus.UNPROCESSABLE_CONTENT, "unmanaged_setting")
    assert_unified(duplicate, HTTPStatus.CONFLICT, "duplicate_address")


def test_discarding_changes_only_touches_the_staging_area(world: ApiWorld, admin: Api) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    item = admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": 10}).json()["id"]
    snapshot = world.adapter.state.snapshot()

    assert (
        admin.put(f"/change-sets/{change_set}/changes/{item}", {"value": EDITED_QUOTA}).json()["new_value"]
        == EDITED_QUOTA
    )
    assert admin.delete(f"/change-sets/{change_set}/changes/{item}").status_code == HTTPStatus.NO_CONTENT
    assert admin.delete(f"/change-sets/{change_set}").json()["status"] == "discarded"
    assert world.adapter.state.snapshot() == snapshot


def test_the_drift_decisions_need_a_confirmed_digest(world: ApiWorld, admin: Api) -> None:
    baseline = admin.get("/drift/baseline").json()
    stale = admin.post("/drift/initialize", {"digest": "0" * 64})

    assert stale.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert world.rows(SNAPSHOTS_SQL) == []
    assert admin.post("/drift/initialize", {"digest": baseline["digest"]}).status_code == HTTPStatus.OK


def test_the_compatibility_endpoint_keeps_an_undetected_version_unknown_and_writes_locked(admin: Api) -> None:
    body = admin.get("/compatibility").json()["detection"]

    assert body["version"] is None
    assert body["version_confirmed"] is False
    assert body["status"] == "version_unknown"
    assert body["writes_enabled"] is False
    assert body["version_detection"] == "confirmed"
    assert set(body["capabilities"]) >= {"mailbox_management", "mail_queue_read"}


def test_a_target_version_that_is_not_listed_is_not_supported(admin: Api) -> None:
    report = admin.get("/compatibility/check?target_version=17.0.1").json()

    assert report["status"] == "unsupported"
    assert report["writes_enabled"] is False
    assert admin.get("/compatibility/check").status_code == HTTPStatus.UNPROCESSABLE_CONTENT


def test_the_system_status_names_what_it_cannot_observe(admin: Api) -> None:
    body = admin.get("/system/status").json()

    assert body["dms_version"] == "unknown"
    assert body["writes_enabled"] is False
    assert "no integration path" in body["resource_usage"]
    assert body["backup_configured"] is False
    assert len(body["services"]["items"]) > 0


def test_a_backup_without_a_key_is_refused_with_503_and_audited(world: ApiWorld, admin: Api) -> None:
    answer = admin.post("/backups")

    assert_unified(answer, HTTPStatus.SERVICE_UNAVAILABLE, "backup_unavailable")
    assert [row["result"] for row in world.rows(AUDIT_SQL) if row["action"] == "backup.create"] == ["failed"]


def _keyed_backup(tmp_path: Path) -> tuple[Database, BackupService]:
    database = Database(tmp_path / "state.db")
    initialize_schema(database)
    return database, BackupService(
        database, BackupConfig(tmp_path / "backups", KeyRing(EncryptionKey.from_text(KEY_TEXT)), "0.1.0")
    )


def _keyed_world(tmp_path: Path) -> ApiWorld:
    database, backup = _keyed_backup(tmp_path)
    return build_world(parts=ServiceParts(backup=backup), database=database)


def test_a_backup_with_a_key_is_created_encrypted_and_verified(tmp_path: Path) -> None:
    world = _keyed_world(tmp_path)
    api = world.signed_in()

    answer = api.post("/backups")

    assert answer.status_code == HTTPStatus.CREATED, answer.text
    body = answer.json()
    assert body["label"] == "Management data backup"
    assert body["verified"] is True
    assert (tmp_path / "backups" / body["file"]).is_file()
    assert api.get("/system/status").json()["backup_configured"] is True


def test_a_management_backup_is_restored_after_the_confirmation_with_a_safety_backup(tmp_path: Path) -> None:
    world = _keyed_world(tmp_path)
    api = world.signed_in()
    name = api.post("/backups").json()["file"]
    refused = api.post("/backups/restore", {"file": name})
    answer = api.post("/backups/restore", {"file": name, "confirmed": True, "reauth_password": LOGIN})
    assert_unified(refused, HTTPStatus.UNPROCESSABLE_CONTENT, "confirmation_required")
    assert answer.status_code == HTTPStatus.OK, answer.text
    body = answer.json()
    assert body["result"] == "restored"
    assert (tmp_path / "backups" / body["safety_backup"]).is_file()
    audited = [row["result"] for row in world.rows(AUDIT_SQL) if row["action"] == "backup.restore"]
    assert audited == ["started", "success"]


def test_a_restore_with_a_failed_metric_part_answers_partial_and_is_audited_as_partial(tmp_path: Path) -> None:
    database, backup = _keyed_backup(tmp_path)
    backup.attach_metrics(MetricStore(tmp_path / "tsdb"))
    world = build_world(parts=ServiceParts(backup=backup), database=database)
    api = world.signed_in()
    name = api.post("/backups").json()["file"]
    sidecar = tmp_path / "backups" / f"{name}.tsdb"
    sidecar.write_bytes(sidecar.read_bytes()[:-5] + b"xxxxx")
    answer = api.post("/backups/restore", {"file": name, "confirmed": True, "reauth_password": LOGIN})
    assert answer.status_code == HTTPStatus.OK, answer.text
    body = answer.json()
    assert body["result"] == "partial"
    assert any(note.startswith("metrics:") for note in body["notes"])
    audited = [row["result"] for row in world.rows(AUDIT_SQL) if row["action"] == "backup.restore"]
    assert audited == ["started", "partial"]


def test_a_restore_needs_a_fresh_re_authentication_and_replaces_nothing_without_it(tmp_path: Path) -> None:
    world = _keyed_world(tmp_path)
    api = world.signed_in()
    name = api.post("/backups").json()["file"]
    missing = api.post("/backups/restore", {"file": name, "confirmed": True})
    wrong = api.post("/backups/restore", {"file": name, "confirmed": True, "reauth_password": "wrong password!"})
    assert_unified(missing, HTTPStatus.FORBIDDEN, "reauth_required")
    assert_unified(wrong, HTTPStatus.FORBIDDEN, "reauth_failed")
    assert len(list((tmp_path / "backups").glob("*.dmsbak"))) == 1


def test_a_restore_keeps_revoked_access_and_the_audit_trail_of_the_running_system(tmp_path: Path) -> None:
    world = _keyed_world(tmp_path)
    admin = world.signed_in()
    name = admin.post("/backups").json()["file"]
    created = admin.post("/api-keys", {"role": "operator", "reauth_password": LOGIN}).json()
    headers = {"Authorization": f"Bearer {created['key']}"}
    assert world.client().get("/me", headers=headers).status_code == HTTPStatus.OK
    admin.delete(f"/api-keys/{created['key_id']}")
    assert world.client().get("/me", headers=headers).status_code == HTTPStatus.UNAUTHORIZED
    before = len(world.rows(AUDIT_SQL))
    answer = admin.post("/backups/restore", {"file": name, "confirmed": True, "reauth_password": LOGIN})
    assert answer.status_code == HTTPStatus.OK, answer.text
    assert world.client().get("/me", headers=headers).status_code == HTTPStatus.UNAUTHORIZED
    assert admin.get("/me").status_code == HTTPStatus.UNAUTHORIZED
    assert len(world.rows(AUDIT_SQL)) > before
    assert any(row["action"] == "apikey.delete" for row in world.rows(AUDIT_SQL))


@pytest.mark.parametrize("file", ["missing.dmsbackup", "../state.db", "/etc/passwd", ".hidden"])
def test_a_restore_names_only_a_backup_file_in_the_backup_directory(tmp_path: Path, file: str) -> None:
    answer = (
        _keyed_world(tmp_path)
        .signed_in()
        .post("/backups/restore", {"file": file, "confirmed": True, "reauth_password": LOGIN})
    )
    assert_unified(answer, HTTPStatus.NOT_FOUND, "backup_not_found")


def test_a_restore_without_a_key_is_refused_and_needs_the_settings_permission(world: ApiWorld, admin: Api) -> None:
    assert_unified(
        admin.post("/backups/restore", {"file": "x", "confirmed": True, "reauth_password": LOGIN}),
        HTTPStatus.SERVICE_UNAVAILABLE,
        "backup_unavailable",
    )
    assert_unified(
        world.signed_in("clerk").post("/backups/restore", {"file": "x", "confirmed": True, "reauth_password": LOGIN}),
        HTTPStatus.FORBIDDEN,
        "forbidden",
    )


def test_a_backup_needs_the_settings_permission(world: ApiWorld) -> None:
    assert_unified(world.signed_in("clerk").post("/backups"), HTTPStatus.FORBIDDEN, "forbidden")


def test_the_diagnostics_are_operational_actions_that_need_the_permission(world: ApiWorld, admin: Api) -> None:
    refused = world.signed_in("viewer").post("/diagnostics/dns", {"domain": "example.org"})
    invalid = admin.post("/diagnostics/dns", {"domain": "not a domain"})

    assert_unified(refused, HTTPStatus.FORBIDDEN, "forbidden")
    assert invalid.status_code == HTTPStatus.UNPROCESSABLE_CONTENT


def test_the_diagnostics_reject_the_removed_confirmed_argument(admin: Api) -> None:
    endpoint = {"service": "smtp", "host": "mail.example.org", "port": 25, "mode": "implicit"}
    dns = admin.post("/diagnostics/dns", {"domain": "example.org", "confirmed": True})
    tls = admin.post("/diagnostics/tls", {"domain": "example.org", "endpoints": [endpoint], "confirmed": True})

    for answer in (dns, tls):
        body = assert_unified(answer, HTTPStatus.UNPROCESSABLE_CONTENT, "validation_error")
        assert ("body", "confirmed") in {tuple(item["loc"]) for item in body["details"]["errors"]}


def test_the_export_keeps_dms_objects_apart_from_management_data_and_has_no_password(admin: Api) -> None:
    document = admin.get("/export?include_management=true").json()

    assert set(document) == {"format", "format_version", "dms_objects", "management_data"}
    assert {box["address"] for box in document["dms_objects"]["mailboxes"]} == {ANNA, BOB}
    assert set(document["management_data"]["role_permissions"]) == {"operator", "read_only"}
    assert "password" not in json.dumps(document).casefold()


def test_the_import_of_dms_objects_only_stages_a_change_set(world: ApiWorld, admin: Api) -> None:
    document = {
        "format": "dms-manager-export",
        "format_version": 1,
        "dms_objects": {"mailboxes": [{"address": "carol@example.org", "quota_bytes": 2048}]},
    }
    snapshot = world.adapter.state.snapshot()

    answer = admin.post("/import/dms-objects", {"document": document})

    assert answer.status_code == HTTPStatus.OK, answer.text
    plan = answer.json()
    assert plan["apply_blocked"] is True
    assert plan["open_prerequisites"][0]["address"] == "carol@example.org"
    assert {item["key"] for item in plan["changes"]} == {
        "mailbox.carol@example.org.exists",
        "mailbox.carol@example.org.quota",
    }
    assert world.adapter.state.snapshot() == snapshot
    assert len(world.rows(CHANGE_SETS_SQL)) == 1


def test_the_import_of_management_data_needs_the_permission_and_the_re_authentication(
    world: ApiWorld, admin: Api
) -> None:
    data = {"role_permissions": {"read_only": ["config.view", "config.stage"]}, "session_lifetime_minutes": 60}

    denied = world.signed_in("clerk").post("/import/management-data", {"data": data, "reauth_password": LOGIN})
    unconfirmed = admin.post("/import/management-data", {"data": data})
    done = admin.post("/import/management-data", {"data": data, "reauth_password": LOGIN})

    assert_unified(denied, HTTPStatus.FORBIDDEN, "forbidden")
    assert_unified(unconfirmed, HTTPStatus.FORBIDDEN, "reauth_required")
    assert done.json()["changed"] == ["role:read_only", "setting:session.lifetime_minutes"]
    assert world.services.auth.permissions_of(Role.READ_ONLY) == {"config.view", "config.stage"}


def test_every_api_area_has_endpoints_assigned_to_it_in_the_openapi_document(admin: Api) -> None:
    document = admin.get("/openapi.json").json()

    used = {tag for path in document["paths"].values() for operation in path.values() for tag in operation["tags"]}
    assert used >= EXPECTED_AREAS
    assert {tag["name"] for tag in document["tags"]} == {tag["name"] for tag in TAGS}
    assert all(path.startswith(f"{API}/") for path in document["paths"])
    assert set(document["components"]["securitySchemes"]) == {"session", "api_key"}


def test_the_documented_errors_use_the_unified_schema(admin: Api) -> None:
    document = admin.get("/openapi.json").json()

    schema = document["components"]["schemas"]["ErrorBody"]
    assert set(schema["properties"]) == {"code", "message", "correlation_id", "details"}
    operation = document["paths"][f"{API}/change-sets"]["post"]
    assert {"401", "403", "409", "422"} <= set(operation["responses"])


def test_the_openapi_document_names_no_dms_parameter_path_or_command(admin: Api) -> None:
    text = admin.get("/openapi.json").text

    assert not re.search(r"postfix|dovecot|doveadm|postqueue|\.cf\b|ENABLE_[A-Z]+", text, re.IGNORECASE)


def test_the_interactive_documentation_uses_local_assets_and_no_inline_code(admin: Api) -> None:
    page = admin.get("/docs")

    assert page.status_code == HTTPStatus.OK
    assert not re.search(r"https?://", page.text)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", page.text)
    assert "style=" not in page.text
    assert "<style" not in page.text
    for asset in re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text):
        assert admin.client.get(asset).status_code == HTTPStatus.OK, asset
    assert "SwaggerUIBundle" in admin.client.get("/static/js/api-docs.js").text
    policy = page.headers["content-security-policy"]
    assert "script-src 'self'" in policy
    assert "unsafe-inline" not in policy


def test_the_documentation_and_the_openapi_document_need_a_signed_in_caller(world: ApiWorld) -> None:
    anonymous = world.client()

    assert anonymous.get("/docs").status_code == HTTPStatus.UNAUTHORIZED
    assert anonymous.get("/openapi.json").status_code == HTTPStatus.UNAUTHORIZED


def test_the_application_without_services_serves_no_api() -> None:
    client = TestClient(create_app({"DMS_MANAGER_SESSION_KEY": KEY}))

    assert client.get("/health").status_code == HTTPStatus.OK
    assert client.get(f"{API}/mailboxes").status_code == HTTPStatus.NOT_FOUND


def test_the_performance_run_reports_hardware_load_method_and_the_adapter_time_it_leaves_out() -> None:
    report = api_performance.measure(requests=2, workers=2)

    assert report["limit_ms"] == api_performance.LIMIT_MS
    assert {"platform", "python", "cpu_model", "cpu_count", "memory_mb"} <= set(report["hardware"])
    assert report["load"]["data"] == {"mailboxes": MAILBOXES, "domains": DOMAINS, "aliases": ALIASES}
    assert report["load"]["machine_load_average_before"]
    assert "net = total minus the time spent inside the DMS_Adapter" in report["method"]
    assert set(report["phases"]) == {"sequential", "concurrent"}
    for phase in report["phases"].values():
        assert set(phase["endpoints"]) == set(api_performance.ENDPOINTS)
        for entry in phase["endpoints"].values():
            assert entry["net_ms"]["max"] <= entry["total_ms"]["max"]


SAMPLES_SQL = "SELECT metric, source, gap FROM metric_samples ORDER BY metric"


def test_the_lifespan_detects_the_version_runs_the_sampler_on_simulated_counters_and_stops(world: ApiWorld) -> None:
    assert world.services.detector.last is None

    with TestClient(world.app):
        deadline = time.monotonic() + SAMPLER_WAIT_SECONDS
        while (not world.rows(SAMPLES_SQL) or world.services.detector.last is None) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert world.services.detector.last is not None
        assert world.services.detector.last.writes_enabled is False

    samples = world.rows(SAMPLES_SQL)
    assert {row["metric"] for row in samples} == {
        "mail.inbound",
        "mail.outbound",
        "spam.rejected_or_junk",
        "spam.scanned",
    }
    assert {row["source"] for row in samples} == {"simulated"}


def test_a_sampler_without_a_proven_capability_writes_nothing() -> None:
    adapter = SimulatedDmsAdapter()
    for capability in (Capability.SPAM_STATISTICS, Capability.LOG_ACCESS):
        adapter.set_capability(capability, Availability.UNAVAILABLE)
    world = build_world(parts=ServiceParts(adapter=adapter))

    with TestClient(world.app):
        # Negative check: give the sampler time to write if it wrongly would.
        time.sleep(0.3)

    assert world.rows(SAMPLES_SQL) == []


def test_the_application_builds_its_services_from_the_database_setting_and_closes_them(tmp_path: Path) -> None:
    environ = {
        "DMS_MANAGER_SESSION_KEY": KEY,
        "DMS_MANAGER_DATABASE": str(tmp_path / "state.db"),
        "DMS_MANAGER_BACKUP_KEY": KEY_TEXT,
        "DMS_MANAGER_BACKUP_DIR": str(tmp_path / "backups"),
    }
    app = create_app(environ)

    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get(f"{API}/health").json() == {"status": "ok"}
        assert client.get(f"{API}/mailboxes").status_code == HTTPStatus.UNAUTHORIZED
        assert app.state.services.backup.configured is True

    assert (tmp_path / "state.db").is_file()
    with pytest.raises(sqlite3.ProgrammingError):
        app.state.services.database.query_all("SELECT 1")


def test_the_application_refuses_to_start_without_a_backup_key(tmp_path: Path) -> None:
    environ = {"DMS_MANAGER_SESSION_KEY": KEY, "DMS_MANAGER_DATABASE": str(tmp_path / "state.db")}

    with pytest.raises(StartupError, match="backup key"):
        create_app(environ)

    assert not (tmp_path / "state.db").exists() or (tmp_path / "state.db").stat().st_size == 0


def test_the_settings_status_lists_every_setting_with_a_reason(admin: Api) -> None:
    answer = admin.get("/settings/status")

    assert answer.status_code == HTTPStatus.OK
    entries = answer.json()
    assert {"key", "status", "reason", "capabilities", "apply_class"} <= set(entries[0])
    assert all(entry["reason"] for entry in entries)


def test_staging_is_refused_with_503_while_the_dms_is_not_connected(
    world: ApiWorld, admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    down = connection(
        ReadinessFacts(adapter_selected=True, dms_pending=False, dms_reachable=False, version_confirmed=True)
    )
    monkeypatch.setattr(world.services.staging, "_connection", lambda: down)
    refused = admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    body = assert_unified(refused, HTTPStatus.SERVICE_UNAVAILABLE, "dms_not_connected")
    assert body["message"] == down.reason
    assert admin.get(f"/change-sets/{change_set}/diff").json() == []
    manager_owned = admin.post(f"/change-sets/{change_set}/changes", {"key": "metrics.retention.raw_days", "value": 30})
    assert manager_owned.status_code == HTTPStatus.CREATED, manager_owned.text


def not_connected(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> Any:
    down = connection(
        ReadinessFacts(adapter_selected=True, dms_pending=False, dms_reachable=False, version_confirmed=True)
    )
    monkeypatch.setattr(world.services.staging, "_connection", lambda: down)
    return down


def test_check_again_revalidates_an_open_set_without_applying(world: ApiWorld, admin: Api) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    before = world.adapter.state.snapshot()
    answer = admin.post(f"/change-sets/{change_set}/recheck")
    assert answer.status_code == HTTPStatus.OK, answer.text
    body = answer.json()
    assert body["applied"] is False
    assert body["valid"] is True
    assert body["change_set"]["id"] == change_set
    assert body["change_set"]["status"] == "staged"
    assert answer.headers[SIMULATED_HEADER] == "true"
    assert world.adapter.state.snapshot() == before


def test_check_again_is_refused_with_503_while_the_dms_is_not_connected(
    world: ApiWorld, admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    down = not_connected(world, monkeypatch)
    refused = admin.post(f"/change-sets/{change_set}/recheck")
    body = assert_unified(refused, HTTPStatus.SERVICE_UNAVAILABLE, "dms_not_connected")
    assert body["message"] == down.reason
    assert admin.get(f"/change-sets/{change_set}").json()["status"] == "staged"


def test_rebase_is_refused_with_503_while_the_dms_is_not_connected(
    world: ApiWorld, admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    down = not_connected(world, monkeypatch)
    rebase = admin.post(f"/change-sets/{change_set}/rebase")
    assert assert_unified(rebase, HTTPStatus.SERVICE_UNAVAILABLE, "dms_not_connected")["message"] == down.reason
    assert admin.get(f"/change-sets/{change_set}").json()["status"] == "staged"


def test_check_again_refuses_an_unknown_and_a_closed_set(admin: Api) -> None:
    assert_unified(admin.post("/change-sets/999/recheck"), HTTPStatus.NOT_FOUND, "change_set_not_found")
    closed = admin.post("/change-sets").json()["id"]
    assert admin.delete(f"/change-sets/{closed}").status_code == HTTPStatus.OK
    assert_unified(admin.post(f"/change-sets/{closed}/recheck"), HTTPStatus.CONFLICT, "status_conflict")


def test_a_read_only_user_cannot_check_a_set_again(world: ApiWorld, admin: Api) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    viewer = world.signed_in("viewer")
    before = world.rows(CHANGE_SETS_SQL)
    assert_unified(viewer.post(f"/change-sets/{change_set}/recheck"), HTTPStatus.FORBIDDEN, "forbidden")
    assert world.rows(CHANGE_SETS_SQL) == before


def test_a_waiting_set_is_marked_blocked_and_can_be_discarded_without_a_connection(
    world: ApiWorld, admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    assert admin.get(f"/change-sets/{change_set}").json()["blocked"] is False
    not_connected(world, monkeypatch)
    assert admin.get(f"/change-sets/{change_set}").json()["blocked"] is True
    discarded = admin.delete(f"/change-sets/{change_set}")
    assert discarded.status_code == HTTPStatus.OK, discarded.text
    assert discarded.json()["status"] == "discarded"
    assert discarded.json()["blocked"] is False


def test_a_read_only_user_cannot_discard_a_waiting_set(
    world: ApiWorld, admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    change_set = admin.post("/change-sets").json()["id"]
    admin.post(f"/change-sets/{change_set}/changes", {"key": QUOTA, "value": NEW_QUOTA})
    not_connected(world, monkeypatch)
    viewer = world.signed_in("viewer")
    assert_unified(viewer.delete(f"/change-sets/{change_set}"), HTTPStatus.FORBIDDEN, "forbidden")
    assert admin.get(f"/change-sets/{change_set}").json()["status"] == "staged"


def test_the_backup_list_names_each_backup_and_states_the_upload_ceiling(tmp_path: Path) -> None:
    api = _keyed_world(tmp_path).signed_in()
    assert api.get("/backups").json()["items"] == []
    name = api.post("/backups").json()["file"]
    body = api.get("/backups").json()
    assert [item["file"] for item in body["items"]] == [name]
    assert body["items"][0]["size"] == (tmp_path / "backups" / name).stat().st_size
    assert body["max_upload_bytes"] > 0


def test_a_backup_is_downloaded_as_stored_and_the_attempts_are_audited(tmp_path: Path) -> None:
    world = _keyed_world(tmp_path)
    api = world.signed_in()
    name = api.post("/backups").json()["file"]
    answer = api.get(f"/backups/{name}/download")
    missing = api.get("/backups/missing.dmsbak/download")
    assert answer.status_code == HTTPStatus.OK
    assert answer.content == (tmp_path / "backups" / name).read_bytes()
    assert_unified(missing, HTTPStatus.NOT_FOUND, "backup_not_found")
    audited = [(row["target"], row["result"]) for row in world.rows(AUDIT_SQL) if row["action"] == "backup.download"]
    assert audited == [(name, "success"), ("missing.dmsbak", "failed")]


def _upload(api: Api, content: bytes, *, confirmed: bool = True, proof: str | None = LOGIN) -> Any:
    headers = {"content-type": "application/octet-stream", "X-Restore-Confirmed": str(confirmed).lower()}
    if proof is not None:
        headers["X-Reauth-Password"] = proof
    return api.post("/backups/restore-upload", content=content, headers=headers)


def test_a_downloaded_backup_is_restored_by_upload_with_the_same_checks_and_is_not_kept(tmp_path: Path) -> None:
    world = _keyed_world(tmp_path)
    api = world.signed_in()
    name = api.post("/backups").json()["file"]
    content = api.get(f"/backups/{name}/download").content
    answer = _upload(api, content)
    assert answer.status_code == HTTPStatus.OK, answer.text
    body = answer.json()
    assert body["result"] == "restored"
    assert body["backup"].startswith("uploaded-backup-")
    assert {check["name"] for check in body["checks"]} >= {"checksum", "compatibility", "key", "integrity"}
    assert (tmp_path / "backups" / body["safety_backup"]).is_file()
    assert not [path for path in (tmp_path / "backups").iterdir() if path.name.startswith(("uploaded", ".upload"))]
    audited = [(row["target"], row["result"]) for row in world.rows(AUDIT_SQL) if row["action"] == "backup.restore"]
    assert audited == [(body["backup"], "started"), (body["backup"], "success")]


def test_an_upload_restore_needs_the_confirmation_and_a_fresh_re_authentication(tmp_path: Path) -> None:
    api = _keyed_world(tmp_path).signed_in()
    name = api.post("/backups").json()["file"]
    content = api.get(f"/backups/{name}/download").content
    assert_unified(_upload(api, content, confirmed=False), HTTPStatus.UNPROCESSABLE_CONTENT, "confirmation_required")
    assert_unified(_upload(api, content, proof=None), HTTPStatus.FORBIDDEN, "reauth_required")
    assert_unified(_upload(api, content, proof="wrong password!"), HTTPStatus.FORBIDDEN, "reauth_failed")
    assert not list((tmp_path / "backups").glob("*pre-restore*"))


def test_a_damaged_or_foreign_upload_is_refused_before_the_live_database_is_touched(tmp_path: Path) -> None:
    api = _keyed_world(tmp_path).signed_in()
    name = api.post("/backups").json()["file"]
    content = bytearray(api.get(f"/backups/{name}/download").content)
    content[-3] ^= 0xFF
    damaged = _upload(api, bytes(content))
    foreign = _upload(api, b"not a backup at all")
    assert_unified(damaged, HTTPStatus.UNPROCESSABLE_CONTENT, "authentication_failed")
    assert_unified(foreign, HTTPStatus.UNPROCESSABLE_CONTENT, "format_invalid")
    assert not list((tmp_path / "backups").glob("*pre-restore*"))


def test_an_upload_above_the_ceiling_answers_413_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.backup_actions.MAX_UPLOAD_BYTES", 64)
    world = _keyed_world(tmp_path)
    api = world.signed_in()
    answer = _upload(api, b"DMSMBAK2" + b"x" * 100)
    assert_unified(answer, HTTPStatus.CONTENT_TOO_LARGE, "upload_too_large")
    assert [row["result"] for row in world.rows(AUDIT_SQL) if row["action"] == "backup.upload"] == ["failed"]
    assert not list((tmp_path / "backups").glob("*"))
