#!/usr/bin/env python3
#
# tests/adapters/test_capability_detector.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Capability_Detector: the gate state, no derived versions, Property 6 (Unknown stays Unknown)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import app.adapters.capability_detector as detector_module
from app.adapters.base import Availability, CapabilityObservation, EvidenceBasis
from app.adapters.capability_detector import VERSION_UNKNOWN_TEXT, CapabilityDetector
from app.adapters.capability_matrix import (
    CompatibilityStatus,
    FunctionSupport,
    VersionDetection,
    WriteAccess,
    load_matrix,
)
from app.adapters.contract import VersionResult
from app.adapters.simulated import SimulatedDmsAdapter, SimulationOptions
from app.adapters.version_declaration import REVIEWED_RELEASES, Declaration, ProbeReadings, VersionAttestation
from app.db.sqlite.connection import Database
from app.db.sqlite.repositories import CapabilityRepository
from app.schemas.capabilities import Capability
from tests.services.doubles import NoOperationAdapter

MATRIX = load_matrix()
EXAMPLES = settings(max_examples=100, deadline=None)
TESTED_VERSION = MATRIX.tested_versions[0].version
TWO, THREE = 2, 3


class FakeAdapter(NoOperationAdapter):
    """A non-simulated adapter whose detection answers the test controls."""

    def __init__(
        self,
        version: VersionResult | Exception | None = None,
        observations: list[CapabilityObservation] | Exception | None = None,
    ) -> None:
        self.version = version if version is not None else VersionResult(version=None, confirmed=False)
        self.observations = observations if observations is not None else []

    def detect_version(self) -> VersionResult:
        if isinstance(self.version, Exception):
            raise self.version
        return self.version

    def detect_capabilities(self) -> list[CapabilityObservation]:
        if isinstance(self.observations, Exception):
            raise self.observations
        return self.observations


observation_lists = st.lists(
    st.builds(
        CapabilityObservation,
        capability=st.sampled_from(list(Capability)),
        state=st.sampled_from(list(Availability)),
        basis=st.one_of(st.none(), st.sampled_from(list(EvidenceBasis))),
    ),
    max_size=40,
)


def test_default_result_is_version_unknown_with_locked_writes() -> None:
    result = CapabilityDetector(SimulatedDmsAdapter(), MATRIX).detect()
    assert result.version is None
    assert result.version_confirmed is False
    assert result.version_detection == "confirmed"
    assert result.status is CompatibilityStatus.VERSION_UNKNOWN
    assert result.writes_enabled is False
    assert result.simulated is True
    assert all(outcome.support is FunctionSupport.UNVERIFIED for outcome in result.capabilities.values())


def test_before_the_first_detection_the_current_result_is_pending_unknown_and_locked_without_probing() -> None:
    adapter = FakeAdapter(version=RuntimeError("must not be asked"))
    detector = CapabilityDetector(adapter, MATRIX)
    pending = detector.current()
    assert (pending.version, pending.version_confirmed, pending.writes_enabled) == (None, False, False)
    assert pending.reason == "Detection in progress"
    assert {outcome.state for outcome in pending.capabilities.values()} == {Availability.UNKNOWN}
    assert detector.last is None
    detector.detect()
    assert detector.current() is detector.last


def test_a_listed_version_is_restricted_and_writes_are_released_after_the_gate() -> None:
    adapter = SimulatedDmsAdapter(options=SimulationOptions(simulated_version=TESTED_VERSION))
    result = CapabilityDetector(adapter, MATRIX).detect()
    assert result.version == TESTED_VERSION
    assert result.status is CompatibilityStatus.RESTRICTED
    assert result.writes_enabled is True


@pytest.mark.parametrize("version", ["17", "17.0", "17.0.1", "v17.0.0", "18.0.0"])
def test_a_version_that_is_not_listed_is_unsupported_whatever_it_resembles(version: str) -> None:
    adapter = SimulatedDmsAdapter(options=SimulationOptions(simulated_version=version))
    result = CapabilityDetector(adapter, MATRIX).detect()
    assert result.status is CompatibilityStatus.UNSUPPORTED
    assert result.writes_enabled is False


def test_a_real_adapter_confirms_a_version_once_the_matrix_confirms_detection() -> None:
    adapter = FakeAdapter(VersionResult(version=TESTED_VERSION, confirmed=True))
    result = CapabilityDetector(adapter, MATRIX).detect()
    assert result.version == TESTED_VERSION
    assert result.status is CompatibilityStatus.RESTRICTED


