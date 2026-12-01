#!/usr/bin/env python3
#
# tests/layout/test_template_safety.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Escaping of dynamic values in the layout templates and the shared macros (DMS-SAFE-001)."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates"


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
