#!/usr/bin/env python3
#
# app/services/dns_record_state.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The judgement vocabulary shared by the DKIM, SPF and DMARC overviews of one domain.

Both overviews are built from a cached lookup only; DNS-derived text is bounded before it is shown.
"""

from __future__ import annotations

from enum import StrEnum

from app.services.diagnostics import CheckStatus
from app.services.read_state import ReadState

MAX_SHOWN_LENGTH = 2000


class RecordState(StrEnum):
    """The values are keys of the shared status vocabulary."""

    CORRECT = "correct"
    MISMATCH = "mismatch"
    MISSING = "missing"
    UNKNOWN = "unknown"
    # A lookup that was requested and has not answered yet: the pending state of the shared read contract.
    CHECKING = ReadState.PENDING.badge_key


def bounded(text: str | None) -> str | None:
    """DNS-derived text capped to a displayable length."""
    if text is None or len(text) <= MAX_SHOWN_LENGTH:
        return text
    return f"{text[:MAX_SHOWN_LENGTH]}…"


def pending(noun: str, *, waiting: bool) -> tuple[RecordState, str]:
    """State and reason while no usable cached lookup exists; ``waiting`` says one is still expected to arrive."""
    if waiting:
        return RecordState.CHECKING, f"Looking up the published {noun}."
    return RecordState.UNKNOWN, f"DNS has not been checked for this {noun} yet. Use Check again."


def lookup_failure(status: CheckStatus, label: str, name: str) -> tuple[RecordState, str]:
    """State and reason of a lookup that found no record; a timeout or failure is unknown, never missing."""
    if status is CheckStatus.MISSING:
        return RecordState.MISSING, f"No {label} is published at {name}."
    if status is CheckStatus.TIMEOUT:
        return RecordState.UNKNOWN, f"The resolver gave no answer for {name}, so the state is unknown."
    return RecordState.UNKNOWN, f"The lookup of {name} failed, so the state is unknown."
