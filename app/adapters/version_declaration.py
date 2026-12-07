#!/usr/bin/env python3
#
# app/adapters/version_declaration.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operator declaration of the DMS release, checked by behaviour probes (gate operation 1, Requirement 13.5).
The operator declares release and image digest at deployment; the manager does not read a release
from DMS; without any declaration the shipped release applies. A pair that is not a reviewed combination, a
partial declaration or probes that do not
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
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from app.adapters import net_connect
from app.adapters.contract import VersionResult
from app.runtime.logging_throttle import EscalatingLog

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
# Budget of one IMAP plus SMTP run, not a hard deadline: each phase gets the time left, but connect and greeting
# share one socket timeout per blocking read, so a slow or trickling peer can still stretch the run.
DEFAULT_PROBE_DEADLINE = 25.0
# A confirmed result is re-read on this interval; the drift poll and every Apply refresh sooner when needed.
DEFAULT_CACHE_SECONDS = 60.0
# A probe that could not reach DMS is repeated sooner than a confirmed result expires; the last step repeats.
FAILURE_RETRY_SECONDS = (2.0, 5.0, 10.0)
# A forced refresh reads again only when the last probe is older; below the shortest failure retry above.
REFRESH_REUSE_SECONDS = 2.0
PENDING_REASON = "the DMS version is still being checked"
_UNREACHABLE = "the behavior probes could not reach DMS"
_CHECK_FAILED = "the DMS version check failed unexpectedly"
_NO_PROBES = "no behavior probes configured (DMS host missing)"


class LockState(StrEnum):
    """Stable identifier of a version-lock reason; consumers match this, never the reason text."""

    CHECKING = "checking"
    UNREACHABLE = "unreachable"
    CHECK_FAILED = "check_failed"
    NO_PROBES = "no_probes"
    NO_DECLARATION = "no_declaration"
    BAD_DIGEST = "bad_digest"
    UNVERIFIED_PAIR = "unverified_pair"
    BEHAVIOR_MISMATCH = "behavior_mismatch"
    UNCONFIRMED = "unconfirmed"


_TRANSIENT = frozenset({LockState.UNREACHABLE, LockState.CHECK_FAILED})


@dataclass(frozen=True)
class Lock:
    state: LockState
    reason: str


logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)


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
    """The shipped release when neither part is given, otherwise the deployment input as is.

    A partial declaration is returned unchanged so that ``declaration_lock`` refuses it instead of
    silently replacing it with the shipped release.
    """
    version = environ.get(VERSION_ENV, "").strip()
    digest = environ.get(DIGEST_ENV, "").strip().lower()
    if not version and not digest:
        return Declaration(SHIPPED_RELEASE.version, SHIPPED_RELEASE.digest)
    return Declaration(version, digest)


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
            imap = self._imap(end)
            return ProbeReadings(imap, self._smtp(end))
        except (OSError, smtplib.SMTPException, imaplib.IMAP4.error) as error:
            message = f"{type(error).__name__}: {error}"
            raise ProbeError(message) from error

    def _remaining(self, end: float) -> float:
        left = end - time.monotonic()
        if left <= 0:
            message = "the probe deadline passed"
            raise ProbeError(message)
        return min(self._timeout, left)

    def _bound(self, sock: socket.socket, end: float, *, closing: bool = False) -> None:
        """Limit the next protocol phase to the time left; ``closing`` never raises, LOGOUT and QUIT absorb it."""
        sock.settimeout(max(end - time.monotonic(), 0.001) if closing else self._remaining(end))

    @contextmanager
    def _observed(self, protocol: str, port: int, timeout: float) -> Iterator[dict[str, object]]:
        """Log one protocol probe: start, connect and greeting time, result size, failure class and duration."""
        started = time.monotonic()
        seen: dict[str, object] = {}
        key = f"version-probe:{self._host}:{port}"
        logger.debug(
            "version probe start protocol=%s host=%s port=%d timeout_s=%.1f", protocol, self._host, port, timeout
        )
        try:
            yield seen
        except Exception as error:
            flaky_log.failure(
                key,
                "version probe failed protocol=%s host=%s port=%d error=%s duration_ms=%d",
                protocol,
                self._host,
                port,
                type(error).__name__,
                (time.monotonic() - started) * 1000,
            )
            raise
        total = time.monotonic() - started
        connect = float(seen.get("connect_seconds", 0.0))
        if not flaky_log.success(
            key, "version probe ok protocol=%s host=%s port=%d", protocol, self._host, port
        ) and logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "version probe ok protocol=%s host=%s port=%d connect_ms=%d greeting_ms=%d total_ms=%d items=%s",
                protocol,
                self._host,
                port,
                connect * 1000,
                max(0.0, total - connect) * 1000,
                total * 1000,
                seen.get("items"),
            )

    def _imap(self, end: float) -> str:
        timeout = self._remaining(end)
        with self._observed("imap", IMAP_PORT, timeout) as seen:
            with net_connect.IMAP4(self._host, IMAP_PORT, timeout=timeout) as client:
                seen["connect_seconds"] = client.connect_seconds
                self._bound(client.sock, end)
                text = " ".join(part.decode(errors="replace") for part in client.capability()[1] if part)
                self._bound(client.sock, end, closing=True)
            seen["items"] = len(text.split())
            return text

    def _smtp(self, end: float) -> str:
        timeout = self._remaining(end)
        with self._observed("smtp", SMTP_PORT, timeout) as seen:
            with net_connect.SMTP(self._host, SMTP_PORT, local_hostname=HELO_NAME, timeout=timeout) as client:
                seen["connect_seconds"] = client.connect_seconds
                self._bound(client.sock, end)
                client.ehlo()
                features = ",".join(sorted(client.esmtp_features))
                self._bound(client.sock, end, closing=True)
            seen["items"] = len(client.esmtp_features)
            return features


