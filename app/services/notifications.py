#!/usr/bin/env python3
#
# app/services/notifications.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Best-effort invalidation hints, independent of the HTTP or streaming transport."""

from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)


class ChangeNotifications:
    def __init__(self) -> None:
        self._publisher: Callable[[str], None] | None = None

    def bind(self, publisher: Callable[[str], None]) -> None:
        self._publisher = publisher

    def emit(self, *names: str) -> None:
        publisher = self._publisher
        if publisher is None:
            return
        for name in names:
            try:
                publisher(name)
            except Exception:
                # Hints are best effort: a failing publisher must not fail the change it announces.
                logger.exception("Live event delivery failed")
