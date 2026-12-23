#!/usr/bin/env python3
#
# app/services/update_check.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Update check against GitHub ``releases/latest`` for the manager and, for information only, for DMS.

The request goes to one fixed HTTPS URL per subject (``gillbates_github_release_checker``). It carries no
project data, no credential and no user-controlled part. It follows only bounded redirects on that host and reads a
bounded body.
A result is cached for 24 hours and refreshed by a background loop; a check that has not run is *Analyzing*
and one that failed is *Unknown* with its reason, never up to date. After a 403 or 429 no request leaves
before GitHub accepts one again. The DMS result states that a newer
release exists and nothing about whether an upgrade is safe.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from gillbates_github_release_checker import (
    ReleaseCheckError,
    ReleaseHttpStatusError,
    ReleaseNotFoundError,
    Transport,
    fetch_latest_release,
    is_newer,
    parse_version,
)

from app.runtime.logging_throttle import EscalatingLog
from app.services.read_state import ReadState

logger = logging.getLogger(__name__)
flaky_log = EscalatingLog(logger)

MANAGER_REPOSITORY: Final = "Gill-Bates/dms-manager"
DMS_REPOSITORY: Final = "docker-mailserver/docker-mailserver"
CACHE_SECONDS: Final = 24 * 3600.0
FAILURE_RETRY_SECONDS: Final = 3600.0
REQUEST_TIMEOUT_SECONDS: Final = 5.0
RATE_LIMIT_STATUSES: Final = frozenset({403, 429})
MAX_TIMESTAMP_LENGTH: Final = 40
DMS_INFORMATION_ONLY: Final = "Information only: a newer DMS release does not mean an upgrade is safe for this setup."
REASON_NO_MANAGER_RELEASE: Final = "No GitHub Release has been published for the manager yet."
REASON_NO_DMS_RELEASE: Final = "GitHub reports no latest release for DMS."
REASON_NO_CURRENT: Final = "The running version is not known."
REASON_RATE_LIMITED: Final = "Not checked: GitHub limits requests at the moment."


class Subject(StrEnum):
    MANAGER = "manager"
    DMS = "dms"


class UpdateState(StrEnum):
    ANALYZING = "pending"
    UNKNOWN = "unknown"
    UP_TO_DATE = "up_to_date"
    UPDATE_AVAILABLE = "update_available"


REPOSITORIES = {Subject.MANAGER: MANAGER_REPOSITORY, Subject.DMS: DMS_REPOSITORY}


@dataclass(frozen=True, slots=True)
class UpdateResult:
    """What the About view shows for one subject; ``badge_key`` is a key of the one status vocabulary."""

    subject: Subject
    state: UpdateState
    current: str | None
    latest: str | None = None
    release_url: str | None = None
    published_at: str | None = None
    reason: str = ""
    checked_at: float | None = None  # epoch seconds of the attempt

    @property
    def information_only(self) -> bool:
        return self.subject is Subject.DMS

    @property
    def note(self) -> str:
        """The honest caveat the view prints next to a DMS result."""
        return DMS_INFORMATION_ONLY if self.information_only else ""

    @property
    def badge_key(self) -> str:
        if self.state is UpdateState.ANALYZING:
            return ReadState.PENDING.badge_key
        if self.state is UpdateState.UP_TO_DATE:
            return ReadState.KNOWN.badge_key
        if self.state is UpdateState.UPDATE_AVAILABLE:
            return "info" if self.information_only else "action_required"
        return ReadState.UNKNOWN.badge_key


def _release_date(value: object) -> str | None:
    """The release day as ``YYYY-MM-DD`` from a bounded ISO 8601 timestamp, else None (the view then omits it)."""
    if not isinstance(value, str) or len(value) > MAX_TIMESTAMP_LENGTH:
        return None
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        return None