def test_an_unconfirmed_version_answer_is_never_used_even_with_a_plausible_number() -> None:
    adapter = FakeAdapter(VersionResult(version=TESTED_VERSION, confirmed=False))
    result = CapabilityDetector(adapter, MATRIX).detect()
    assert result.version is None
    assert result.status is CompatibilityStatus.VERSION_UNKNOWN


def test_writes_stay_locked_for_an_unknown_version_even_if_the_matrix_were_released() -> None:
    released = MATRIX.model_copy(
        update={
            "version_detection": MATRIX.version_detection.model_copy(update={"state": VersionDetection.CONFIRMED}),
            "write_access": MATRIX.write_access.model_copy(update={"state": WriteAccess.RELEASED}),
        }
    )
    unknown = CapabilityDetector(FakeAdapter(), released).detect()
    assert unknown.writes_enabled is False
    assert unknown.status is CompatibilityStatus.VERSION_UNKNOWN
    unlisted = CapabilityDetector(FakeAdapter(VersionResult(version="19.0.0", confirmed=True)), released).detect()
    assert unlisted.writes_enabled is False


def test_no_environment_label_tag_or_config_file_becomes_a_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("DMS_VERSION", "IMAGE_TAG", "DMS_IMAGE", "VERSION", "org.opencontainers.image.version"):
        monkeypatch.setenv(name, TESTED_VERSION)
    (tmp_path / "VERSION").write_text(TESTED_VERSION)
    (tmp_path / "postfix-main.cf").write_text(f"smtpd_banner = ESMTP {TESTED_VERSION}\n")
    monkeypatch.chdir(tmp_path)
    for adapter in (FakeAdapter(), SimulatedDmsAdapter()):
        result = CapabilityDetector(adapter, MATRIX).detect()
        assert result.version is None
        assert result.status is CompatibilityStatus.VERSION_UNKNOWN
        assert result.writes_enabled is False


def test_banners_logs_labels_and_tags_offered_by_the_adapter_never_become_a_version() -> None:
    class Chatty(FakeAdapter):
        banner = f"220 mail ESMTP Postfix ({TESTED_VERSION})"
        log_lines = (f"docker-mailserver {TESTED_VERSION} started",)
        tag = f"mailserver/docker-mailserver:{TESTED_VERSION}"

    result = CapabilityDetector(Chatty(), MATRIX).detect()
    assert result.version is None
    assert result.status is CompatibilityStatus.VERSION_UNKNOWN
    assert result.writes_enabled is False


def test_the_detector_module_has_no_path_to_banners_logs_environment_or_files() -> None:
    source = Path(detector_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    }
    imported |= {
        node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    }
    allowed_modules = {"__future__", "logging", "threading", "collections", "datetime", "typing", "pydantic", "app"}
    assert imported <= allowed_modules, (
        "a new import of the detector needs a review against the no-derived-version rule"
    )
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & {"environ", "getenv", "read_text", "read_bytes", "open", "Popen", "run", "check_output"}


# Property 6: Unknown stays Unknown


@EXAMPLES
@given(observations=observation_lists)
def test_property_6_only_status_or_behaviour_evidence_makes_a_capability_known(
    observations: list[CapabilityObservation],
) -> None:
    result = CapabilityDetector(FakeAdapter(observations=observations), MATRIX).detect()
    reported: dict[Capability, CapabilityObservation] = {}
    for observation in observations:
        reported[observation.capability] = observation
    for capability in Capability:
        outcome = result.capabilities[capability]
        observation = reported.get(capability)
        proven = observation is not None and observation.basis in {
            EvidenceBasis.STATUS_QUERY,
            EvidenceBasis.OBSERVED_BEHAVIOUR,
        }
        if proven:
            assert observation is not None
            assert outcome.state is observation.state
            assert outcome.basis is observation.basis
        else:
            assert outcome.state is Availability.UNKNOWN
            assert outcome.basis is None


@EXAMPLES
@given(state=st.sampled_from([Availability.AVAILABLE, Availability.UNAVAILABLE]))
def test_property_6_a_value_derived_from_configuration_alone_is_unknown(state: Availability) -> None:
    observations = [
        CapabilityObservation(capability=capability, state=state, basis=EvidenceBasis.CONFIGURATION_VALUE)
        for capability in Capability
    ]
    result = CapabilityDetector(FakeAdapter(observations=observations), MATRIX).detect()
    assert {outcome.state for outcome in result.capabilities.values()} == {Availability.UNKNOWN}


def test_property_6_a_failing_adapter_leaves_everything_unknown() -> None:
    adapter = FakeAdapter(version=RuntimeError("down"), observations=RuntimeError("down"))
    result = CapabilityDetector(adapter, MATRIX).detect()
    assert result.status is CompatibilityStatus.VERSION_UNKNOWN
    assert result.writes_enabled is False
    assert {outcome.state for outcome in result.capabilities.values()} == {Availability.UNKNOWN}


