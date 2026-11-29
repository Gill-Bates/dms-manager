#!/usr/bin/env python3
#
# tests/layout/test_templates.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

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
_TEXT_CONTRAST = 4.5
_NON_TEXT_CONTRAST = 3.0
_SURFACE_LUMINANCE_DELTA = 0.02
_SRGB_LINEAR_THRESHOLD = 0.04045
TEMPLATES = ROOT / "app" / "templates"
CSS = ROOT / "app" / "static" / "css"


def test_templates_escape_dynamic_values_in_html_environment() -> None:
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    rendered = environment.get_template("layout/page.html").render(
        page_title='<svg onload="alert(1)">',
        theme='dark" onload="alert(1)',
        navigation_items=[{"href": "//example.test", "label": '<img src=x onerror="alert(1)">'}],
        notifications=[{"title": "Notice", "message": "<script>alert(1)</script>"}],
        pending_changes="<b>untrusted</b>",
        page_content="<iframe srcdoc=attack></iframe>",
        topbar_content="<svg onload=attack>",
    )

    assert "&lt;svg" in rendered
    assert "&lt;script&gt;" in rendered
    assert "&lt;iframe" in rendered
    assert 'data-theme="dark&#34; onload=&#34;alert(1)"' in rendered
    assert 'href="#"' in rendered
    assert "<script>alert(1)</script>" not in rendered
    assert "<iframe" not in rendered


def test_common_status_badges_and_tables_escape_values() -> None:
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    template = environment.from_string(
        '{% import "components/ui.html" as ui %}'
        '{{ ui.status_badge("unsupported") }}'
        '{{ ui.status_badge("unknown") }}'
        '{{ ui.status_badge("not_observable") }}'
        '{{ ui.status_badge("concept-preview") }}'
        '{{ ui.table(["Name"], [["<script>"]], "Records") }}'
    )
    rendered = template.render()

    for state in ("Not supported", "Unknown", "Not observable", "Preview"):
        assert state in rendered
    assert "&lt;script&gt;" in rendered
    assert "<script>" not in rendered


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
    assert (ROOT / "app/static/vendor/inter/LICENSE").is_file()
    assert (ROOT / "app/static/vendor/plus-jakarta-sans/LICENSE").is_file()
    assert (ROOT / "app/static/vendor/jetbrains-mono/LICENSE").is_file()


def test_css_preserves_hidden_state_and_visible_focus() -> None:
    source = (CSS / "components.css").read_text(encoding="utf-8")
    assert re.search(r"\[hidden\]\s*\{[^}]*display:\s*none;[^}]*\}\s*$", source)
    assert re.search(r"\.app-sidebar :where\([^}]*focus-visible[^}]*--color-focus-sidebar", source)
    disabled = re.search(r"\.ui-button:disabled\s*\{([^}]*)\}", source)
    assert disabled is not None
    assert "var(--color-disabled-bg)" in disabled.group(1)
    assert "var(--color-disabled-fg)" in disabled.group(1)
    assert "opacity" not in disabled.group(1)


def test_theme_tokens_keep_text_pairs_at_wcag_aa_contrast() -> None:
    source = (CSS / "tokens.css").read_text(encoding="utf-8")
    light = _variables(_block(source, r":root\s*"))
    dark = _variables(_block(source, r':root\[data-theme="dark"\]'))
    dark_media = _variables(_block(source, r':root:not\(\[data-theme="light"\]\)'))
    assert dark == dark_media

    pairs = (
        ("--color-text", "--color-surface"),
        ("--color-text-muted", "--color-surface"),
        ("--color-sidebar-text", "--color-sidebar"),
        ("--color-sidebar-muted", "--color-sidebar"),
        ("--color-action-primary-fg", "--color-action-primary-bg"),
        ("--color-action-primary-fg", "--color-action-primary-hover-bg"),
        ("--color-success-fg", "--color-success-bg"),
        ("--color-warning-fg", "--color-warning-bg"),
        ("--color-danger-fg", "--color-danger-bg"),
        ("--color-info-fg", "--color-info-bg"),
        ("--color-neutral-fg", "--color-neutral-bg"),
        ("--color-pending-fg", "--color-pending-bg"),
        ("--color-disabled-fg", "--color-disabled-bg"),
    )
    for theme in (light, dark):
        assert _contrast(theme["--color-focus"], theme["--color-surface"]) >= _NON_TEXT_CONTRAST
        assert _contrast(theme["--color-focus-sidebar"], theme["--color-sidebar"]) >= _NON_TEXT_CONTRAST
        assert _contrast(theme["--color-disabled-fg"], theme["--color-disabled-bg"]) >= _TEXT_CONTRAST
        assert _contrast(theme["--color-border"], theme["--color-surface"]) >= _NON_TEXT_CONTRAST
        assert _contrast(theme["--color-border-strong"], theme["--color-surface"]) >= _NON_TEXT_CONTRAST
        assert _contrast(theme["--color-border-strong"], theme["--color-disabled-bg"]) >= _NON_TEXT_CONTRAST
        assert _contrast(theme["--color-action-primary-bg"], theme["--color-surface"]) >= _TEXT_CONTRAST
        assert (
            abs(_luminance(theme["--color-surface"]) - _luminance(theme["--color-surface-raised"]))
            >= _SURFACE_LUMINANCE_DELTA
        )
        for foreground, background in pairs:
            assert _contrast(theme[foreground], theme[background]) >= _TEXT_CONTRAST, (foreground, background)


def _block(source: str, pattern: str) -> str:
    match = re.search(pattern + r"\s*\{([^{}]*)\}", source)
    assert match is not None
    return match.group(1)


_LONG_HEX = 6


def _variables(block: str) -> dict[str, str]:
    found = re.findall(r"(--[\w-]+):\s*#([\da-fA-F]{6}|[\da-fA-F]{3})\s*;", block)
    return {
        name: "#" + (value if len(value) == _LONG_HEX else "".join(char * 2 for char in value)) for name, value in found
    }


def _contrast(foreground: str, background: str) -> float:
    luminance = sorted((_luminance(foreground), _luminance(background)))
    return (luminance[1] + 0.05) / (luminance[0] + 0.05)


def _luminance(color: str) -> float:
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        channel / 12.92 if channel <= _SRGB_LINEAR_THRESHOLD else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))


def test_form_field_modal_chart_and_diff_macros_render_escaped_content() -> None:
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    template = environment.from_string(
        '{% import "components/ui.html" as ui %}'
        '{{ ui.form("/save", "<csrf>", ui.field("Label", "field", value="<script>")) }}'
        '{{ ui.modal("confirm", "<Title>", "<img src=x>") }}'
        '{{ ui.chart("<Chart>", "<Description>", plot="<svg>", accessible_data="<Values>") }}'
        '{{ ui.diff([{"kind": "added", "text": "<addition>"}]) }}'
    )
    rendered = template.render()

    assert 'name="csrf_token" value="&lt;csrf&gt;"' in rendered
    assert 'value="&lt;script&gt;"' in rendered
    assert "&lt;Title&gt;" in rendered and "&lt;img src=x&gt;" in rendered
    assert "&lt;Chart&gt;" in rendered and "&lt;Description&gt;" in rendered
    assert "&lt;Values&gt;" in rendered and "&lt;addition&gt;" in rendered
    assert "&lt;svg&gt;" in rendered
    assert "<script>" not in rendered and "<img" not in rendered
