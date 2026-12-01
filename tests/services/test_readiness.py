#!/usr/bin/env python3
#
# tests/services/test_readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Readiness: never production ready from reachability alone, and unobservable facts stay unknown."""

from __future__ import annotations

import dataclasses

import pytest

from app.services.config_lifecycle import ConfigState
from app.services.readiness import (
    STATE_LABELS,
    Level,
    ReadinessFacts,
    Stage,
    assess,
    change_set_state,
)
from app.services.staging import (
    STATUS_APPLYING,
    STATUS_AWAITING_EXTERNAL,
    STATUS_CONFLICTED,
    STATUS_FAILED,
    STATUS_IN_REVIEW,
    STATUS_STAGED,
)

ALL_TRUE = ReadinessFacts(
    setup_offered=False,
    prepared=True,
    dms_reachable=True,
    version_confirmed=True,
    tls_trusted=True,
    dns_configured=True,
    postmaster_configured=True,
)


def codes(facts: ReadinessFacts) -> set[str]:
    return {reason.code for reason in assess(facts).reasons}


def test_only_fully_observed_facts_make_the_installation_production_ready() -> None:
    result = assess(ALL_TRUE)
    assert result.level is Level.READY
    assert result.headline == "Production ready"
    assert result.stage is Stage.OPERATIONAL
    assert result.reasons == ()


def test_a_reachable_dms_alone_is_not_production_ready() -> None:
    result = assess(ReadinessFacts(dms_reachable=True))
    assert result.level is Level.NOT_PRODUCTION_READY
    assert result.headline == "Not yet production ready"
    assert {"version", "tls", "dns", "postmaster"} <= codes(ReadinessFacts(dms_reachable=True))


def test_no_fact_can_stand_for_the_container_healthcheck() -> None:
    names = {field.name for field in dataclasses.fields(ReadinessFacts)}
    assert not any("health" in name for name in names)


def test_an_offered_setup_wins_over_everything_else() -> None:
    result = assess(dataclasses.replace(ALL_TRUE, setup_offered=True))
    assert result.level is Level.SETUP_REQUIRED
    assert result.headline == "Setup required"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"dms_reachable": False}, "dms"),
        ({"version_confirmed": False}, "version"),
        ({"tls_trusted": False}, "tls"),
        ({"dns_configured": False}, "dns"),
        ({"postmaster_configured": False}, "postmaster"),
    ],
)
def test_each_failed_fact_is_named_as_failed(changes: dict[str, bool], code: str) -> None:
    result = assess(dataclasses.replace(ALL_TRUE, **changes))
    assert result.level is Level.NOT_PRODUCTION_READY
    failed = {reason.code for reason in result.reasons if reason.status == "failed"}
    assert code in failed


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("dms_reachable", "dms"),
        ("version_confirmed", "version"),
        ("tls_trusted", "tls"),
        ("dns_configured", "dns"),
        ("postmaster_configured", "postmaster"),
    ],
)
def test_an_unobserved_fact_is_unknown_and_never_counts_as_fine(field: str, code: str) -> None:
    result = assess(dataclasses.replace(ALL_TRUE, **{field: None}))
    assert result.level is Level.NOT_PRODUCTION_READY
    assert {reason.code: reason.status for reason in result.reasons}[code] == "unknown"


@pytest.mark.parametrize(
    ("facts", "stage"),
    [
        (ReadinessFacts(prepared=True, dms_reachable=False), Stage.PREPARED),
        (ReadinessFacts(prepared=True), Stage.PREPARED),
        (ReadinessFacts(prepared=False, dms_reachable=False), Stage.NOT_STARTED),
        (ReadinessFacts(), Stage.UNKNOWN),
        (ReadinessFacts(dms_reachable=True, version_confirmed=False), Stage.PREPARED),
        (ReadinessFacts(dms_reachable=True, version_confirmed=True), Stage.OPERATIONAL),
    ],
)
def test_prepared_and_operational_are_told_apart(facts: ReadinessFacts, stage: Stage) -> None:
    assert assess(facts).stage is stage


def test_the_stage_labels_say_prepared_only_or_operational() -> None:
    assert assess(ReadinessFacts(prepared=True)).stage_label == "DMS prepared only, not confirmed operational"
    assert assess(ALL_TRUE).stage_label == "DMS operational"
    assert assess(ReadinessFacts(prepared=False, dms_reachable=False)).stage_label == "DMS not started"
    assert assess(ReadinessFacts()).stage_label == "DMS state unknown"


def test_all_seven_states_have_a_label() -> None:
    assert set(STATE_LABELS) == set(ConfigState)
    assert [STATE_LABELS[state] for state in ConfigState] == [
        "Staged",
        "Approved",
        "Stored in deployment",
        "Restart required",
        "Effective in running container",
        "Confirmed by verification",
        "Deviating or unknown",
    ]


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (STATUS_STAGED, ConfigState.STAGED),
        (STATUS_IN_REVIEW, ConfigState.STAGED),
        (STATUS_APPLYING, ConfigState.APPROVED),
        (STATUS_AWAITING_EXTERNAL, ConfigState.STORED_IN_DEPLOYMENT),
        (STATUS_FAILED, ConfigState.DEVIATING_OR_UNKNOWN),
        (STATUS_CONFLICTED, ConfigState.DEVIATING_OR_UNKNOWN),
    ],
)
def test_a_change_set_status_maps_only_to_a_state_it_proves(status: str, state: ConfigState) -> None:
    assert change_set_state(status) is state


def test_an_unrecognised_status_is_unknown_and_never_confirmed() -> None:
    assert change_set_state("something-new") is ConfigState.DEVIATING_OR_UNKNOWN
