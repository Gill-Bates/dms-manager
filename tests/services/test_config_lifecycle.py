#!/usr/bin/env python3
#
# tests/services/test_config_lifecycle.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The seven configuration states of one setting and the rules that keep them from pretending (design 8)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from app.adapters.v17.definitions import STARTING_PROPOSAL_ENV
from app.adapters.v17.start_set import ALLOWED_VARIABLES, v17_start_settings
from app.apply.model import Verification
from app.services.config_lifecycle import ConfigState, Evidence, Observation, derive_state, generated_artifact_state
from tests.apply.support import build_world
from tests.services.doubles import ADMIN

ROOT = Path(__file__).resolve().parents[2]
QUOTA_ANNA = "mailbox.anna@example.org.quota"
EXTERNAL_QUOTA = 321


def evidence(**changes: Any) -> Evidence:
    return Evidence(**changes)


def test_a_setting_without_any_pending_fact_has_no_state() -> None:
    assert derive_state(evidence()) is None


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"staged": True}, ConfigState.STAGED),
        ({"staged": True, "approved": True}, ConfigState.APPROVED),
        ({"approved": True, "stored_in_deployment": True}, ConfigState.STORED_IN_DEPLOYMENT),
        (
            {"approved": True, "stored_in_deployment": True, "running": Observation.DIFFERS},
            ConfigState.RESTART_REQUIRED,
        ),
        (
            {"stored_in_deployment": True, "running": Observation.MATCHES},
            ConfigState.EFFECTIVE_IN_RUNNING,
        ),
        (
            {"stored_in_deployment": True, "running": Observation.MATCHES, "verified": Verification.VERIFIED},
            ConfigState.CONFIRMED_BY_VERIFICATION,
        ),
        (
            {"stored_in_deployment": True, "running": Observation.MATCHES, "verified": Verification.MISMATCH},
            ConfigState.DEVIATING_OR_UNKNOWN,
        ),
        ({"stored_in_deployment": True, "running": Observation.UNKNOWN}, ConfigState.DEVIATING_OR_UNKNOWN),
        ({"deviates": True, "approved": True}, ConfigState.DEVIATING_OR_UNKNOWN),
    ],
)
def test_the_state_follows_the_strongest_observed_fact(facts: dict[str, Any], expected: ConfigState) -> None:
    assert derive_state(evidence(**facts)) is expected


def test_a_stored_value_needs_a_restart_only_after_the_running_container_proved_it_differs() -> None:
    stored = evidence(approved=True, stored_in_deployment=True)

    assert derive_state(stored) is ConfigState.STORED_IN_DEPLOYMENT
    assert (
        derive_state(evidence(stored_in_deployment=True, running=Observation.DIFFERS)) is ConfigState.RESTART_REQUIRED
    )


@pytest.mark.parametrize("verified", [Verification.NOT_OBSERVABLE, Verification.NOT_RUN, None])
def test_confirmation_needs_a_verified_observation(verified: Verification | None) -> None:
    state = derive_state(evidence(stored_in_deployment=True, running=Observation.MATCHES, verified=verified))

    assert state is not ConfigState.CONFIRMED_BY_VERIFICATION


def test_a_verified_step_without_an_observed_running_value_is_not_confirmed() -> None:
    state = derive_state(evidence(stored_in_deployment=True, verified=Verification.VERIFIED))
    assert state is ConfigState.DEVIATING_OR_UNKNOWN

    assert state is ConfigState.DEVIATING_OR_UNKNOWN


@pytest.mark.parametrize("running", list(Observation))
def test_a_generated_artifact_never_counts_as_an_applied_or_confirmed_state(running: Observation) -> None:
    assert generated_artifact_state(running) not in {ConfigState.CONFIRMED_BY_VERIFICATION, ConfigState.APPROVED}


def test_provisioning_stays_away_from_applies_and_snapshots() -> None:
    forbidden = {"app.apply", "app.db", "app.services.drift", "app.services.staging", "app.services.config_lifecycle"}
    imported: set[str] = set()
    for path in (ROOT / "app" / "provisioning").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)

    offenders = {name for name in imported if any(name == m or name.startswith(m + ".") for m in forbidden)}

    assert offenders == set()


def test_a_fresh_manager_has_no_snapshot_whatever_provisioning_prepared() -> None:
    world = build_world()

    assert world.snapshots() == []
    assert not world.drift.is_initialized()


def test_an_external_change_is_reported_but_never_reconciled_on_its_own() -> None:
    world = build_world()
    world.initialize()
    world.adapter.state.mailboxes["anna@example.org"]["quota_bytes"] = EXTERNAL_QUOTA
    before = world.adapter.state.snapshot()
    snapshots = len(world.snapshots())

    report = world.drift.check("start")

    assert report is not None
    assert QUOTA_ANNA in {item.key for item in report.configuration_drift}
    assert world.adapter.state.snapshot() == before
    assert len(world.snapshots()) == snapshots


def test_the_takeover_has_to_be_confirmed_explicitly_and_records_no_unknown_value_as_known() -> None:
    world = build_world()
    preview = world.drift.preview_baseline(ADMIN)

    assert world.snapshots() == []
    assert "dkim.signing.engine" in preview.unknown
    assert "dkim.signing.engine" not in preview.values


def test_the_start_set_keeps_the_function_profile_of_the_starting_proposal() -> None:
    settings = v17_start_settings(ssl_type="manual", postmaster="postmaster@example.org", hostname="mail.example.org")

    assert {key: settings[key] for key in STARTING_PROPOSAL_ENV} == STARTING_PROPOSAL_ENV
    assert STARTING_PROPOSAL_ENV == {
        "ENABLE_RSPAMD": "1",
        "ENABLE_RSPAMD_VALKEY": "1",
        "ENABLE_AMAVIS": "0",
        "ENABLE_SPAMASSASSIN": "0",
        "ENABLE_OPENDKIM": "0",
        "ENABLE_OPENDMARC": "0",
        "ENABLE_POLICYD_SPF": "0",
        "ENABLE_POSTGREY": "0",
        "ENABLE_CLAMAV": "0",
        "ENABLE_FETCHMAIL": "0",
        "ENABLE_GETMAIL": "0",
        "ENABLE_POP3": "0",
        "ENABLE_MANAGESIEVE": "0",
        "RSPAMD_GREYLISTING": "0",
        "RSPAMD_LEARN": "0",
    }
    assert set(settings) <= ALLOWED_VARIABLES
