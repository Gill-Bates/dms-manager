#!/usr/bin/env python3
#
# tests/layout/test_macros.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared Jinja2 components for tables, forms, dialogs and notices: escaping, names, states (Requirement 31.5)."""

from __future__ import annotations

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

COLUMNS = 2
TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates"


def render(source: str, **context: object) -> str:
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(("html", "xml")))
    return environment.from_string('{% import "components/ui.html" as ui %}' + source).render(**context)


def test_attribute_values_of_buttons_and_fields_are_escaped() -> None:
    rendered = render(
        '{{ ui.button("Los", hx_post=url) }}{{ ui.field("Name", "name", autocomplete=value, required=True) }}',
        url='/x" onclick="alert(1)',
        value='"><script>',
    )
    assert 'onclick="alert(1)"' not in rendered
    assert "<script>" not in rendered
    assert "&#34;" in rendered
    assert re.search(r"<input[^>]* required[ >]", rendered)


def test_every_button_has_an_explicit_type() -> None:
    rendered = render('{{ ui.button("A") }}{{ ui.button("B", type="submit") }}{{ ui.dialog_open("d", "C") }}')
    assert len(re.findall(r"<button\b", rendered)) == len(
        re.findall(r'<button[^>]* type="(?:button|submit)"', rendered)
    )


def test_grid_has_caption_column_headers_and_its_own_empty_state() -> None:
    rendered = render('{% call ui.grid(["A", "B"], "Titel", empty=True, empty_message="Nichts da.") %}{% endcall %}')
    assert "<caption>Titel</caption>" in rendered
    assert rendered.count('scope="col"') == COLUMNS
    assert "Nichts da." in rendered
    assert "<tbody>" in rendered


def test_dialog_is_a_native_modal_with_an_accessible_name() -> None:
    rendered = render('{% call ui.dialog("confirm", "Entfernen") %}<p>x</p>{% endcall %}')
    assert '<dialog class="ui-modal" id="confirm" aria-labelledby="confirm-title">' in rendered
    assert 'id="confirm-title"' in rendered


def test_htmx_form_has_a_named_notice_region_and_blocks_a_double_submit() -> None:
    rendered = render('{% call ui.hx_form("/ui/x", "Action", "my-form") %}<p>x</p>{% endcall %}')
    assert 'id="my-form"' in rendered
    assert 'id="my-form-notice"' in rendered
    assert "hx-disabled-elt" in rendered
    assert 'aria-label="Action"' in rendered


def test_notice_uses_alert_for_errors_and_status_otherwise() -> None:
    error = render('{{ ui.notice({"kind": "error", "title": "T", "text": "<b>x</b>"}) }}')
    ok = render('{{ ui.notice({"kind": "success", "title": "T", "text": "x"}) }}')
    assert 'role="alert"' in error
    assert "&lt;b&gt;" in error
    assert 'role="status"' in ok
    assert render("{{ ui.notice(none) }}").strip() == ""


def test_checkbox_label_is_bound_to_its_input_and_ids_stay_unique() -> None:
    rendered = render('{{ ui.checkbox("Ja", "flag", id_prefix="a") }}{{ ui.checkbox("Ja", "flag", id_prefix="b") }}')
    assert 'for="a-flag"' in rendered
    assert 'id="b-flag"' in rendered
    assert rendered.count('id="a-flag"') == 1


def test_unsupported_panel_names_the_reason_with_a_badge() -> None:
    rendered = render('{{ ui.unsupported("Queue", "kein Weg nachgewiesen") }}')
    assert "Not supported" in rendered
    assert "kein Weg nachgewiesen" in rendered
