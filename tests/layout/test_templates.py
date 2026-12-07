#!/usr/bin/env python3
#
# tests/layout/test_templates.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Markup contracts of the shared templates and the layout shell; escaping, CSS and contrast live in sibling modules."""

from __future__ import annotations

import importlib
import re
from types import SimpleNamespace

from html_structure import template_environment
from jinja2 import nodes
from layout_css import TEMPLATES

from app.services.staging import (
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
)


def test_dashboard_heroes_keep_unknown_states_critical_counts_and_raw_numbers() -> None:
    env = template_environment()
    env.filters["local_time"] = str
    view = env.get_template("web/dashboard_overview.html").module.view

    def line(label: str, value: str | None) -> SimpleNamespace:
        return SimpleNamespace(label=label, value=value, tone="", link=None)

    def card(id_: str, lines: list, href: str, **extra: object) -> SimpleNamespace:
        fields = {"headline": None, "summary": "", "facts": (), "status": "", "status_text": ""} | extra
        return SimpleNamespace(
            id=id_,
            title=f"{id_} <script>",
            lines=lines,
            quality=SimpleNamespace(value="unknown"),
            link=SimpleNamespace(href=href),
            **fields,
        )

    cards = [
        card(
            "system",
            [line("Service state", "Partially verified"), line("Core checks", None)],
            "/ui/system/services",
            summary="Core checks: Unknown",
        ),
        card(
            "mail-flow",
            [line("Queued", None), line("Deferred", None)],
            "/ui/queue",
            status="unsupported",
            status_text="Traffic statistics are not available from this mail server.",
        ),
        card(
            "open-issues",
            [line("Pending changes", "0")],
            "/ui/changes",
            headline="3",
            facts=("0 pending changes", "2 failed checks"),
            status="failed",
        ),
        card(
            "mailboxes",
            [line("Mailboxes", "1234"), line("Domains", "2")],
            "/ui/mailboxes",
            status="unknown",
            status_text="Storage usage is not read.",
        ),
    ]
    overview = SimpleNamespace(
        state=SimpleNamespace(value="partially_verified"),
        label="Partially verified",
        summary="Current checks are incomplete.",
        production="Not production ready.",
        simulated=False,
        action=None,
        cards=cards,
        gaps=[],
    )
    html = view(overview)
    assert html.count("ui-card-hero overview-card") == len(cards)
    assert "2 failed checks" in html and "0 pending changes" in html
    assert "Core checks: Unknown" in html
    assert 'data-number="1234"' in html and 'data-number="3"' in html
    assert 'data-number="Partially verified"' not in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<details" not in html and "<table" not in html
    assert html.count("<a ") == len(cards)
    assert "Not supported" not in html and "Failed" in html
    assert "Storage usage is not read." not in html
    mailboxes = html[html.index('id="card-mailboxes"') :]
    assert "ui-status" not in mailboxes and "data-gap" not in mailboxes
    assert 'aria-describedby="card-mailboxes-detail"' not in html
    mail_flow = html[html.index('id="card-mail-flow"') :].split("</article>", 1)[0]
    assert "ui-status" not in mail_flow and "data-gap" not in mail_flow
    assert "statistics are not available" not in html
    assert 'aria-describedby="card-mail-flow-detail"' not in html
    open_issues = html[html.index('id="card-open-issues"') :].split("</article>", 1)[0]
    assert open_issues.count('class="ui-status ') == 1
    assert len(re.findall(r'class="ui-status ', html)) == 1
    assert 'aria-describedby="card-system-detail"' not in html
    assert re.search(r'id="card-open-issues-detail" hidden>\s*<li>0 pending changes</li>', html)
    assert '<span class="overview-unknown">' not in html
    assert re.search(r'<dd class="ui-metric-value">n/a</dd>', html)
    assert 'aria-describedby="card-mail-flow-summary"' in html


def test_a_pending_hero_number_slot_shows_the_analyzing_badge_and_never_n_a() -> None:
    env = template_environment()
    env.filters["local_time"] = str
    view = env.get_template("web/dashboard_overview.html").module.view
    line = SimpleNamespace(label="Queued", value=None, tone="", link=None)
    card = SimpleNamespace(
        id="mail-flow",
        title="Mail flow",
        lines=[line],
        quality=SimpleNamespace(value="unknown"),
        link=SimpleNamespace(href="/ui/queue"),
        headline=None,
        summary="",
        facts=(),
        status="analyzing",
        status_text="Statistics are being read",
    )
    overview = SimpleNamespace(
        state=SimpleNamespace(value="partially_verified"),
        label="Partially verified",
        summary="",
        production="",
        simulated=False,
        action=None,
        cards=[card],
        gaps=[],
    )
    html = view(overview)
    value = re.search(r'<dd class="ui-metric-value">(.*?)</dd>', html, re.DOTALL)
    assert value is not None
    assert "ui-status" in value.group(1) and "Analyzing" in value.group(1)
    assert "n/a" not in value.group(1)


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

    template = template_environment().from_string(
        '{% import "components/ui.html" as ui %}{{ ui.status_badge(status) }}'
    )
    for status in STATUS_LABELS:
        rendered = template.render(status=status)
        assert f"ui-status-{expected_variants[status]}" in rendered
        assert expected_labels[status] in rendered


def test_field_macro_allows_unique_ids_for_repeated_names() -> None:
    template = template_environment().from_string(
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
        *(TEMPLATES / "layout").glob("*.html"),
        *(TEMPLATES / "components").glob("*.html"),
    ]
    assert templates
    inline_script = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>", re.IGNORECASE)
    style_attribute = re.compile(r"\sstyle\s*=", re.IGNORECASE)
    style_block = re.compile(r"<style\b", re.IGNORECASE)

    offenders = [
        f"{path.name}: {pattern.pattern}"
        for path in templates
        for pattern in (inline_script, style_attribute, style_block)
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, offenders
    shell = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert "/static/css/tokens.css" in shell
    assert "/static/css/components.css" in shell


def test_toast_region_offers_a_polite_and_an_assertive_live_region_from_page_load() -> None:
    shell = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    region = re.search(r'<section class="ui-toast-region" aria-label="Notifications">', shell)
    assert region is not None
    assert region.start() < shell.index("{% block shell %}")
    assert re.search(r'role="status" aria-live="polite" data-toast-status', shell)
    # No role="alert": an empty alert element would be a second alert beside the login failure notice.
    assert re.search(r'<div class="ui-toast-stack" aria-live="assertive" data-toast-alert>', shell)
    assert shell.index("/static/js/toast.js") < shell.index("/static/js/ui.js")


def test_footer_writes_the_build_hash_with_a_leading_hash_sign_on_one_line() -> None:
    shell = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert '<span class="app-footer-build">#{{ build_hash }}</span>' in shell
    assert re.search(r'<span class="app-footer-line">.*?class="app-footer-link"', shell, re.DOTALL)


def test_every_filter_and_test_a_template_uses_is_registered_in_the_production_environment() -> None:
    importlib.import_module("app.web.views")
    env = importlib.import_module("app.web.support").TEMPLATES.env
    missing: set[str] = set()
    for name in env.list_templates(extensions=["html"]):
        tree = env.parse(env.loader.get_source(env, name)[0])
        missing |= {
            f"{name}: filter {node.name}" for node in tree.find_all(nodes.Filter) if node.name not in env.filters
        }
        missing |= {f"{name}: test {node.name}" for node in tree.find_all(nodes.Test) if node.name not in env.tests}
    assert not missing
