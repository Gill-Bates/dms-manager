#!/usr/bin/env python3
#
# app/services/read_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The typed state of a value that is read in the background, shared by every field that can arrive late.

PENDING is produced only while a read for that field is in flight or has not started its first
attempt. A read that finishes is KNOWN, UNKNOWN or UNAVAILABLE with a reason, never PENDING; a
permanent gap (not configured, not supported) is UNAVAILABLE and never PENDING. The web layer renders
PENDING as the badge key ``analyzing``; it never guesses it from missing data.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

# A bounded refresh asks again after this many seconds, at most REFRESH_LIMIT times (about two minutes).
REFRESH_INTERVAL_SECONDS = 5
REFRESH_LIMIT = 24
REASON_REFRESH_EXHAUSTED = "No result arrived in time; reload the page to check again"
BADGE_KEY_PENDING = "analyzing"


class ReadState(StrEnum):
    KNOWN = "known"
    PENDING = "pending"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"

    @property
    def badge_key(self) -> str:
        """The key in the one status vocabulary; a known value needs no badge and maps to ``ok``."""
        return {
            ReadState.KNOWN: "ok",
            ReadState.PENDING: BADGE_KEY_PENDING,
            ReadState.UNKNOWN: "unknown",
            ReadState.UNAVAILABLE: "unavailable",
        }[self]


@dataclass(frozen=True, slots=True)
class FieldRead:
    """The state of one field of a collection (for example a quota row) and why it is not known."""

    key: str
    state: ReadState
    reason: str = ""


def exhausted(attempt: int) -> bool:
    """True once a bounded refresh has used its attempts; a still pending field then settles as unknown."""
    return attempt >= REFRESH_LIMIT


def settle(read: FieldRead, attempt: int) -> FieldRead:
    """A pending field after the last refresh attempt is unknown with the reason; every other state is final."""
    if read.state is ReadState.PENDING and exhausted(attempt):
        return FieldRead(read.key, ReadState.UNKNOWN, REASON_REFRESH_EXHAUSTED)
    return read
