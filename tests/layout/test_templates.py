#!/usr/bin/env python3
#
# tests/layout/test_templates.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Markup contracts of the shared templates and the layout shell; escaping, CSS and contrast live in sibling modules."""

from __future__ import annotations

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.staging import (
    CHANGE_CHANGED,
    CHANGE_CREATED,
    CHANGE_REMOVED,
    STATUS_APPLYING,
    STATUS_AWAITING_EXTERNAL,
    STATUS_CONFLICTED,
    STATUS_DISCARDED,
    STATUS_FAILED,
    STATUS_IN_REVIEW,
    STATUS_LABELS,
    STATUS_PARTIAL,
    STATUS_STAGED,
    STATUS_SUCCEEDED,
    DiffEntry,
)
from app.settings.registry import KEY_MAILBOX_CREDENTIAL

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "app" / "templates"


def test_status_badges_cover_staging_contract_states() -> None:
    expected_variants = {
        STATUS_STAGED: "warning",
        STATUS_IN_REVIEW: "info",
        STATUS_APPLYING: "info",
        STATUS_AWAITING_EXTERNAL: "warning",
        STATUS_SUCCEEDED: "success",
        STATUS_PARTIAL: "warning",
        STATUS_FAILED: "danger",
        STATUS_CONFLICTED: "danger",
        STATUS_DISCARDED: "neutral",
    }
    assert set(expected_variants) == set(STATUS_LABELS)
    expected_labels = {
        STATUS_STAGED: "Staged",
        STATUS_IN_REVIEW: "In review",
        STATUS_APPLYING: "Applying",
        STATUS_AWAITING_EXTERNAL: "Awaiting external apply",
        STATUS_SUCCEEDED: "Applied",
        STATUS_PARTIAL: "Partially applied",
        STATUS_FAILED: "Failed",
        STATUS_CONFLICTED: "Conflicted",
        STATUS_DISCARDED: "Discarded",
    }

    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    template = environment.from_string('{% import "components/ui.html" as ui %}{{ ui.status_badge(status, label) }}')
    for status, label in STATUS_LABELS.items():
        rendered = template.render(status=status, label=label)
        assert f"ui-status-{expected_variants[status]}" in rendered
        assert expected_labels[status] in rendered


def test_diff_macro_uses_staging_diff_entry_contract() -> None:
    entries = [
        DiffEntry(logical_key="mailbox.a.exists", change=CHANGE_CREATED, text="<new mailbox>"),
        DiffEntry(logical_key="mailbox.a.name", change=CHANGE_CHANGED, text="changed mailbox"),
        DiffEntry(logical_key="mailbox.b.exists", change=CHANGE_REMOVED, text="removed mailbox"),
        DiffEntry(
            logical_key=KEY_MAILBOX_CREDENTIAL.replace("<address>", "anna@example.org"),
            change=CHANGE_CHANGED,
            text="sensitive-credential-marker",
        ),
    ]
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    template = environment.from_string('{% import "components/ui.html" as ui %}{{ ui.diff(entries) }}')
    rendered = template.render(entries=entries)

    assert "<ins>&lt;new mailbox&gt;</ins>" in rendered
    assert "<span>changed mailbox</span>" in rendered
    assert "<del>removed mailbox</del>" in rendered
    assert "Password change staged." in rendered
    assert "sensitive-credential-marker" not in rendered


def test_field_macro_allows_unique_ids_for_repeated_names() -> None:
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    template = environment.from_string(
        '{% import "components/ui.html" as ui %}'
        '{{ ui.field("Email", "email", hint="First help", error="First error", id_prefix="account") }}'
        '{{ ui.field("Email", "email", hint="Second help", error="Second error", id_prefix="forwarding") }}'
    )
    rendered = template.render()

    assert rendered.count('id="account-email"') == 1
    assert rendered.count('id="forwarding-email"') == 1
    assert 'for="account-email"' in rendered
    assert 'aria-describedby="account-email-error account-email-hint"' in rendered
    assert 'id="account-email-error"' in rendered
    assert 'id="account-email-hint"' in rendered
    assert 'for="forwarding-email"' in rendered
    assert 'aria-describedby="forwarding-email-error forwarding-email-hint"' in rendered


def test_layout_templates_have_no_inline_script_or_style_and_load_local_tokens() -> None:
    templates = [
        TEMPLATES / "base.html",
        *list((TEMPLATES / "layout").glob("*.html")),
        *list((TEMPLATES / "components").glob("*.html")),
    ]
    assert templates
    inline_script = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>", re.IGNORECASE)
    style_attribute = re.compile(r"\sstyle\s*=", re.IGNORECASE)
    style_block = re.compile(r"<style\b", re.IGNORECASE)

    assert all(
        not pattern.search(path.read_text(encoding="utf-8"))
        for path in templates
        for pattern in (
            inline_script,
            style_attribute,
            style_block,
        )
    )
    shell = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert "/static/css/tokens.css" in shell
    assert "/static/css/components.css" in shell
