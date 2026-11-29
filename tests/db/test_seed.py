#!/usr/bin/env python3
#
# tests/db/test_seed.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Demo data and prototype start (Requirements 33.1, 33.7 to 33.9, 50.11, 25.3, 25.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import pytest
from fastapi.testclient import TestClient

from app.adapters.simulated import SimulatedDmsAdapter
from app.container import ServiceParts, build_in_memory_services
from app.db.seed import (
    ACTION_SEED,
    BASELINE_LABEL,
    DEMO_ALIASES,
    DEMO_DOMAINS,
    SOURCE,
    SeedError,
    demo_aliases,
    demo_mailboxes,
    seed_demo,
)
from app.prototype import ADMIN, DEMO_LOGIN_ENV, DEMO_USERS, build_prototype
from app.services.metrics import HOURS_24
from app.services.ports import Actor
from tests.api.support import ORIGIN, fast_options

MIN_DOMAINS = 3
MIN_MAILBOXES = 50
MIN_ALIASES = 20
CREDENTIAL = "demo-password-1234"
SESSION_KEY = "s8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe"
NOW = datetime(2026, 11, 27, 13, 17, tzinfo=UTC)
ENV = {DEMO_LOGIN_ENV: CREDENTIAL, "DMS_MANAGER_SESSION_KEY": SESSION_KEY}


@pytest.fixture
def seeded():
    services = build_in_memory_services(options=fast_options())
    services.auth.create_initial_administrator(ADMIN, CREDENTIAL)
    result = seed_demo(services, Actor(ADMIN))
    return services, result


def test_demo_objects_reach_the_minimum_of_the_spec(seeded) -> None:
    services, result = seeded
    adapter = services.adapter
    assert isinstance(adapter, SimulatedDmsAdapter)
    assert result is not None
    assert len(DEMO_DOMAINS) >= MIN_DOMAINS
    assert len(adapter.state.mailboxes) >= MIN_MAILBOXES
    assert len(adapter.state.aliases) >= MIN_ALIASES
    assert {address.rsplit("@", 1)[1] for address in adapter.state.mailboxes} == set(DEMO_DOMAINS)
    assert (result.mailboxes, result.aliases) == (len(adapter.state.mailboxes), len(adapter.state.aliases))


def test_demo_aliases_forward_to_existing_mailboxes_without_collisions() -> None:
    mailboxes = demo_mailboxes()
    aliases = demo_aliases(mailboxes)
    assert len(aliases) == DEMO_ALIASES
    assert len(set(mailboxes)) == len(mailboxes)
    assert not set(aliases) & set(mailboxes)
    assert all(target in mailboxes for targets in aliases.values() for target in targets)
    locals_by_domain = {d: [a.split("@")[0] for a in mailboxes if a.endswith(f"@{d}")] for d in DEMO_DOMAINS}
    for names in locals_by_domain.values():
        assert not [a for a in names for b in names if a != b and a in b]


def test_time_series_cover_24_hours_with_the_simulation_source_and_one_gap(seeded) -> None:
    services, _ = seeded
    rows = services.database.query_all("SELECT metric, source, gap, value FROM metric_samples")
    assert {row["source"] for row in rows} == {SOURCE}
    assert all(row["value"] is None for row in rows if row["gap"])
    assert all(row["value"] is not None and row["value"] >= 0 for row in rows if not row["gap"])
    answer = services.timeseries.query(Actor(ADMIN), "mail.inbound")
    assert answer["simulated"] is True
    points = answer["points"]
    assert len(points) == HOURS_24
    gaps = [point for point in points if point["gap"]]
    assert len(gaps) == 1
    assert gaps[0]["value"] is None
    expected_start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=HOURS_24)
    assert abs(datetime.fromisoformat(points[0]["ts"]) - expected_start) <= timedelta(hours=1)


def test_time_series_hold_only_counts_no_address(seeded) -> None:
    services, _ = seeded
    columns = {row["name"] for row in services.database.query_all("PRAGMA table_info(metric_samples)")}
    assert columns == {"metric", "bucket_ts", "raw_counter", "value", "gap", "gap_reason", "source"}