def declaration_lock(declaration: Declaration | None, readings: ProbeReadings | None) -> Lock | None:
    """Why writing stays locked, or None when declaration and probes agree."""
    if declaration is None:
        return Lock(LockState.NO_DECLARATION, "no DMS version declaration (version and image digest) given")
    if not _DIGEST.fullmatch(declaration.image_digest):
        return Lock(LockState.BAD_DIGEST, "the declared image digest does not have the form sha256:<64 hex characters>")
    if REVIEWED_RELEASES.get(declaration.version) != declaration.image_digest:
        reason = f"the declared pair {declaration.version} and image digest is not a verified combination"
        return Lock(LockState.UNVERIFIED_PAIR, reason)
    if readings is None:
        return Lock(LockState.UNREACHABLE, _UNREACHABLE)
    imap_tokens = {token.casefold() for token in readings.imap_capabilities.split()}
    smtp_keywords = {feature.strip().casefold() for feature in readings.smtp_features.split(",")}
    missing = [m for m in EXPECTED_IMAP if m.casefold() not in imap_tokens]
    missing += [m for m in EXPECTED_SMTP if m.casefold() not in smtp_keywords]
    if not missing:
        return None
    reason = f"the behavior probes do not match the declaration (missing: {', '.join(missing)})"
    return Lock(LockState.BEHAVIOR_MISMATCH, reason)


def declaration_lock_reason(declaration: Declaration | None, readings: ProbeReadings | None) -> str | None:
    """Why writing stays locked, or None when declaration and probes agree."""
    lock = declaration_lock(declaration, readings)
    return None if lock is None else lock.reason