class UpdateCheckService:
    """Caches the latest-release facts of both subjects; ``run`` refreshes them in the background."""

    def __init__(
        self,
        manager_version: Callable[[], str | None],
        dms_version: Callable[[], str | None],
        *,
        transport: Transport | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._current = {Subject.MANAGER: manager_version, Subject.DMS: dms_version}
        self._transport = transport
        self._clock = clock
        self._wall = wall_clock
        self._guard = threading.Lock()
        self._latest: dict[Subject, UpdateResult] = {}
        self._next_attempt = 0.0
        self._blocked_until = 0.0

    def result(self, subject: Subject) -> UpdateResult:
        """The cached result; *Analyzing* until the first attempt has finished, never an up-to-date guess."""
        current = self._current[subject]()
        with self._guard:
            cached = self._latest.get(subject)
        if cached is None:
            return UpdateResult(subject, UpdateState.ANALYZING, current)
        return self._evaluate(subject, cached, current)

    def refresh(self, *, force: bool = False) -> bool:
        """Fetch both subjects when the cache is due and GitHub sets no wait; True when a request round ran."""
        now = self._clock()
        with self._guard:
            if now < self._blocked_until or (not force and now < self._next_attempt):
                return False
            self._next_attempt = now + CACHE_SECONDS
        failed = False
        for subject in Subject:
            with self._guard:
                blocked = self._clock() < self._blocked_until
                cached = self._latest.get(subject)
            if blocked and cached is not None:
                continue
            if blocked:
                fetched = self._unknown(subject, self._current[subject](), REASON_RATE_LIMITED)
            else:
                fetched = self._fetch(subject)
            failed = failed or fetched.state is UpdateState.UNKNOWN
            with self._guard:
                self._latest[subject] = fetched
        with self._guard:
            now = self._clock()
            if failed or now < self._blocked_until:
                self._next_attempt = max(now + FAILURE_RETRY_SECONDS, self._blocked_until)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        """Refresh at start and then whenever the cache expires; started only after the setup gate opened."""
        logger.debug("update check loop start")
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.refresh)
            except Exception:
                logger.exception("the update check failed unexpectedly")
            with self._guard:
                wait = max(1.0, self._next_attempt - self._clock())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=wait)
        logger.debug("update check loop stop")

    def _evaluate(self, subject: Subject, cached: UpdateResult, current: str | None) -> UpdateResult:
        base = UpdateResult(
            subject,
            cached.state,
            current,
            cached.latest,
            cached.release_url,
            cached.published_at,
            cached.reason,
            cached.checked_at,
        )
        if cached.latest is None:
            return base
        if current is None or parse_version(current) is None:
            return UpdateResult(subject, UpdateState.UNKNOWN, current, cached.latest, reason=REASON_NO_CURRENT)
        state = UpdateState.UPDATE_AVAILABLE if is_newer(current, cached.latest) else UpdateState.UP_TO_DATE
        return UpdateResult(
            subject, state, current, cached.latest, cached.release_url, cached.published_at, "", cached.checked_at
        )

    def _fetch(self, subject: Subject) -> UpdateResult:
        key = f"update-check:{subject.value}"
        current = self._current[subject]()
        agent = f"dms-manager/{self._current[Subject.MANAGER]() or 'unknown'}"
        try:
            release = fetch_latest_release(REPOSITORIES[subject], user_agent=agent, transport=self._transport)
        except ReleaseNotFoundError:
            flaky_log.success(key, "update check %s", subject.value)
            reason = REASON_NO_MANAGER_RELEASE if subject is Subject.MANAGER else REASON_NO_DMS_RELEASE
            return self._unknown(subject, current, reason)
        except ReleaseHttpStatusError as error:
            if error.status in RATE_LIMIT_STATUSES:
                wait = FAILURE_RETRY_SECONDS if error.retry_after is None else error.retry_after
                with self._guard:
                    self._blocked_until = self._clock() + wait
            flaky_log.failure(key, "update check %s: GitHub answered HTTP %d", subject.value, error.status)
            return self._unknown(subject, current, f"GitHub answered HTTP {error.status}.")
        except ReleaseCheckError as error:
            flaky_log.failure(key, "update check %s failed: %s", subject.value, type(error).__name__)
            return self._unknown(subject, current, "GitHub could not be reached or answered unreadably.")
        flaky_log.success(key, "update check %s", subject.value)
        return UpdateResult(
            subject,
            UpdateState.UP_TO_DATE,
            current,
            release.version,
            release.html_url,
            _release_date(release.published_at),
            checked_at=self._wall(),
        )

    def _unknown(self, subject: Subject, current: str | None, reason: str) -> UpdateResult:
        return UpdateResult(subject, UpdateState.UNKNOWN, current, reason=reason, checked_at=self._wall())
