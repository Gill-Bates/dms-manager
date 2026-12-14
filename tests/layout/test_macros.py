#!/usr/bin/env python3
#
# tests/layout/test_macros.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared Jinja2 components for tables, forms, dialogs and notices: escaping, names, states (Requirement 31.5).

The markup is read through an HTML parser, so a test depends on the semantic structure and never on attribute order.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from html_structure import Document, accessible_text, template_environment
from jinja2.exceptions import UndefinedError

from app.adapters.version_declaration import LockState
from app.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from app.services.readiness import ConnectionState, ReadinessFacts, connection
from app.web.support import first

COLUMNS = 2
BUTTONS = 3


def render(source: str, **context: object) -> str:
    environment = template_environment()
    environment.globals.update(MIN_PASSWORD_LENGTH=MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH=MAX_PASSWORD_LENGTH)
    return environment.from_string('{% import "components/ui.html" as ui %}' + source).render(**context)


def parse(source: str, **context: object) -> Document:
    """Renders a template fragment and requires that every id is unique and every id reference resolves."""
    document = Document(render(source, **context))
    assert document.duplicate_ids() == []
    assert document.unresolved_references() == []
    return document


def test_attribute_values_of_buttons_and_fields_are_escaped() -> None:
    rendered = render(
        '{{ ui.button("Go", hx_post=url) }}{{ ui.field("Name", "name", autocomplete=value, required=True) }}',
        url='/x" onclick="alert(1)',
        value='"><script>',
    )
    assert 'onclick="alert(1)"' not in rendered
    assert "<script>" not in rendered
    assert "&#34;" in rendered
    document = Document(rendered)
    button = document.one("button")
    assert button.get("hx-post") == '/x" onclick="alert(1)'
    assert not button.has("onclick")
    field = document.one("input")
    assert field.get("autocomplete") == '"><script>'
    assert field.has("required")
    assert not document.find_all("script")


def test_every_button_has_an_explicit_type() -> None:
    document = Document(render('{{ ui.button("A") }}{{ ui.button("B", type="submit") }}{{ ui.dialog_open("d", "C") }}'))
    buttons = document.find_all("button")
    assert len(buttons) == BUTTONS
    assert {button.get("type") for button in buttons} == {"button", "submit"}


def test_grid_has_caption_column_headers_and_its_own_empty_state() -> None:
    document = parse('{% call ui.grid(["A", "B"], "Title", empty=True, empty_message="Nothing here.") %}{% endcall %}')
    table = document.one("table")
    assert [child.tag for child in table.children if child.tag == "caption"] == ["caption"]
    assert document.one("caption").text == "Title"
    headers = document.find_all("th")
    assert len(headers) == COLUMNS
    assert all(header.get("scope") == "col" for header in headers)
    assert document.one("div", **{"class": "empty-state"}).text == "Nothing here."
    assert document.find_all("tbody")
    assert document.one("td").get("colspan") == str(COLUMNS)
    region = document.one("div", role="region")
    assert accessible_text(document, region) == "Title"
    assert region.has("tabindex")


def test_compact_grid_adds_the_density_class_and_marks_the_fill_column() -> None:
    document = parse('{% call ui.grid(["A", "B"], "Title", compact=True, fill="B") %}{% endcall %}')
    assert "ui-table-compact" in document.one("table").classes
    headers = document.find_all("th")
    assert ["ui-cell-fill" in header.classes for header in headers] == [False, True]
    plain = parse('{% call ui.grid(["A"], "Title") %}{% endcall %}')
    assert "ui-table-compact" not in plain.one("table").classes


def test_dialog_is_a_native_modal_with_an_accessible_name() -> None:
    document = parse('{% call ui.dialog("confirm", "Remove") %}<p>x</p>{% endcall %}')
    dialog = document.one("dialog")
    assert dialog.get("id") == "confirm"
    assert "ui-modal" in dialog.classes
    assert dialog.get("aria-labelledby") == "confirm-title"
    title = document.by_id("confirm-title")
    assert title is not None
    assert title.tag == "h2"
    assert title in dialog.descendants()
    assert accessible_text(document, dialog) == "Remove"