def test_the_simulated_adapter_reports_unproven_capabilities_as_unknown() -> None:
    result = CapabilityDetector(SimulatedDmsAdapter(), MATRIX).detect()
    assert result.capabilities[Capability.VERSION_DETECTION].state is Availability.UNKNOWN
    assert result.capabilities[Capability.DKIM_STATUS].state is Availability.UNKNOWN
    assert result.capabilities[Capability.MAIL_QUEUE_WRITE].state is Availability.UNAVAILABLE
    assert result.capabilities[Capability.MAILBOX_MANAGEMENT].state is Availability.AVAILABLE


# Storage and re-detection (Requirement 13.1, 13.2, 13.8)


def test_the_result_is_stored_in_dms_capabilities(database: Database) -> None:
    repository = CapabilityRepository(database)
    result = CapabilityDetector(SimulatedDmsAdapter(), MATRIX, repository).detect()
    stored = repository.latest()
    assert stored is not None
    assert stored["version"] == VERSION_UNKNOWN_TEXT
    assert stored["compat_status"] == result.status.value
    assert stored["capabilities"]["writes_enabled"] is False
    assert stored["capabilities"]["simulated"] is True
    assert stored["capabilities"]["capabilities"]["mail_queue_write"]["state"] == "unavailable"


def test_a_changed_restart_marker_triggers_a_new_detection() -> None:
    markers = iter(["boot-1", "boot-1", "boot-2"])
    detector = CapabilityDetector(SimulatedDmsAdapter(), MATRIX, restart_probe=lambda: next(markers))
    first = detector.detect()
    assert detector.poll() is None
    renewed = detector.poll()
    assert renewed is not None
    assert renewed.detected_at >= first.detected_at


def test_a_version_change_triggers_a_new_detection() -> None:
    adapter = FakeAdapter()
    detector = CapabilityDetector(adapter, MATRIX)
    detector.detect()
    assert detector.poll() is None
    adapter.version = VersionResult(version="19.0.0", confirmed=True)
    changed = detector.poll()
    assert changed is not None
    assert changed.status is CompatibilityStatus.UNSUPPORTED
    simulated = SimulatedDmsAdapter(options=SimulationOptions(simulated_version="17.0.0"))
    detector = CapabilityDetector(simulated, MATRIX)
    first = detector.detect()
    assert first.version == "17.0.0"
    assert detector.poll() is None


def test_without_a_restart_probe_a_restart_is_not_noticed() -> None:
    detector = CapabilityDetector(SimulatedDmsAdapter(), MATRIX)
    detector.detect()
    assert detector.poll() is None
    assert detector.last is not None


def test_a_detection_event_probes_the_version_once() -> None:
    class Counting(FakeAdapter):
        probes = 0

        def refresh_version(self) -> None:
            self.probes += 1

    adapter = Counting()
    detector = CapabilityDetector(adapter, MATRIX)
    detector.detect()
    assert adapter.probes == 1
    assert detector.poll() is None
    assert adapter.probes == TWO
    adapter.version = VersionResult(version="19.0.0", confirmed=True)
    assert detector.poll() is not None
    assert adapter.probes == THREE


class _AttestedAdapter(FakeAdapter):
    """A real-adapter stand-in wired to a VersionAttestation like DmsAdapterV17 does."""

    def __init__(self, attestation: VersionAttestation) -> None:
        super().__init__()
        self.attestation = attestation

    def detect_version(self) -> VersionResult:
        return self.attestation()

    def refresh_version(self) -> None:
        self.attestation.refresh()

    def version_lock_reason(self) -> str | None:
        return self.attestation.lock_reason


def test_a_failed_refresh_after_a_successful_attestation_locks_writing_and_marks_the_version_unverified() -> None:
    readings = [ProbeReadings("IMAP4rev1", "size,starttls,8bitmime")]

    def probe() -> ProbeReadings:
        if not readings:
            message = "unexpected probe failure"
            raise RuntimeError(message)
        return readings.pop()

    declaration = Declaration(TESTED_VERSION, REVIEWED_RELEASES[TESTED_VERSION])
    detector = CapabilityDetector(_AttestedAdapter(VersionAttestation(declaration, probe)), MATRIX)
    assert detector.detect().writes_enabled is True
    failed = detector.detect()
    assert (failed.writes_enabled, failed.version_confirmed, failed.version) == (False, False, None)
    assert failed.status is CompatibilityStatus.VERSION_UNKNOWN


