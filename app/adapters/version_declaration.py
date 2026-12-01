#!/usr/bin/env python3
#
# app/adapters/version_declaration.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operator declaration of the DMS release, checked by behaviour probes (gate operation 1, Requirement 13.5).
The operator declares release and image digest at deployment; the manager does not read a release
from DMS. A pair that is not a reviewed combination, a missing declaration or probes that do not
show the expected behaviour leave the version unconfirmed, and every write stays locked.
Residual risk: the probes show plausibility, not the release. A false declaration for a
behaviourally similar image is not detected.
"""

from __future__ import annotations

import imaplib
import json
import logging
import re
import smtplib
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.adapters.contract import VersionResult

VERSION_ENV = "DMS_MANAGER_DMS_VERSION"
DIGEST_ENV = "DMS_MANAGER_DMS_IMAGE_DIGEST"
HOST_ENV = "DMS_MANAGER_DMS_HOST"
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
RELEASE_FILE = Path(__file__).with_name("dms_release.json")
SMTP_PORT = 25
IMAP_PORT = 143
HELO_NAME = "dms-manager.invalid"
EXPECTED_IMAP = ("IMAP4rev1",)
EXPECTED_SMTP = ("starttls", "size", "8bitmime")
# Postscreen holds the first greeting of a new client for several seconds.
DEFAULT_PROBE_TIMEOUT = 15.0
# One attestation reads IMAP and SMTP in turn; the whole run stays within this limit.
DEFAULT_PROBE_DEADLINE = 25.0
DEFAULT_CACHE_SECONDS = 15.0
PENDING_REASON = "the DMS version is still being checked"
_UNREACHABLE = "the behavior probes could not reach DMS"
_CHECK_FAILED = "the DMS version check failed unexpectedly"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Declaration:
    version: str
    image_digest: str


@dataclass(frozen=True)
class ShippedRelease:
    """The DMS release this manager release is reviewed against; the compose policy test reads the same file."""

    version: str
    image: str
    digest: str
    config_root: str

    @property
    def reference(self) -> str:
        return f"{self.image}:{self.version}@{self.digest}"


def load_shipped_release(path: Path = RELEASE_FILE) -> ShippedRelease:
    data = json.loads(path.read_text(encoding="utf-8"))
    release = ShippedRelease(
        str(data["version"]), str(data["image"]), str(data["digest"]).lower(), str(data["config_root"])
    )
    if not _DIGEST.fullmatch(release.digest):
        message = f"{path} holds no sha256 image digest"
        raise ValueError(message)
    return release


SHIPPED_RELEASE = load_shipped_release()
# Reviewed release and image digest pairs; keep in step with the gate (tools/integration-gate/run.sh).
REVIEWED_RELEASES: Mapping[str, str] = {SHIPPED_RELEASE.version: SHIPPED_RELEASE.digest}


@dataclass(frozen=True)
class ProbeReadings:
    """What the unauthenticated protocol probes saw; no credential is sent."""

    imap_capabilities: str
    smtp_features: str


class ProbeError(Exception):
    """A probe could not read the service; the version stays unconfirmed."""


def declaration_from_environment(environ: Mapping[str, str]) -> Declaration:
    """The deployment input when both parts are given, otherwise the release shipped with the manager."""
    version = environ.get(VERSION_ENV, "").strip()
    digest = environ.get(DIGEST_ENV, "").strip().lower()
    if version and digest:
        return Declaration(version, digest)
    return Declaration(SHIPPED_RELEASE.version, SHIPPED_RELEASE.digest)


class NetworkBehaviourProbe:
    """IMAP CAPABILITY and SMTP EHLO against the DMS container on the management network."""

    def __init__(
        self, host: str, *, timeout: float = DEFAULT_PROBE_TIMEOUT, deadline: float = DEFAULT_PROBE_DEADLINE
    ) -> None:
        self._host = host
        self._timeout = timeout
        self._deadline = deadline

    def __call__(self) -> ProbeReadings:
        end = time.monotonic() + self._deadline
        try:
            imap = self._imap(self._remaining(end))
            return ProbeReadings(imap, self._smtp(self._remaining(end)))
        except (OSError, smtplib.SMTPException, imaplib.IMAP4.error) as error:
            message = f"{type(error).__name__}: {error}"
            raise ProbeError(message) from error

    def _remaining(self, end: float) -> float:
        left = end - time.monotonic()
        if left <= 0:
            message = "the probe deadline passed"
            raise ProbeError(message)
        return min(self._timeout, left)

    def _imap(self, timeout: float) -> str:
        with imaplib.IMAP4(self._host, IMAP_PORT, timeout=timeout) as client:
            return " ".join(part.decode(errors="replace") for part in client.capability()[1] if part)

    def _smtp(self, timeout: float) -> str:
        with smtplib.SMTP(self._host, SMTP_PORT, local_hostname=HELO_NAME, timeout=timeout) as client:
            client.ehlo()
            return ",".join(sorted(client.esmtp_features))


def declaration_lock_reason(declaration: Declaration | None, readings: ProbeReadings | None) -> str | None:
    """Why writing stays locked, or None when declaration and probes agree."""
    if declaration is None:
        return "no DMS version declaration (version and image digest) given"
    if not _DIGEST.fullmatch(declaration.image_digest):
        return "the declared image digest does not have the form sha256:<64 hex characters>"
    if REVIEWED_RELEASES.get(declaration.version) != declaration.image_digest:
        return f"the declared pair {declaration.version} and image digest is not a verified combination"
    if readings is None:
        return _UNREACHABLE
    missing = [m for m in EXPECTED_IMAP if m not in readings.imap_capabilities]
    missing += [m for m in EXPECTED_SMTP if m not in readings.smtp_features]
    return f"the behavior probes do not match the declaration (missing: {', '.join(missing)})" if missing else None


class VersionAttestation:
    """Version provider of the real adapter: declaration plus probes, cached for a short time."""

    def __init__(
        self,
        declaration: Declaration | None,
        probe: Callable[[], ProbeReadings] | None,
        *,
        cache_seconds: float = DEFAULT_CACHE_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        background: bool = False,
    ) -> None:
        self._declaration = declaration
        self._probe = probe
        self._cache_seconds = cache_seconds
        self._monotonic = monotonic
        self._background = background
        self._guard = threading.Lock()
        self._probe_lock = threading.Lock()
        self._refreshing = False
        self._checked_at: float | None = None
        self._reason: str | None = PENDING_REASON if background else None

    @property
    def lock_reason(self) -> str | None:
        """The reason of the latest check; None while the declaration is confirmed."""
        self._current()
        return self._reason

    def __call__(self) -> VersionResult:
        self._current()
        if self._reason is None and self._declaration is not None:
            return VersionResult(version=self._declaration.version, confirmed=True)
        return VersionResult(version=None, confirmed=False)

    def refresh(self) -> None:
        """Probe now, whatever the cache holds; the detection and every Apply use this."""
        self._refresh(force=True)

    def _current(self) -> None:
        """Foreground mode probes when the cache expired; background mode never waits for DMS."""
        if not self._background:
            self._refresh()
            return
        with self._guard:
            if self._cache_fresh() or self._refreshing:
                return
            self._refreshing = True
        threading.Thread(target=self._refresh, kwargs={"force": True}, name="version-refresh", daemon=True).start()

    def _refresh(self, *, force: bool = False) -> None:
        with self._probe_lock:
            if not force and self._cache_fresh():
                return
            try:
                reason = self._derive_reason()
            except Exception:
                logger.warning("the DMS version check failed unexpectedly", exc_info=True)
                reason = _CHECK_FAILED
            with self._guard:
                self._reason = reason
                # Stamped after the probe: a slow or failing probe must not expire its own result.
                self._checked_at = self._monotonic()
                self._refreshing = False

    def _derive_reason(self) -> str | None:
        readings = self._read()
        reason = declaration_lock_reason(self._declaration, readings)
        if reason == _UNREACHABLE and self._probe is None:
            return "no behavior probes configured (DMS host missing)"
        return reason

    def _cache_fresh(self) -> bool:
        return self._checked_at is not None and self._monotonic() - self._checked_at < self._cache_seconds

    def _read(self) -> ProbeReadings | None:
        if self._declaration is None or self._probe is None:
            return None
        try:
            return self._probe()
        except ProbeError:
            return None
