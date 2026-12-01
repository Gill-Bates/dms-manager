#!/usr/bin/env python3
#
# tests/adapters/test_compatibility_chain.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The chain DMS image -> registered adapter -> capability matrix and contracts -> GUI holds without a fallback."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.adapters.base import Availability, ExecutionNotPermittedError, OperationCall
from app.adapters.capability_detector import CapabilityDetector
from app.adapters.capability_matrix import CompatibilityStatus, Evidence, load_matrix
from app.adapters.contract import OperationStatus, Role, VersionResult
from app.adapters.incompatible import IncompatibleDmsAdapter
from app.adapters.registry import (
    MANAGED_DIR_ENV,
    REAL_ADAPTERS,
    build_real_adapter,
    real_adapter_spec,
    start_settings_for,
)
from app.adapters.v17 import MANAGED_FILES, DmsAdapterV17
from app.adapters.version_declaration import DIGEST_ENV, REVIEWED_RELEASES, VERSION_ENV
from app.apply.deployment_export import DeploymentExportError, build_variables
from app.config.volume import ManagedVolume
from app.schemas.capabilities import Capability
from app.settings.registry import default_registry

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / ".agents" / "contracts"
UNRELEASED = "18.0.0"
FOREIGN_DIGEST = "sha256:" + "ab" * 32
_NEW_MAILBOX = {"address": "anna@example.org", "password_hash": "{SHA512-CRYPT}x"}


def _build(tmp_path: Path, **declared: str) -> object:
    environ = {MANAGED_DIR_ENV: str(tmp_path), **declared}
    return build_real_adapter(environ, MagicMock(), None)


def test_only_a_registered_and_reviewed_release_selects_an_adapter() -> None:
    assert real_adapter_spec("17.0.0") is not None
    for version in (UNRELEASED, "17.0.1", "", None):
        assert real_adapter_spec(version) is None


@pytest.mark.parametrize("version", [UNRELEASED, ""])
def test_no_start_set_exists_for_an_unreleased_or_missing_version(version: str) -> None:
    with pytest.raises(KeyError):
        start_settings_for(version)


@pytest.mark.parametrize(
    "declared",
    [
        {VERSION_ENV: UNRELEASED, DIGEST_ENV: FOREIGN_DIGEST},
    ],
)
def test_an_unreleased_declaration_builds_no_productive_adapter(tmp_path: Path, declared: dict[str, str]) -> None:
    adapter = _build(tmp_path, **declared)
    assert isinstance(adapter, IncompatibleDmsAdapter)
    assert not isinstance(adapter, DmsAdapterV17)
    assert adapter.simulated is False
    reason = adapter.version_lock_reason()
    assert reason is not None
    assert "17.0.0" in reason


def test_without_a_declaration_the_shipped_release_selects_its_adapter(tmp_path: Path) -> None:
    assert isinstance(_build(tmp_path), DmsAdapterV17)


def test_a_reviewed_declaration_selects_exactly_its_adapter(tmp_path: Path) -> None:
    adapter = _build(tmp_path, **{VERSION_ENV: "17.0.0", DIGEST_ENV: REVIEWED_RELEASES["17.0.0"]})
    assert isinstance(adapter, DmsAdapterV17)


def test_the_incompatible_adapter_locks_every_write_and_offers_no_capability(tmp_path: Path) -> None:
    adapter = _build(tmp_path, **{VERSION_ENV: UNRELEASED, DIGEST_ENV: FOREIGN_DIGEST})
    assert isinstance(adapter, IncompatibleDmsAdapter)
    assert adapter.detect_version().confirmed is False
    assert all(o.state is Availability.UNKNOWN for o in adapter.detect_capabilities())
    assert adapter.read_state(["mailbox.anna@example.org.quota"]) == {}
    read = adapter.run_operation(OperationCall(operation="list-mailboxes", role=Role.READ_ONLY))
    assert read.status is OperationStatus.UNSUPPORTED
    with pytest.raises(ExecutionNotPermittedError):
        adapter.run_operation(
            OperationCall(operation="create-mailbox", parameters=_NEW_MAILBOX, role=Role.ADMINISTRATOR)
        )

    result = CapabilityDetector(adapter, load_matrix()).detect()
    assert result.writes_enabled is False
    assert result.version is None
    assert result.status is CompatibilityStatus.VERSION_UNKNOWN
    assert result.reason == adapter.version_lock_reason()
    assert {outcome.state for outcome in result.capabilities.values()} == {Availability.UNKNOWN}
    assert set(result.capabilities) == set(Capability)


