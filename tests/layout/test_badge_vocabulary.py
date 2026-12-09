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
    "no_starting_point": "No starting point",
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


ICON = re.compile(r'<span class="material-icons[^"]*" aria-hidden="true">([a-z_]+)</span>')
PENDING_ICON = "hourglass_empty"


def _visible_text(html: str) -> str:
    """The text a reader sees: decorative icon ligatures (aria-hidden) are not text."""
    return re.sub(r"<[^>]+>", "", ICON.sub("", html)).strip()


def test_analyzing_is_an_info_badge_with_its_word_and_the_pending_icon() -> None:
    html = _render("{{ ui.status_badge('analyzing') }}")
    assert _visible_text(html) == "Analyzing"
    assert "ui-status-info" in html
    assert ICON.findall(html) == [PENDING_ICON]
    assert 'role="status"' not in html
    assert "aria-live" not in html


@pytest.mark.parametrize("key", sorted(set(CANONICAL) | {"some_new_state"}))
def test_the_pending_icon_belongs_to_analyzing_only(key: str) -> None:
    html = _render("{{ ui.status_badge(key) }}", key=key)
    assert "material-icons" not in html
    assert _visible_text(html) == CANONICAL.get(key, "Unknown")


def test_icon_only_analyzing_carries_its_name_and_tooltip() -> None:
    html = _render("{{ ui.analyzing_icon() }}")
    assert ICON.findall(html) == [PENDING_ICON]
    assert _visible_text(html) == ""
    assert 'role="img"' in html
    assert 'aria-label="Analyzing"' in html
    assert 'title="Analyzing"' in html