def test_the_demo_baseline_is_recorded_apart_from_the_objects(seeded) -> None:
    services, result = seeded
    assert result is not None
    assert services.drift.is_initialized()
    event = services.database.query_all("SELECT target FROM audit_log WHERE action = ?", (ACTION_SEED,))
    assert [BASELINE_LABEL in row["target"] and "simuliert" in row["target"] for row in event] == [True]
    origins = services.database.query_all("SELECT origin FROM desired_state_snapshots")
    assert [row["origin"] for row in origins] == ["bootstrap"]


def test_seeding_a_database_that_is_not_empty_changes_nothing(seeded) -> None:
    services, _ = seeded
    before = services.database.query_all("SELECT COUNT(*) AS n FROM metric_samples")[0]["n"]
    assert seed_demo(services, Actor(ADMIN)) is None
    assert services.database.query_all("SELECT COUNT(*) AS n FROM metric_samples")[0]["n"] == before


def test_seeding_is_refused_for_an_adapter_that_is_not_simulated() -> None:
    class Stand:
        simulated = False

    services = build_in_memory_services(ServiceParts(), fast_options())
    services.adapter = Stand()
    with pytest.raises(SeedError):
        seed_demo(services, Actor(ADMIN), now=NOW)


def test_demo_data_is_the_same_on_every_start() -> None:
    first = build_in_memory_services(options=fast_options())
    second = build_in_memory_services(options=fast_options())
    for services in (first, second):
        services.auth.create_initial_administrator(ADMIN, CREDENTIAL)
        seed_demo(services, Actor(ADMIN), now=NOW)
    query = "SELECT metric, bucket_ts, raw_counter, value, gap FROM metric_samples ORDER BY metric, bucket_ts"
    assert [tuple(r) for r in first.database.query_all(query)] == [tuple(r) for r in second.database.query_all(query)]


def test_prototype_creates_the_demo_users_and_serves_the_simulation() -> None:
    prototype = build_prototype(ENV)
    assert prototype.seed is not None
    assert not prototype.generated_password
    names = {row["name"] for row in prototype.services.database.query_all("SELECT name FROM app_users")}
    assert names == {ADMIN, *(name for name, _ in DEMO_USERS)}
    assert prototype.services.adapter.simulated is True


def test_prototype_generates_a_password_and_a_session_key_when_none_is_given() -> None:
    prototype = build_prototype({})
    assert prototype.generated_password
    assert len(prototype.password) >= len(CREDENTIAL)
    assert prototype.services.auth.login(ADMIN, prototype.password).principal.name == ADMIN


def test_prototype_keeps_the_security_middleware_active() -> None:
    prototype = build_prototype(ENV)
    client = TestClient(prototype.app, base_url=ORIGIN, raise_server_exceptions=False)
    answer = client.get("/health")
    policy = answer.headers["content-security-policy"]
    assert "script-src 'self'" in policy
    assert "unsafe-inline" not in policy
    assert "content-security-policy-report-only" in answer.headers
    login = client.post("/api/v1/auth/login", json={"name": ADMIN, "password": CREDENTIAL}, headers={"Origin": ORIGIN})
    assert login.status_code == HTTPStatus.OK
    refused = client.post("/api/v1/auth/logout", headers={"Origin": ORIGIN})
    assert refused.status_code == HTTPStatus.FORBIDDEN
    foreign = client.post("/api/v1/auth/logout", headers={"Origin": "http://evil.example"})
    assert foreign.status_code == HTTPStatus.FORBIDDEN


def test_prototype_answers_are_marked_simulated() -> None:
    prototype = build_prototype(ENV)
    client = TestClient(prototype.app, base_url=ORIGIN, raise_server_exceptions=False)
    client.post("/api/v1/auth/login", json={"name": ADMIN, "password": CREDENTIAL}, headers={"Origin": ORIGIN})
    answer = client.get("/api/v1/mailboxes")
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["x-dms-simulated"] == "true"
    assert len(answer.json()["items"]) >= MIN_MAILBOXES