def test_modal_macro_is_named_by_its_title_and_has_a_closing_control() -> None:
    document = parse('{{ ui.modal("info-dialog", "Notice", "<b>body</b>") }}')
    dialog = document.one("dialog")
    assert accessible_text(document, dialog) == "Notice"
    assert document.find_all("b") == []
    close = [button for button in document.find_all("button") if button in dialog.descendants()]
    assert [button.get("type") for button in close] == ["submit"]
    assert close[0].parent is not None
    assert close[0].parent.get("method") == "dialog"


def test_htmx_form_has_a_named_notice_region_and_blocks_a_double_submit() -> None:
    document = parse('{% call ui.hx_form("/ui/x", "Action", "my-form") %}<p>x</p>{% endcall %}')
    form = document.one("form")
    assert form.get("id") == "my-form"
    assert form.get("aria-label") == "Action"
    assert form.has("hx-disabled-elt")
    notice = document.by_id("my-form-notice")
    assert notice is not None
    assert notice.parent is form


def test_notice_uses_alert_for_errors_and_status_otherwise() -> None:
    error = render('{{ ui.notice({"kind": "error", "title": "T", "text": "<b>x</b>"}) }}')
    ok = render('{{ ui.notice({"kind": "success", "title": "T", "text": "x"}) }}')
    assert "&lt;b&gt;" in error
    error_document = Document(error)
    assert error_document.one("div", role="alert").text == "T <b>x</b>"
    assert not error_document.find_all("b")
    assert Document(ok).one("div", role="status").text == "T x"
    assert not Document(ok).find_all("div", role="alert")
    assert render("{{ ui.notice(none) }}").strip() == ""


def test_checkbox_label_is_bound_to_its_input_and_ids_stay_unique() -> None:
    document = parse('{{ ui.checkbox("Yes", "flag", id_prefix="a") }}{{ ui.checkbox("Yes", "flag", id_prefix="b") }}')
    inputs = document.find_all("input", type="checkbox")
    assert [item.get("id") for item in inputs] == ["a-flag", "b-flag"]
    for control, label in zip(inputs, document.find_all("label"), strict=True):
        assert label.get("for") == control.get("id")
        assert label.text == "Yes"


def test_binary_switch_submits_both_boolean_states_and_omits_disabled_values() -> None:
    def submitted_values(document: Document) -> dict[str, list[str]]:
        values: dict[str, list[str]] = {}
        for control in document.find_all("input"):
            if control.has("disabled") or not control.has("name"):
                continue
            if control.get("type") == "checkbox" and not control.has("checked"):
                continue
            values.setdefault(control.get("name") or "", []).append(control.get("value") or "")
        return values

    source = (
        '{{ ui.binary_switch("New value for Automatic learning", "value", checked=checked, '
        'id_prefix="learning", disabled=disabled) }}'
    )
    for checked, expected in ((False, "false"), (True, "true")):
        document = parse(source, checked=checked, disabled=False)
        switch = document.one("input", role="switch")
        assert switch.get("type") == "checkbox"
        assert switch.get("name") == "value"
        assert document.one("label", **{"for": "learning-value"}).text == "New value for Automatic learning"
        assert first(submitted_values(document), "value") == expected

    disabled = parse(source, checked=False, disabled=True)
    assert first(submitted_values(disabled), "value") == ""


def test_binary_switch_can_hide_its_label_text_and_keeps_the_accessible_name() -> None:
    document = parse('{{ ui.binary_switch("Enable Greylisting", "value", id_prefix="g", label_hidden=True) }}')
    label = document.one("label", **{"for": "g-value"})
    assert label.text == "Enable Greylisting"
    assert "u-visually-hidden" in (document.one("span").get("class") or "")
    shown = parse('{{ ui.binary_switch("Enable Greylisting", "value", id_prefix="g") }}')
    assert "u-visually-hidden" not in (shown.one("span").get("class") or "")


