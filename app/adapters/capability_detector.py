#!/usr/bin/env python3
#
# app/adapters/capability_detector.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Capability_Detector (Requirement 13.1, 13.2, 13.4, 13.5, 13.8, 13.9).

The detector asks the adapter and compares the answer with the Capability_Matrix. It reads nothing else:
no banner, log line, label, environment value, image tag or file of the configuration volume is a source
of a version. The adapter's version declaration (Operation 1) decides: the matrix confirms version
detection and releases write access only for a confirmed, supported release; the detector never
lifts a lock on its own. A capability counts as available or unavailable only on the basis of a status
query or observed behaviour; a value derived from configuration alone is Unknown.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.adapters.base import Availability, CapabilityObservation, DmsAdapter, EvidenceBasis
from app.adapters.capability_matrix import (
    CapabilityMatrix,
    CompatibilityStatus,
    FunctionSupport,
    VersionDetection,
    evaluate,
)
from app.db.sqlite.repositories import CapabilityRepository
from app.runtime.logging_throttle import EscalatingLog
from app.schemas.capabilities import Capability

logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)

VERSION_UNKNOWN_TEXT = "unknown"
DETECTION_PENDING_REASON = "Detection in progress"
REFRESH_FAILED_REASON = "the DMS version check could not be completed"
LOCK_REASON_FAILED_REASON = "the reason for the version lock could not be determined"
_OBSERVED_BASES = {EvidenceBasis.STATUS_QUERY, EvidenceBasis.OBSERVED_BEHAVIOUR}


class CapabilityOutcome(BaseModel):
    """One capability after the comparison: observed availability and the matrix verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Availability
    basis: EvidenceBasis | None
    support: FunctionSupport


class DetectionResult(BaseModel):
    """What the Management_App knows about the DMS version and its capabilities."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    detected_at: datetime
    version: str | None
    version_confirmed: bool
    version_detection: str
    status: CompatibilityStatus
    writes_enabled: bool
    reason: str
    simulated: bool
    capabilities: dict[Capability, CapabilityOutcome]

    def storable(self) -> dict[str, Any]:
        """The JSON stored in ``dms_capabilities.capabilities``."""
        return {
            "detected_at": self.detected_at.isoformat(),
            "version_confirmed": self.version_confirmed,
            "version_detection": self.version_detection,
            "writes_enabled": self.writes_enabled,
            "reason": self.reason,
            "simulated": self.simulated,
            "capabilities": {
                capability.value: {
                    "state": outcome.state.value,
                    "basis": None if outcome.basis is None else outcome.basis.value,
                    "support": outcome.support.value,
                }
                for capability, outcome in self.capabilities.items()
            },
        }


