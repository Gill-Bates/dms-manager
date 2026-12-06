#!/usr/bin/env python3
#
# app/services/ip_enrichment.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Local GeoIP lookup lifecycle for IP addresses displayed in the web interface."""

from __future__ import annotations

import ipaddress
import logging
import threading
from collections.abc import Iterable

from gillbates_geoip import GeoIPConfig, GeoIPDatabases, LogSink

MAX_LOOKUP_IPS = 100
# The file names the library keeps below its directory; the default configuration pins no path.
DATABASE_FILES = ("GeoLite2-City.mmdb", "GeoLite2-ASN.mmdb")
MAX_IP_LITERAL_LENGTH = 64
_LOGGER = logging.getLogger(__name__)
_CACHE_MISS_PREFIXES = ("City DB not found at ", "ASN DB not found at ")


def _log_info(message: str) -> None:
    if message.startswith(_CACHE_MISS_PREFIXES):
        _LOGGER.debug("%s", message)
    else:
        _LOGGER.info("%s", message)


class IpEnrichment:
    """Look up public addresses locally and refresh the databases in a background thread."""

    def __init__(self) -> None:
        self._databases = GeoIPDatabases(
            GeoIPConfig(user_agent="dms-manager"),
            log=LogSink(
                debug=_LOGGER.debug,
                info=_log_info,
                warning=_LOGGER.warning,
                error=_LOGGER.error,
            ),
        )
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._in_flight = 0
        self._updater = None
        self._closed = False
        self._resetting = False

    def lookup_many(self, candidates: Iterable[str]) -> dict[str, dict[str, str | int | bool | None]]:
        """Return country and ASN fields for at most 100 valid address literals.

        A public address answered while a database file is still missing carries `pending: True`.
        """
        addresses: dict[str, tuple[str, bool]] = {}
        for candidate in candidates:
            if (
                not isinstance(candidate, str)
                or not candidate
                or len(candidate) > MAX_IP_LITERAL_LENGTH
                or "%" in candidate
            ):
                continue
            try:
                parsed = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            address = str(parsed)
            addresses.setdefault(candidate, (address, parsed.is_global))
            if len(addresses) == MAX_LOOKUP_IPS:
                break

        if not addresses:
            return {}
        with self._lock:
            open_ = not self._closed and not self._resetting
            if open_:
                self._in_flight += 1
        try:
            if open_ and any(is_global for _, is_global in addresses.values()):
                self.start()
            return {
                literal: {**self._databases.lookup(address), "global": True, "pending": not self._ready()}
                if is_global and open_
                else {"city": None, "country": None, "asn": None, "provider": None, "global": is_global}
                for literal, (address, is_global) in addresses.items()
            }
        finally:
            if open_:
                with self._lock:
                    self._in_flight -= 1
                    self._idle.notify_all()

    def start(self) -> None:
        """Begin the database download in the background; repeated calls do nothing."""
        with self._lock:
            # reset() starts the replacement updater itself once the files are gone.
            if self._updater is None and not self._closed and not self._resetting:
                self._updater = self._databases.start_auto_update(initial_delay=0)

    def status(self) -> dict[str, dict[str, int] | None]:
        """Size in bytes and modification time (epoch seconds) of the City and ASN files; None while one is absent."""
        found: dict[str, dict[str, int] | None] = {}
        for kind in ("city", "asn"):
            stamp = self._databases.signature(kind)
            found[kind] = None if stamp is None else {"modified": stamp[0] // 1_000_000_000, "bytes": stamp[2]}
        return found

    def reset(self) -> int:
        """Delete both database files and download them again in the background; returns how many files went."""
        with self._lock:
            if self._closed or self._resetting:
                return 0
            # New lookups answer "no data" until the files are gone; running ones finish first.
            self._resetting = True
            self._idle.wait_for(lambda: self._in_flight == 0)
            updater, self._updater = self._updater, None
        try:
            if updater is not None:
                updater.stop()
            removed = 0
            directory = self._databases.config.resolved_directory()
            for name in DATABASE_FILES:
                try:
                    (directory / name).unlink()
                except FileNotFoundError:
                    continue
                removed += 1
            self._databases.close()
            self._databases.clear_caches()
        finally:
            with self._lock:
                self._resetting = False
                self._idle.notify_all()
        self.start()
        return removed

    def _ready(self) -> bool:
        return self._databases.signature("city") is not None and self._databases.signature("asn") is not None

    def close(self) -> None:
        """Refuse new lookups, wait for running lookups and a running reset, then stop the updater and close."""
        with self._lock:
            self._closed = True
            self._idle.wait_for(lambda: self._in_flight == 0 and not self._resetting)
            updater, self._updater = self._updater, None
        if updater is not None:
            updater.stop()
        self._databases.close()