def test_field_label_hint_and_error_are_bound_to_the_input() -> None:
    document = parse(
        '{{ ui.field("Name", "name", hint="Help", error="Required", required=True, id_prefix="f") }}'
        '{{ ui.select_field("Kind", "kind", [("a", "A")], hint="Choice", id_prefix="f") }}'
        '{{ ui.textarea_field("Text", "body", hint="Note", id_prefix="f") }}'
    )
    name = document.one("input", name="name")
    assert document.one("label", **{"for": name.get("id")}).text.startswith("Name")
    assert name.get("aria-invalid") == "true"
    described = [document.by_id(target) for target in (name.get("aria-describedby") or "").split()]
    assert [item.text for item in described if item is not None] == ["Required", "Help"]
    assert name.has("required")
    for tag, hint in (("select", "Choice"), ("textarea", "Note")):
        control = document.one(tag)
        assert document.one("label", **{"for": control.get("id")})
        target = document.by_id(control.get("aria-describedby") or "")
        assert target is not None
        assert target.text == hint


def test_tabs_are_controlled_panels_named_by_their_tab() -> None:
    document = parse(
        '{{ ui.tabs("sections", "Sections", [("one", "One", "home"), ("two", "Two", "info")], active="two") }}'
        '{% call ui.tab_panel("one") %}a{% endcall %}{% call ui.tab_panel("two", active=True) %}b{% endcall %}'
    )
    tablist = document.one("ul", role="tablist")
    assert tablist.get("aria-label") == "Sections"
    tabs = document.find_all("button", role="tab")
    assert [tab.get("aria-selected") for tab in tabs] == ["false", "true"]
    assert [tab.get("tabindex") for tab in tabs] == ["-1", None]
    for tab, name in zip(tabs, ("One", "Two"), strict=True):
        panel = document.by_id(tab.get("aria-controls") or "")
        assert panel is not None
        assert panel.get("role") == "tabpanel"
        assert panel.get("aria-labelledby") == tab.get("id")
        assert tab.name_text == name


def test_url_tabs_are_links_to_one_route_with_only_the_active_tab_in_the_tab_order() -> None:
    document = parse(
        '{{ ui.url_tabs("sections", "Sections", "/ui/system", [("one", "One", "home"), ("two", "Two", "info")], '
        '"two") }}'
        '{% call ui.tab_panel("two", active=True) %}b{% endcall %}'
    )
    tablist = document.one("ul", role="tablist")
    assert tablist.has("data-ui-url-tabs") and not tablist.has("data-ui-tabs")
    tabs = document.find_all("a", role="tab")
    assert [tab.get("href") for tab in tabs] == ["/ui/system?tab=one", "/ui/system?tab=two"]
    assert [tab.get("aria-selected") for tab in tabs] == ["false", "true"]
    assert [tab.get("tabindex") for tab in tabs] == ["-1", None]
    assert not any(tab.has("data-bs-toggle") for tab in tabs)
    assert [tab.has("aria-controls") for tab in tabs] == [False, True]
    panel = document.by_id(tabs[1].get("aria-controls") or "")
    assert panel is not None and panel.get("aria-labelledby") == tabs[1].get("id")
    assert panel.get("role") == "tabpanel" and panel.get("tabindex") == "0"


def test_card_is_named_by_its_title_only_when_it_has_an_id() -> None:
    document = parse('{% call ui.card("Mails", title_id="mails-title") %}x{% endcall %}')
    card = document.one("section")
    assert accessible_text(document, card) == "Mails"
    untitled = Document(render('{% call ui.card("Mails") %}x{% endcall %}')).one("section")
    assert not untitled.has("aria-labelledby")


def test_chart_exposes_an_image_role_with_a_text_alternative() -> None:
    document = parse('{{ ui.chart("Traffic", "last day", plot="<i>x</i>", accessible_data="12 mails") }}')
    figure = document.one("figure")
    image = document.one("div", role="img")
    assert image.get("aria-label") == "Traffic: last day"
    assert image in figure.descendants()
    assert not document.find_all("i")
    assert document.one("div", **{"class": "ui-chart-alt"}).text == "12 mails"


