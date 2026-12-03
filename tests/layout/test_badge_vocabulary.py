#!/usr/bin/env python3
#
# tests/layout/test_badge_vocabulary.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The status vocabulary (DMS-STATUS-002): one word per meaning, callers pass keys only."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from html_structure import template_environment

TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates"
CALL = re.compile(r"status_badge\(")

CANONICAL = {
    "ready": "Ready",
    "active": "Active",
    "enabled": "Enabled",
    "available": "Available",
    "valid": "Valid",
    "verified": "Verified",
    "ok": "Correct",
    "correct": "Correct",
    "success": "Successful",
    "succeeded": "Applied",
    "applied": "Applied",
    "pending": "Pending",
    "staged": "Staged",
    "started": "Started",
    "offline": "Offline",
    "partial": "Partially applied",
    "awaiting_external_apply": "Awaiting external apply",
    "concept-preview": "Preview",
    "warning": "Warning",
    "deviating": "Mismatch",
    "mismatch": "Mismatch",
    "applied_unknown": "Applied, result unknown",
    "info": "Information",
    "in_review": "In review",
    "applying": "Applying",
    "checking": "Checking",
    "unknown": "Unknown",
    "not_observable": "Unknown",
    "timeout": "Unknown",
    "open": "Unknown",
    "stale": "Unknown",
    "unsupported": "Not supported",
    "unavailable": "Unavailable",
    "disabled": "Disabled",
    "inactive": "Inactive",
    "not_run": "Not run",
    "discarded": "Discarded",
    "missing": "Missing",
    "failed": "Failed",
    "error": "Error",
    "conflicted": "Conflicted",
    "faulty": "Faulty",
    "invalid": "Invalid",
    "rejected": "Rejected",
    "denied": "Denied",
    "locked": "Locked",
    "action_required": "Action required",
}


def _render(source: str, **context: object) -> str:
    env = template_environment()
    return env.from_string('{% import "components/ui.html" as ui %}' + source).render(**context)


@pytest.mark.parametrize(("key", "word"), sorted(CANONICAL.items()))
def test_every_key_renders_exactly_its_word(key: str, word: str) -> None:
    html = _render("{{ ui.status_badge(key) }}", key=key)
    assert re.sub(r"<[^>]+>", "", html).strip() == word


def test_unknown_key_renders_unknown_and_never_the_raw_key() -> None:
    html = _render("{{ ui.status_badge(key) }}", key="some_new_state")
    assert re.sub(r"<[^>]+>", "", html).strip() == "Unknown"


def test_vocabulary_has_no_second_spelling_of_one_word() -> None:
    words = {word.lower() for word in CANONICAL.values()}
    for word in ("not observable", "timed out", "not checked", "not verified", "not queried", "unreadable"):
        assert word not in words


def _arguments(text: str, start: int) -> list[str]:
    """Top-level arguments of the call whose opening parenthesis ends at `start`."""
    depth, quote, current, args = 1, "", "", []
    for char in text[start:]:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                break
        elif char == "," and depth == 1:
            args.append(current)
            current = ""
            continue
        current += char
    return [*args, current]


def test_no_template_call_site_passes_a_label_to_status_badge() -> None:
    offenders = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        for match in CALL.finditer(text):
            if text[: match.start()].rstrip().endswith("macro"):
                continue
            args = _arguments(text, match.end())
            if len(args) != 1 or "label" in args[0].split("=")[0]:
                offenders.append(f"{path.relative_to(TEMPLATES)}: status_badge({','.join(args)[:80]})")
    assert not offenders, "status_badge takes a status key only:\n" + "\n".join(offenders)
