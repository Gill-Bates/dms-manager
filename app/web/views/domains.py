#!/usr/bin/env python3
#
# app/web/views/domains.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Domain view: domains, DKIM state, staging of domains, DNS and TLS checks (Requirement 32.2, 16)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from app.services.diagnostics import DnsExpectations, TlsEndpoint
from app.services.mail_objects import PasswordPolicy
from app.services.staging import POSTMASTER, ChangeItemView, StagingError
from app.services.tls_probe import TlsMode
from app.settings.registry import KEY_DOMAIN_EXISTS, KEY_MAILBOX_EXISTS, logical_key, template_value
from app.web.forms import confirmation as confirmed_flag
from app.web.support import (
    Ctx,
    FormValues,
    attempt,
    draft,
    first,
    fragment,
    open_items,
    page,
    raw_value,
    read_view,
    stage_value,
)
from app.web.views.mailboxes import NEW_ASSETS, stage_creation

router = APIRouter()
BODY = "web/domains_body.html"
MAX_DKIM_LOOKUPS = 100


def _removal_staged(staged: dict[str, ChangeItemView], name: str) -> bool:
    item = staged.get(logical_key(KEY_DOMAIN_EXISTS, name))
    return item is not None and item.new_value is False


def _context(ctx: Ctx) -> dict[str, Any]:
    view, problem = read_view(lambda: ctx.services.views.domains(ctx.actor))
    staged = open_items(ctx)
    names = [] if view is None else sorted(item.name for item in view.data)
    rows = []
    for index, name in enumerate(names):
        looked_up = index < MAX_DKIM_LOOKUPS
        dkim = None
        if looked_up:
            dkim, _ = read_view(lambda name=name: ctx.services.views.dkim_status(ctx.actor, name))
        rows.append(
            {
                "name": name,
                "dkim": None if dkim is None else dkim.data.state.value,
                "selector": None if dkim is None else dkim.data.selector,
                "dkim_not_queried": not looked_up,
                "removal_staged": _removal_staged(staged, name),
            }
        )
    manager_only = [] if not ctx.access.view else [d for d in ctx.services.staging.manager_domains() if d not in names]
    for name in manager_only:
        removal = _removal_staged(staged, name)
        rows.append({"name": name, "dkim": None, "selector": None, "removal_staged": removal, "not_in_dms": True})
    created = sorted(
        domain
        for key, item in staged.items()
        if item.new_value is True
        and (domain := template_value(KEY_DOMAIN_EXISTS, key)) is not None
        and domain not in names
        and domain not in manager_only
    )
    return {
        "rows": rows,
        "created": created,
        "problem": problem,
        "status": None if view is None else view.status,
        "min_password": PasswordPolicy.min_length,
    }


@router.get("/domains")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Domains", active="domains", **NEW_ASSETS, **_context(ctx))


def _postmaster_known(ctx: Ctx, address: str) -> bool:
    staged = open_items(ctx).get(logical_key(KEY_MAILBOX_EXISTS, address))
    if staged is not None:
        return staged.new_value is True
    view, _ = read_view(lambda: ctx.services.views.mailboxes(ctx.actor))
    return view is not None and any(box.address == address for box in view.data)


def _stage_creation(ctx: Ctx, domain: str, password: str) -> str:
    """DMS knows no empty domain, so its creation carries postmaster@<domain> unless that mailbox exists."""
    key = logical_key(KEY_DOMAIN_EXISTS, domain)
    was_staged = key in open_items(ctx)
    item = stage_value(ctx, key, True)
    address = f"{POSTMASTER}@{domain}"
    if _postmaster_known(ctx, address):
        return f"Creation of domain {domain} is staged; DMS remains unchanged until apply."
    try:
        stage_creation(ctx, address, password, None)
    except StagingError, ValueError:
        if not was_staged:
            ctx.services.staging.discard_change(ctx.actor, draft(ctx).id, item.id)
        raise
    return f"Creation of domain {domain} with mailbox {address} is staged; DMS remains unchanged until apply."


def _respond(ctx: Ctx, work: Callable[[], str]) -> HTMLResponse:
    notice = attempt(work, "Staged")
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", **_context(ctx))


@router.post("/domains/add")
def add(ctx: Ctx, values: FormValues) -> HTMLResponse:
    return _respond(ctx, lambda: _stage_creation(ctx, first(values, "domain").lower(), raw_value(values, "password")))


@router.post("/domains/remove")
def remove(ctx: Ctx, values: FormValues) -> HTMLResponse:
    domain = first(values, "domain").lower()

    def work() -> str:
        stage_value(ctx, logical_key(KEY_DOMAIN_EXISTS, domain), False)
        return f"Removal of domain {domain} is staged; DMS remains unchanged until apply."

    return _respond(ctx, work)


@router.post("/domains/dns-check")
def dns_check(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """MX, SPF, DKIM and DMARC as an Operational_Action; the confirmation box carries the user's consent."""
    hosts = tuple(host for host in first(values, "mx_hosts").replace(",", " ").split() if host)
    expectations = DnsExpectations(
        mx_hosts=hosts, spf=first(values, "spf") or None, dmarc=first(values, "dmarc") or None
    )
    report: dict[str, Any] = {}

    def work() -> str:
        result = ctx.services.diagnostics.check_dns(
            ctx.actor, first(values, "domain").lower(), expectations, confirmed=confirmed_flag(values, "confirmed")
        )
        report["dns"] = result
        return f"DNS check completed for {result.domain}."

    notice = attempt(work, "DNS check")
    return fragment(ctx, BODY, notice, dns_report=report.get("dns"), **_context(ctx))


@router.post("/domains/tls-check")
def tls_check(ctx: Ctx, values: FormValues) -> HTMLResponse:
    report: dict[str, Any] = {}

    def work() -> str:
        port = int(first(values, "port"))
        endpoint = TlsEndpoint(
            first(values, "service") or "smtp", first(values, "host").lower(), port, TlsMode(first(values, "mode"))
        )
        result = ctx.services.diagnostics.check_tls(
            ctx.actor, first(values, "domain").lower(), [endpoint], confirmed=confirmed_flag(values, "confirmed")
        )
        report["tls"] = result
        return f"TLS check completed for {result.domain}."

    notice = attempt(work, "TLS check")
    return fragment(ctx, BODY, notice, tls_report=report.get("tls"), **_context(ctx))