def test_unsupported_panel_names_the_reason_with_a_badge() -> None:
    document = parse('{{ ui.unsupported("Queue", "no way proven") }}')
    panel = document.one("section")
    assert panel.get("aria-label") == "Queue"
    assert "Not supported" in panel.text
    assert "no way proven" in panel.text
    assert document.find_all("span", **{"class": "ui-status ui-status-neutral"})


def test_problem_panel_prefixes_an_unsupported_reason_exactly_once() -> None:
    plain = SimpleNamespace(state="unsupported", reason="no way proven")
    prefixed = SimpleNamespace(state="unsupported", reason="Not supported: no way proven")
    assert (
        parse("{{ ui.problem_panel('Queue', problem) }}", problem=plain).one("p").text == "not supported: no way proven"
    )
    assert (
        parse("{{ ui.problem_panel('Queue', problem) }}", problem=prefixed).one("p").text
        == "Not supported: no way proven"
    )


@pytest.mark.parametrize(
    ("state", "target", "badge", "href", "label"),
    [
        (
            ConnectionState.NOT_CONNECTED,
            "services",
            "Unavailable",
            "/ui/system?tab=services",
            "Mail server not connected",
        ),
        (ConnectionState.VERSION_NOT_CONFIRMED, "setup", "Unknown", "/ui/setup", "Mail server version not confirmed"),
        (
            ConnectionState.VERSION_CHECKING,
            "services",
            "Analyzing",
            "/ui/system?tab=services",
            "Mail server version not confirmed",
        ),
        (ConnectionState.PENDING, "services", "Analyzing", "/ui/system?tab=services", "Mail server is being read"),
        (ConnectionState.NO_ADAPTER, "setup", "Failed", "/ui/setup", "No adapter for this mail server"),
    ],
)
def test_connection_notice_shows_the_signal_with_badge_reason_and_next_step(
    state: ConnectionState, target: str, badge: str, href: str, label: str
) -> None:
    facts = {
        ConnectionState.NOT_CONNECTED: {"dms_reachable": False},
        ConnectionState.VERSION_NOT_CONFIRMED: {"version_confirmed": False, "version_lock": LockState.CHECK_FAILED},
        ConnectionState.VERSION_CHECKING: {"version_confirmed": False, "version_lock": LockState.CHECKING},
        ConnectionState.PENDING: {"dms_pending": True},
        ConnectionState.NO_ADAPTER: {"adapter_selected": False},
    }[state]
    signal = connection(ReadinessFacts(setup_offered=target == "setup", **facts))
    assert signal.state is state
    source = render("{{ ui.connection_notice(signal, setup_cta=True) }}", signal=signal)
    document = parse("{{ ui.connection_notice(signal, setup_cta=True) }}", signal=signal)
    panel = document.one("section")
    assert panel.get("aria-label") == label
    assert badge in panel.text
    assert signal.reason in panel.text
    link = document.one("a")
    assert link.get("href") == href
    assert signal.next_step in source
    # Setup is the primary action of the notice: the same button the dashboard offered before (decision 10).
    assert ("Start setup" in link.text) is (target == "setup")
    assert ("ui-button-primary" in (link.get("class") or "")) is (target == "setup")
    assert "Not supported" not in panel.text


def test_connection_notice_offers_the_setup_button_only_where_the_page_asks_for_it() -> None:
    signal = connection(ReadinessFacts(setup_offered=True, adapter_selected=False))
    plain = render("{{ ui.connection_notice(signal) }}", signal=signal)
    assert "Start setup" not in plain
    assert signal.next_step not in plain
    assert "Start setup" in render("{{ ui.connection_notice(signal, setup_cta=True) }}", signal=signal)


def test_connection_notice_renders_nothing_while_connected() -> None:
    assert (
        render(
            "{{ ui.connection_notice(signal) }}",
            signal=connection(
                ReadinessFacts(adapter_selected=True, dms_pending=False, dms_reachable=True, version_confirmed=True)
            ),
        ).strip()
        == ""
    )


