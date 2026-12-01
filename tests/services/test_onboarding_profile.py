#!/usr/bin/env python3
#
# tests/services/test_onboarding_profile.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mailserver profile of the wizard: recommended DMS 17 values against the start set and the capability matrix."""

from __future__ import annotations

from app.adapters.capability_matrix import Evidence, load_matrix
from app.adapters.v17.definitions import STARTING_PROPOSAL_ENV
from app.adapters.v17.start_set import v17_start_settings
from app.services.onboarding_profile import assess_profile, recommended_profile
from app.settings.registry import default_registry


def test_the_recommended_profile_is_exactly_the_starting_proposal() -> None:
    assert recommended_profile() == STARTING_PROPOSAL_ENV


def test_the_recommended_profile_is_what_the_start_artifact_will_carry() -> None:
    settings = v17_start_settings(ssl_type="manual", postmaster="postmaster@acme-corp.de", hostname="mail.acme-corp.de")
    assert {name: settings[name] for name in recommended_profile()} == recommended_profile()


def test_every_variable_has_an_entry_and_none_is_added_or_dropped() -> None:
    assessment = assess_profile(load_matrix())
    assert {entry.variable for entry in assessment.entries} == set(STARTING_PROPOSAL_ENV)
    assert {entry.variable: entry.value for entry in assessment.entries} == STARTING_PROPOSAL_ENV


def test_registered_settings_use_their_logical_key_and_exist_in_the_registry() -> None:
    registry = default_registry()
    assessment = assess_profile(load_matrix(), registry)
    keyed = {entry.variable: entry.key for entry in assessment.entries}
    assert keyed["ENABLE_RSPAMD"] == "services.rspamd.enabled"
    assert keyed["RSPAMD_GREYLISTING"] == "spam.greylisting.enabled"
    for key in filter(None, keyed.values()):
        registry.lookup(key)


def test_a_variable_without_a_registry_setting_is_reported_not_hidden() -> None:
    entries = {entry.variable: entry for entry in assess_profile(load_matrix()).entries}
    assert entries["ENABLE_RSPAMD_VALKEY"].key is None


BASELINE = {
    "ENABLE_RSPAMD": "1",
    "ENABLE_RSPAMD_VALKEY": "1",
    **dict.fromkeys(
        (
            "ENABLE_MANAGESIEVE",
            "RSPAMD_GREYLISTING",
            "RSPAMD_LEARN",
            "ENABLE_CLAMAV",
            "ENABLE_AMAVIS",
            "ENABLE_SPAMASSASSIN",
            "ENABLE_OPENDKIM",
            "ENABLE_OPENDMARC",
            "ENABLE_POLICYD_SPF",
            "ENABLE_POSTGREY",
            "ENABLE_POP3",
            "ENABLE_FETCHMAIL",
            "ENABLE_GETMAIL",
        ),
        "0",
    ),
}


def test_the_baseline_is_the_secure_minimal_profile_and_the_registry_defaults_agree() -> None:
    assert recommended_profile() == BASELINE
    assessment = assess_profile(load_matrix())
    differing = {entry.variable for entry in assessment.entries if entry.matches_registry_default is False}
    assert differing == set()


def test_evidence_comes_from_the_matrix_and_unlisted_variables_are_not_in_the_matrix() -> None:
    matrix = load_matrix()
    listed = {variable.name: variable.verification.value for entry in matrix.functions for variable in entry.variables}
    for entry in assess_profile(matrix).entries:
        assert entry.evidence == listed.get(entry.variable, "not_in_matrix")


def test_undocumented_evidence_is_no_conflict() -> None:
    assessment = assess_profile(load_matrix())
    assert any(entry.evidence != "verified" for entry in assessment.entries)
    assert assessment.conflicts == ()


def test_a_value_the_matrix_proves_unsupported_is_a_conflict() -> None:
    matrix = load_matrix()
    functions = [
        function.model_copy(update={"evidence": Evidence.NOT_FEASIBLE, "tested_versions": []})
        if any(variable.name == "ENABLE_CLAMAV" for variable in function.variables)
        else function
        for function in matrix.functions
    ]
    conflicts = assess_profile(matrix.model_copy(update={"functions": functions})).conflicts
    assert "ENABLE_CLAMAV" in conflicts