def test_a_failing_adapter_refresh_never_keeps_the_previous_confirmed_answer() -> None:
    class Stale(FakeAdapter):
        fail = True

        def refresh_version(self) -> None:
            if self.fail:
                message = "refresh failed"
                raise RuntimeError(message)

    adapter = Stale(VersionResult(version=TESTED_VERSION, confirmed=True))
    detector = CapabilityDetector(adapter, MATRIX)
    result = detector.detect()
    assert (result.writes_enabled, result.version_confirmed, result.version) == (False, False, None)
    assert result.reason
    adapter.fail = False
    assert detector.detect().writes_enabled is True


def test_a_failing_refresh_found_by_a_poll_replaces_a_confirmed_result() -> None:
    class Flaky(FakeAdapter):
        fail = False

        def refresh_version(self) -> None:
            if self.fail:
                message = "refresh failed"
                raise RuntimeError(message)

    adapter = Flaky(VersionResult(version=TESTED_VERSION, confirmed=True))
    detector = CapabilityDetector(adapter, MATRIX)
    assert detector.detect().writes_enabled is True
    adapter.fail = True
    renewed = detector.poll()
    assert renewed is not None
    assert (renewed.writes_enabled, renewed.version_confirmed) == (False, False)


def test_a_poll_at_an_unchanged_version_notices_a_capability_going_unavailable() -> None:
    capability = next(iter(Capability))

    def observed(state: Availability) -> list[CapabilityObservation]:
        return [CapabilityObservation(capability=capability, state=state, basis=EvidenceBasis.STATUS_QUERY)]

    adapter = FakeAdapter(VersionResult(version=TESTED_VERSION, confirmed=True), observed(Availability.AVAILABLE))
    detector = CapabilityDetector(adapter, MATRIX)
    assert detector.detect().capabilities[capability].state is Availability.AVAILABLE
    assert detector.poll() is None
    adapter.observations = observed(Availability.UNAVAILABLE)
    renewed = detector.poll()
    assert renewed is not None
    assert renewed.capabilities[capability].state is Availability.UNAVAILABLE
    assert detector.poll() is None


def test_a_poll_follows_a_changed_lock_reason_at_otherwise_stable_observations() -> None:
    class Lockable(FakeAdapter):
        lock: str | None = None

        def version_lock_reason(self) -> str | None:
            return self.lock

    adapter = Lockable(VersionResult(version=TESTED_VERSION, confirmed=True))
    detector = CapabilityDetector(adapter, MATRIX)
    assert detector.detect().writes_enabled is True
    assert detector.poll() is None
    adapter.lock = "locked by the adapter"
    locked = detector.poll()
    assert locked is not None
    assert (locked.writes_enabled, locked.reason) == (False, "locked by the adapter")
    assert detector.poll() is None
    adapter.lock = None
    released = detector.poll()
    assert released is not None
    assert released.writes_enabled is True
    assert detector.poll() is None


def test_a_failed_record_is_retried_by_the_next_poll(database: Database) -> None:
    class FailingOnce(CapabilityRepository):
        failures = 1

        def record(self, version: str, compat_status: str, capabilities: object) -> int:
            if self.failures:
                self.failures -= 1
                message = "database is locked"
                raise RuntimeError(message)
            return super().record(version, compat_status, capabilities)

    repository = FailingOnce(database)
    detector = CapabilityDetector(SimulatedDmsAdapter(), MATRIX, repository)
    with pytest.raises(RuntimeError, match="database is locked"):
        detector.detect()
    assert repository.latest() is None
    assert detector.poll() is not None
    assert repository.latest() is not None
    assert detector.poll() is None


def test_an_error_while_deriving_the_lock_reason_counts_as_locked_with_a_reason() -> None:
    class Broken(FakeAdapter):
        def version_lock_reason(self) -> str | None:
            message = "reason failed"
            raise RuntimeError(message)

    result = CapabilityDetector(Broken(VersionResult(version=TESTED_VERSION, confirmed=True)), MATRIX).detect()
    assert result.writes_enabled is False
    assert result.reason


def test_detect_and_poll_log_their_summary_and_a_failing_adapter_stays_debug_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = FakeAdapter(version=RuntimeError("secret-token-123"))
    detector = CapabilityDetector(adapter, MATRIX)
    with caplog.at_level("DEBUG", logger="app.adapters.capability_detector"):
        detector.detect()
        detector.poll()
    assert "detector detect start" in caplog.text
    assert "detector detect done version=None confirmed=False" in caplog.text
    assert "detector poll tick changed=False" in caplog.text
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.fixture(autouse=True)
def _fresh_log_state() -> None:
    detector_module.flaky_log.clear()