def test_form_dialog_is_a_modal_with_close_controls_and_an_error_slot() -> None:
    document = parse(
        '{% call ui.form_dialog("add-dialog", "Add thing", "/ui/things/add", "thing-add") %}<p>fields</p>{% endcall %}'
    )
    dialog = document.one("dialog")
    assert dialog.get("id") == "add-dialog"
    assert dialog.get("aria-labelledby") == "add-dialog-title"
    assert dialog.has("data-backdrop-close")
    assert dialog.has("data-reset-on-close")
    assert accessible_text(document, dialog) == "Add thing"
    heading = document.by_id("add-dialog-title")
    assert heading is not None
    assert heading.tag == "h2"
    assert heading.text == "Add thing"
    form = document.one("form")
    assert form.get("id") == "thing-add"
    assert form.get("hx-post") == "/ui/things/add"
    assert form.get("hx-target") == "#view-body"
    assert accessible_text(document, form) == "Add thing"
    assert form in dialog.descendants()
    close_icon = document.one("button", **{"aria-label": "Close dialog"})
    assert close_icon.has("data-dialog-close")
    assert close_icon.get("type") == "button"
    cancel = [button for button in document.find_all("button") if button.text == "Cancel"]
    assert len(cancel) == 1
    assert cancel[0].has("data-dialog-close")
    assert form.get("hx-disabled-elt")
    assert document.find_all("div", **{"data-form-error": True})
    assert [button.get("type") for button in document.find_all("button") if button.get("type") == "submit"] == [
        "submit"
    ]
    assert document.one("p").text == "fields"


def test_an_icon_only_button_keeps_its_label_as_name_and_tooltip() -> None:
    document = parse(
        '{{ ui.button("Stage removal", kind="danger", icon="delete", icon_only=True) }}'
        '{{ ui.button("Check DNS", icon="sticky_note_2", icon_only=True, aria_label="Check DNS of a.example") }}'
        '{{ ui.dialog_open("d", "Remove", kind="danger", icon="delete", icon_only=True) }}'
        '{{ ui.link_button("Edit", "/ui/x", icon="edit", icon_only=True) }}'
    )
    removal, dns, opener = document.find_all("button")
    [link] = document.find_all("a")
    assert (link.get("aria-label"), link.get("title"), link.get("href")) == ("Edit", "Edit", "/ui/x")
    assert (opener.get("aria-label"), opener.get("title"), opener.get("data-dialog-open")) == ("Remove", "Remove", "d")
    assert (removal.get("aria-label"), removal.get("title")) == ("Stage removal", "Stage removal")
    assert (dns.get("aria-label"), dns.get("title")) == ("Check DNS of a.example", "Check DNS")
    for button in (removal, dns, opener, link):
        assert "ui-button-icon" in button.classes
        [icon] = button.children
        assert (icon.tag, icon.get("aria-hidden")) == ("span", "true")
        assert "material-icons" in icon.classes


def test_every_add_or_create_button_leads_with_a_decorative_plus_icon() -> None:
    document = parse(
        '{{ ui.button("Create user", kind="primary", type="submit") }}'
        '{{ ui.link_button("Create mailbox", "/ui/mailboxes/new", kind="primary") }}'
        '{{ ui.dialog_open("d", "Add record", kind="primary") }}'
        '{{ ui.button("Stage removal", kind="danger") }}'
        '{{ ui.dialog_open("e", "Remove", kind="danger") }}'
    )
    controls = [*document.find_all("button"), *document.find_all("a")]
    by_name = {control.name_text: control for control in controls}
    assert set(by_name) == {"Create user", "Create mailbox", "Add record", "Stage removal", "Remove"}
    for name in ("Create user", "Create mailbox", "Add record"):
        icon = by_name[name].children[0]
        assert (icon.tag, icon.get("aria-hidden"), icon.text) == ("span", "true", "add")
        assert "material-icons" in icon.classes
    for name in ("Stage removal", "Remove"):
        assert by_name[name].children == []