class CapabilityDetector:
    """Determines version and capabilities at start and again after a restart or version change."""

    def __init__(
        self,
        adapter: DmsAdapter,
        matrix: CapabilityMatrix,
        repository: CapabilityRepository | None = None,
        *,
        restart_probe: Callable[[], str | None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._adapter = adapter
        self._matrix = matrix
        self._repository = repository
        self._restart_probe = restart_probe
        self._clock = clock
        self._guard = threading.RLock()
        self._last: DetectionResult | None = None
        self._last_marker: str | None = None
        self._last_lock: str | None = None
        self._record_pending = False

    @property
    def last(self) -> DetectionResult | None:
        return self._last

    @property
    def pending(self) -> bool:
        """True until the first detection has finished; a finished detection that confirmed nothing is not pending."""
        return self._last is None

    def current(self) -> DetectionResult:
        """The last result, or until the first detection finished: unconfirmed, Unknown, writing locked.

        Never probes, so a request can call it while the first detection still runs in the background.
        """
        last = self._last
        if last is not None:
            return last
        compatibility = evaluate(self._matrix, None)
        return DetectionResult(
            detected_at=self._clock(),
            version=None,
            version_confirmed=False,
            version_detection=self._matrix.version_detection.state,
            status=compatibility.status,
            writes_enabled=False,
            reason=DETECTION_PENDING_REASON,
            simulated=self._adapter.simulated,
            capabilities={
                capability: CapabilityOutcome(
                    state=Availability.UNKNOWN, basis=None, support=compatibility.functions[capability]
                )
                for capability in Capability
            },
        )

    def detect(self) -> DetectionResult:
        """Determine version and capabilities now and store the result (Requirement 13.1, 13.2).

        Runs one at a time: a caller that arrives during a run waits for it and gets its cached probe results.
        """
        with self._guard:
            return self._detect()

    def _refresh_adapter(self) -> str | None:
        """Ask a real adapter to probe DMS now; returns the lock reason when that failed, else None."""
        refresh = getattr(self._adapter, "refresh_version", None)
        if refresh is None:
            return None
        try:
            refresh()
        except Exception:
            verdict = flaky_log.verdict("detector:refresh")
            logger.log(
                verdict.level,
                "%s%s",
                "detector refreshing the adapter's version check failed",
                verdict.suffix,
                exc_info=True,
            )
            return REFRESH_FAILED_REASON
        flaky_log.success("detector:refresh", "detector refresh of the adapter's version check")
        return None

    def _detect(
        self,
        *,
        refreshed: bool = False,
        refresh_failure: str | None = None,
        observations: dict[Capability, CapabilityObservation] | None = None,
    ) -> DetectionResult:
        started = datetime.now(UTC)
        logger.debug("detector detect start refreshed=%s", refreshed)
        if not refreshed:
            refresh_failure = self._refresh_adapter()
        version, confirmed = self._observe_version()
        if refresh_failure is not None:
            # A failed explicit refresh voids the earlier proof, whatever the adapter still caches.
            version, confirmed = None, False
        if observations is None:
            observations = self._observe_capabilities()
        compatibility = evaluate(self._matrix, version if confirmed else None)
        adapter_lock = self._version_lock()
        lock = refresh_failure or adapter_lock
        outcomes = {
            capability: self._outcome(observations.get(capability), compatibility.functions[capability])
            for capability in Capability
        }
        result = DetectionResult(
            detected_at=self._clock(),
            version=version if confirmed else None,
            version_confirmed=confirmed,
            version_detection=self._matrix.version_detection.state,
            status=compatibility.status,
            writes_enabled=compatibility.writes_enabled and lock is None,
            reason=compatibility.reason if lock is None else lock,
            simulated=self._adapter.simulated,
            capabilities=outcomes,
        )
        self._last = result
        self._last_marker = self._probe()
        self._last_lock = adapter_lock
        if logger.isEnabledFor(logging.DEBUG):
            states = [outcome.state.value for outcome in outcomes.values()]
            logger.debug(
                "detector detect done version=%s confirmed=%s status=%s writes_enabled=%s available=%d "
                "unavailable=%d unknown=%d lock=%s duration_ms=%d",
                result.version,
                confirmed,
                result.status.value,
                result.writes_enabled,
                states.count(Availability.AVAILABLE.value),
                states.count(Availability.UNAVAILABLE.value),
                states.count(Availability.UNKNOWN.value),
                "none" if lock is None else "set",
                (datetime.now(UTC) - started).total_seconds() * 1000,
            )
        if self._repository is not None:
            # Stays set when record raises, so the next poll re-detects and persists again.
            self._record_pending = True
            self._repository.record(result.version or VERSION_UNKNOWN_TEXT, result.status.value, result.storable())
            self._record_pending = False
        return result

    def poll(self) -> DetectionResult | None:
        """Re-detect after a restart, version or capability change (Requirement 13.8); None when nothing changed.

        A restart is only noticed when a probe reports a changed marker. No probe for the start time of
        the container is proven yet, so without one only a changed version answer triggers a new run.
        """
        with self._guard:
            return self._poll()

    def _poll(self) -> DetectionResult | None:
        previous = self._last
        if previous is None:
            logger.debug("detector poll first detection")
            return self._detect()
        marker = self._probe()
        refresh_failure = self._refresh_adapter()
        version, confirmed = self._observe_version()
        lock_changed = self._version_lock() != self._last_lock
        changed = (
            refresh_failure is not None
            or self._record_pending
            or lock_changed
            or marker != self._last_marker
            or (version if confirmed else None) != previous.version
        )
        logger.debug(
            "detector poll tick changed=%s marker_changed=%s version_changed=%s refresh_failed=%s "
            "lock_changed=%s record_pending=%s",
            changed,
            marker != self._last_marker,
            (version if confirmed else None) != previous.version,
            refresh_failure is not None,
            lock_changed,
            self._record_pending,
        )
        if changed:
            return self._detect(refreshed=True, refresh_failure=refresh_failure)
        # Same version and marker: a capability may still have changed its availability.
        observations = self._observe_capabilities()
        current = {
            capability: self._outcome(observations.get(capability), previous.capabilities[capability].support)
            for capability in Capability
        }
        if current == previous.capabilities:
            return None
        logger.debug("detector poll capability availability changed")
        return self._detect(refreshed=True, observations=observations)

    def _observe_version(self) -> tuple[str | None, bool]:
        try:
            answer = self._adapter.detect_version()
        except Exception:
            verdict = flaky_log.verdict("detector:version")
            logger.log(
                verdict.level, "%s%s", "detector version detection of the adapter failed", verdict.suffix, exc_info=True
            )
            return None, False
        flaky_log.success("detector:version", "detector version detection of the adapter")
        accepted = answer.confirmed and bool(answer.version)
        # A real adapter's claim does not count while the gate has not confirmed version detection.
        if accepted and not self._adapter.simulated:
            accepted = self._matrix.version_detection.state == VersionDetection.CONFIRMED
        return (answer.version if accepted else None), accepted

    def _version_lock(self) -> str | None:
        """The adapter's own reason for a locked version, so the API and the GUI can show it."""
        explain = getattr(self._adapter, "version_lock_reason", None)
        if explain is None:
            return None
        try:
            return explain()
        except Exception:
            verdict = flaky_log.verdict("detector:lock-reason")
            logger.log(verdict.level, "%s%s", "detector version lock reason failed", verdict.suffix, exc_info=True)
            return LOCK_REASON_FAILED_REASON

    def _observe_capabilities(self) -> dict[Capability, CapabilityObservation]:
        try:
            observations = self._adapter.detect_capabilities()
        except Exception:
            verdict = flaky_log.verdict("detector:capabilities")
            logger.log(verdict.level, "%s%s", "detector capability detection failed", verdict.suffix, exc_info=True)
            return {}
        flaky_log.success("detector:capabilities", "detector capability detection")
        return {observation.capability: observation for observation in observations}

    def _probe(self) -> str | None:
        if self._restart_probe is None:
            return None
        try:
            return self._restart_probe()
        except Exception:
            verdict = flaky_log.verdict("detector:restart-probe")
            logger.log(verdict.level, "%s%s", "detector restart probe failed", verdict.suffix, exc_info=True)
            return None

    @staticmethod
    def _outcome(observation: CapabilityObservation | None, support: FunctionSupport) -> CapabilityOutcome:
        if observation is None or observation.basis not in _OBSERVED_BASES:
            return CapabilityOutcome(state=Availability.UNKNOWN, basis=None, support=support)
        return CapabilityOutcome(state=observation.state, basis=observation.basis, support=support)