def test_every_registered_release_has_a_reviewed_digest_and_every_reviewed_release_an_adapter() -> None:
    assert set(REAL_ADAPTERS) == set(REVIEWED_RELEASES)
    for digest in REVIEWED_RELEASES.values():
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)


def test_the_reviewed_digests_equal_the_pins_of_the_integration_gate() -> None:
    gate = (ROOT / "tools" / "integration-gate" / "run.sh").read_text(encoding="utf-8")
    pinned = dict(re.findall(r"^\s*(\d+\.\d+\.\d+\)) printf '(sha256:[0-9a-f]{64})", gate, re.MULTILINE))
    assert {version.rstrip(")"): digest for version, digest in pinned.items()} == dict(REVIEWED_RELEASES)


def test_every_registered_release_has_matrix_evidence_and_a_gate_result() -> None:
    matrix = load_matrix()
    tested = {entry.version for entry in matrix.tested_versions}
    assert tested == set(REAL_ADAPTERS)
    for version in REAL_ADAPTERS:
        proven = [f for f in matrix.functions if f.evidence is Evidence.PROVEN and version in f.tested_versions]
        assert proven, f"no proven function for {version}"
        assert (CONTRACTS / "integration" / f"gate-result-{version}.json").is_file()
    for function in matrix.functions:
        assert set(function.tested_versions) <= set(REAL_ADAPTERS)


def test_every_adapter_contract_admits_every_registered_release() -> None:
    files = sorted((CONTRACTS / "dms-adapter").glob("*.json"))
    assert files
    for path in files:
        minimum = int(json.loads(path.read_text(encoding="utf-8"))["min_dms_version"].split(".")[0])
        for version in REAL_ADAPTERS:
            assert int(version.split(".")[0]) >= minimum, f"{path.name} excludes {version}"


def _v17_with_files(root: Path, confirmed: bool) -> DmsAdapterV17:
    (root / "postfix-accounts.cf").write_text("a@example.test|{SHA512-CRYPT}$6$salt$hash\n")
    version = VersionResult(version="17.0.0" if confirmed else None, confirmed=confirmed)
    return DmsAdapterV17(ManagedVolume(root, MANAGED_FILES), version=lambda: version)


@pytest.mark.parametrize("operation", ["list-mailboxes", "list-domains", "list-aliases"])
def test_version_dependent_file_reads_are_blocked_without_a_confirmed_version(tmp_path: Path, operation: str) -> None:
    adapter = _v17_with_files(tmp_path, confirmed=False)

    result = adapter.run_operation(OperationCall(operation=operation, parameters={}, role=Role.ADMINISTRATOR))

    assert result.status is not OperationStatus.SUCCEEDED
    assert result.data in (None, [])


def test_the_state_read_reports_unknown_not_a_confirmed_value_without_a_confirmed_version(tmp_path: Path) -> None:
    unconfirmed = _v17_with_files(tmp_path, confirmed=False)
    value = unconfirmed.read_state(["mailbox.a@example.test.exists"])["mailbox.a@example.test.exists"]

    assert value.state.value == "unknown"
    confirmed = _v17_with_files(tmp_path, confirmed=True)
    assert (
        confirmed.read_state(["mailbox.a@example.test.exists"])["mailbox.a@example.test.exists"].state.value
        != "unknown"
    )


def test_only_the_apply_engine_creates_the_grant_that_a_configuration_operation_needs() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    creators = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "ApplyGrant(" in path.read_text(encoding="utf-8")
        and "class ApplyGrant" not in path.read_text(encoding="utf-8")
    }

    assert creators == {"apply/engine.py"}


def test_the_bootstrap_start_set_exists_only_for_a_released_and_reviewed_version() -> None:
    released = next(iter(REAL_ADAPTERS))
    assert callable(start_settings_for(released))
    for other in ("", "17.0.1", "16.0.0", "latest"):
        with pytest.raises(KeyError):
            start_settings_for(other)


def test_a_deployment_export_cannot_be_built_without_a_released_adapter() -> None:
    with pytest.raises(DeploymentExportError):
        build_variables(IncompatibleDmsAdapter("no adapter"), {"services.rspamd.enabled": True}, {}, default_registry())