def test_a_new_password_field_has_toggle_in_the_input_actions_and_a_closed_panel() -> None:
    document = parse('{{ ui.password_field("Password", "password", "pw", confirm_id="pw2") }}')
    assert document.one("div", **{"data-password-field": "new"})
    assert document.one("input").get("autocomplete") == "new-password"
    assert document.one("input").get("data-lpignore") == "true"
    assert document.one("button", **{"data-password-toggle": "pw"}).has("hidden")
    group = document.one("input").parent
    assert "ui-input-group" in group.classes
    assert document.one("button", **{"data-password-toggle": "pw"}).parent is group
    assert document.one("button", **{"data-password-generate": "pw"}).get("data-password-confirm") == "pw2"
    assert document.one("button", **{"data-password-copy": "pw"}).has("hidden")
    assert document.one("button", **{"data-password-generate": "pw"}).has("hidden")
    panel = document.one("details")
    assert not panel.has("open")
    assert document.one("input").get("aria-describedby") == "pw-requirements"


def test_secret_entry_fields_have_a_toggle_only() -> None:
    for purpose, autocomplete in (("current", "current-password"), ("confirm", "new-password")):
        document = parse(f'{{{{ ui.password_field("Secret", "secret", "pw", purpose="{purpose}") }}}}')
        assert document.one("input").get("autocomplete") == autocomplete
        assert not document.one("input").has("data-lpignore")
        assert not document.one("input").has("data-1p-ignore")
        assert document.find_all("button", **{"data-password-toggle": "pw"})
        for absent in ("data-password-generate", "data-password-copy"):
            assert document.find_all("button", **{absent: True}) == []
        assert document.find_all("details") == []
        assert document.find_all("input")[0].get("aria-describedby") is None


def test_a_new_password_field_without_generate_keeps_toggle_and_panel() -> None:
    document = parse('{{ ui.password_field("New", "new", "pw", generate=False) }}')
    assert document.find_all("button", **{"data-password-toggle": "pw"})
    for absent in ("data-password-generate", "data-password-copy"):
        assert document.find_all("button", **{absent: True}) == []
    assert document.find_all("details")


def test_a_field_error_opens_the_panel_and_is_referenced_in_order() -> None:
    document = parse('{{ ui.password_field("Password", "password", "pw", error="Too short", hint="Note it.") }}')
    assert document.one("details").has("open")
    assert document.one("input").get("aria-invalid") == "true"
    assert document.one("input").get("aria-describedby") == "pw-requirements pw-error pw-hint"


def test_the_panel_lists_the_rules_with_nested_character_classes() -> None:
    document = parse('{{ ui.password_field("Password", "password", "pw") }}')
    items = document.find_all("li", **{"data-req": True})
    assert [item.get("data-req") for item in items] == [
        "length",
        "strength",
        "upper",
        "lower",
        "digit",
        "special",
        "common",
    ]
    strength = document.one("li", **{"data-req": "strength"})
    assert {child.get("data-req") for child in strength.children[-1].children} == {"upper", "lower", "digit", "special"}
    assert (
        f"{MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters"
        in document.one("li", **{"data-req": "length"}).text
    )
    assert document.find_all("div", **{"class": "pw-strength"}) == []


def test_the_length_label_follows_the_field_minimum() -> None:
    document = parse('{{ ui.password_field("Password", "password", "pw", min_length=12) }}')
    assert f"12 to {MAX_PASSWORD_LENGTH} characters" in document.one("li", **{"data-req": "length"}).text
    assert document.one("details").get("data-min-length") == "12"
    assert document.one("input").get("minlength") == "12"


def test_an_unknown_purpose_and_a_password_ui_field_are_template_errors() -> None:
    with pytest.raises(UndefinedError, match="purpose"):
        render('{{ ui.password_field("Password", "password", "pw", purpose="old") }}')
    with pytest.raises(UndefinedError, match="password_field"):
        render('{{ ui.field("Password", "password", input_type="password") }}')
