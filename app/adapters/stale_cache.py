#!/usr/bin/env python3
#
# app/adapters/stale_cache.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Stale-while-revalidate cache for reads that leave the process (network probes, Rspamd, IMAP).
A request never waits for the source: ``get`` answers from the last result and starts at most one
background refresh when that result is older than the TTL. Whoever needs a fresh value (the capability
detection, an Apply) calls ``refresh``, which reads the source now.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from app.adapters.base import TechnicalError
from app.adapters.contract import SpamStatistics

DEFAULT_TTL_SECONDS = 10.0


class StaleCache[T]:
    """The latest result of ``load`` (a value or the exception it raised), refreshed off the caller's thread."""

    def __init__(
        self,
        load: Callable[[], T],
        *,
        ttl: float = DEFAULT_TTL_SECONDS,
        pending: Callable[[], T],
        monotonic: Callable[[], float] = time.monotonic,
        errors: tuple[type[Exception], ...] = (TechnicalError,),
    ) -> None:
        self._load = load
        self._ttl = ttl
        self._pending = pending
        self._monotonic = monotonic
        self._errors = errors
        self._guard = threading.Lock()
        self._load_guard = threading.Lock()
        self._running = False
        self._stored_at: float | None = None
        self._value: T | None = None
        self._error: Exception | None = None

    @property
    def loaded_at(self) -> float | None:
        """Monotonic time of the last finished read; None before the first one."""
        return self._stored_at

    def get(self) -> T:
        """The last result without waiting; before the first read ``pending`` is answered."""
        with self._guard:
            stored_at = self._stored_at
            stale = stored_at is None or self._monotonic() - stored_at >= self._ttl
            start = stale and not self._running
            if start:
                self._running = True
            value, error = self._value, self._error
        if start:
            threading.Thread(target=self._background, name="stale-cache-refresh", daemon=True).start()
        if stored_at is None:
            return self._pending()
        if error is not None:
            raise error
        assert value is not None  # noqa: S101 - a stored result holds a value or an error
        return value

    def refresh(self) -> T:
        """Read the source now (blocking) and store the result."""
        self._read()
        if self._error is not None:
            raise self._error
        assert self._value is not None  # noqa: S101 - a stored result holds a value or an error
        return self._value

    def _background(self) -> None:
        self._read(background=True)

    def _read(self, *, background: bool = False) -> None:
        # Loads run one at a time and publish in the order they finish, so the stored result is the last read.
        with self._load_guard:
            value: T | None = None
            error: Exception | None = None
            try:
                value = self._load()
            except self._errors as caught:
                error = caught
            except BaseException:
                if background:
                    with self._guard:
                        self._running = False
                raise
            with self._guard:
                self._value, self._error = value, error
                self._stored_at = self._monotonic()
                if background:
                    self._running = False


class CachedServiceProbe:
    """A service probe answered from the cache; an unread probe reports nothing, which stays unknown."""

    def __init__(self, probe: Callable[[], Mapping[str, Any]], *, ttl: float = DEFAULT_TTL_SECONDS) -> None:
        self._cache: StaleCache[Mapping[str, Any]] = StaleCache(probe, ttl=ttl, pending=dict, errors=(Exception,))

    def __call__(self) -> Mapping[str, Any]:
        return self._cache.get()

    def refresh(self) -> Mapping[str, Any]:
        return self._cache.refresh()


class CachedRspamd:
    """The Rspamd controller statistics from the cache; before the first read the controller counts as unreachable."""

    def __init__(self, controller: Any, *, ttl: float = DEFAULT_TTL_SECONDS) -> None:
        def pending() -> SpamStatistics:
            message = "controller statistics are not read yet"
            raise TechnicalError("interface_unreachable", message)

        self._cache: StaleCache[SpamStatistics] = StaleCache(controller.statistics, ttl=ttl, pending=pending)

    def statistics(self) -> SpamStatistics:
        return self._cache.get()

    def refresh(self) -> SpamStatistics:
        return self._cache.refresh()