def _state_name(lock: Lock | None) -> str:
    return "confirmed" if lock is None else lock.state.value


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
        # A forced refresh reuses a result younger than this; the deployment sets it, 0 always probes.
        self.reuse_seconds = 0.0
        self._declaration = declaration
        self._probe = probe
        self._cache_seconds = cache_seconds
        self._monotonic = monotonic
        self._background = background
        self._guard = threading.Lock()
        self._probe_lock = threading.Lock()
        self._refreshing = False
        self._checked_at: float | None = None
        self._failures = 0
        self._lock: Lock | None = Lock(LockState.CHECKING, PENDING_REASON) if background else None

    @property
    def lock_reason(self) -> str | None:
        """The reason of the latest check; None while the declaration is confirmed."""
        self._current()
        return None if self._lock is None else self._lock.reason

    @property
    def lock_state(self) -> LockState | None:
        """The state of the latest check; None while the declaration is confirmed."""
        self._current()
        return None if self._lock is None else self._lock.state

    def __call__(self) -> VersionResult:
        self._current()
        if self._lock is None and self._declaration is not None:
            return VersionResult(version=self._declaration.version, confirmed=True)
        return VersionResult(version=None, confirmed=False)

    def refresh(self) -> None:
        """Probe now, whatever the cache holds; the detection and every Apply use this.

        A result younger than ``reuse_seconds`` (also one a concurrent probe just stored) is not probed again.
        """
        self._refresh(force=True, reusable=True)

    def _current(self) -> None:
        """Foreground mode probes when the cache expired; background mode never waits for DMS."""
        if not self._background:
            self._refresh()
            return
        with self._guard:
            if self._cache_fresh() or self._refreshing:
                return
            self._refreshing = True
        logger.debug("version refresh thread start")
        threading.Thread(target=self._refresh, kwargs={"force": True}, name="version-refresh", daemon=True).start()

    def _refresh(self, *, force: bool = False, reusable: bool = False) -> None:
        with self._probe_lock:
            if not force and self._cache_fresh():
                return
            if reusable and self._reusable():
                return
            started = time.monotonic()
            try:
                lock = self._derive_lock()
            except Exception:
                logger.warning("the DMS version check failed unexpectedly", exc_info=True)
                lock = Lock(LockState.CHECK_FAILED, _CHECK_FAILED)
            with self._guard:
                self._log_transition(self._lock, lock, started)
                self._lock = lock
                transient = lock is not None and lock.state in _TRANSIENT
                self._failures = self._failures + 1 if transient else 0
                # Stamped after the probe: a slow or failing probe must not expire its own result.
                self._checked_at = self._monotonic()
                self._refreshing = False

    def _reusable(self) -> bool:
        if self._checked_at is None or self.reuse_seconds <= 0:
            return False
        age = self._monotonic() - self._checked_at
        if age >= self.reuse_seconds:
            return False
        logger.debug("version refresh reused result age_s=%.1f reuse_s=%.1f", age, self.reuse_seconds)
        return True

    def _log_transition(self, old: Lock | None, new: Lock | None, started: float) -> None:
        """Log a lock-state change; a failure of the probe itself is logged by the probe, a repeat is no change."""
        before = "unchecked" if self._checked_at is None else _state_name(old)
        after = _state_name(new)
        duration_ms = (time.monotonic() - started) * 1000
        if before == after:
            logger.debug("version check finished lock=%s duration_ms=%d", after, duration_ms)
            return
        reason = "" if new is None else new.reason
        if new is None:
            if not flaky_log.success("version-lock", "version lock %s -> confirmed", before):
                logger.debug(
                    "version lock %s -> confirmed after %d failed probes duration_ms=%d",
                    before,
                    self._failures,
                    duration_ms,
                )
        elif new.state in _TRANSIENT:
            flaky_log.failure("version-lock", "version lock %s -> %s reason=%s", before, after, reason)
        elif new.state is LockState.CHECKING:
            logger.debug("version lock %s -> %s", before, after)
        else:
            logger.warning("version lock %s -> %s reason=%s", before, after, reason)

    def _derive_lock(self) -> Lock | None:
        readings = self._read()
        lock = declaration_lock(self._declaration, readings)
        if lock is not None and lock.state is LockState.UNREACHABLE and self._probe is None:
            return Lock(LockState.NO_PROBES, _NO_PROBES)
        return lock

    def _cache_fresh(self) -> bool:
        if self._checked_at is None:
            return False
        ttl = self._cache_seconds
        if self._failures:
            ttl = min(ttl, FAILURE_RETRY_SECONDS[min(self._failures, len(FAILURE_RETRY_SECONDS)) - 1])
        age = self._monotonic() - self._checked_at
        if age < ttl:
            return True
        logger.debug("version cache expired age_s=%.1f ttl_s=%.1f failed_probes=%d", age, ttl, self._failures)
        return False

    def _read(self) -> ProbeReadings | None:
        if self._declaration is None or self._probe is None:
            return None
        try:
            return self._probe()
        except ProbeError:
            return None
