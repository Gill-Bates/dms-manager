#!/usr/bin/env python3
#
# app/web/views/domains.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Domain view: domains with their cached DNS, DKIM, SPF and TLS status, staging of domains (Requirement 32.2, 57)."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import TypeAdapter, ValidationError

from app.audit.service import AuditFilter, AuditQueryError
from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.middleware.route_limit import RATE_LIMIT_HEAVY, RATE_LIMIT_OUTBOUND, rate_limit
from app.schemas.domain import DomainName
from app.services.diagnostics import DnsExpectations, DnsReport
from app.services.dkim_keygen import (
    DkimKeyError,
    StagedKey,
    generate_staged_key,
    normalize_domain,
    normalize_selector,
    productive_record,
    staged_record,
)
from app.services.dkim_overview import (
    DEFAULT_SELECTOR,
    GENERATE_ACTION,
    ORIGIN_RESTRICTED,
    ORIGIN_UNAVAILABLE,
    REGENERATE_ACTION,
    DkimOverview,
    DkimProvenance,
    DkimTarget,
    build_dkim_overview,
    dkim_provenance,
    record_name,
)
from app.services.dkim_reuse import DkimReuseResult
from app.services.dmarc_overview import DmarcOverview, build_dmarc_overview
from app.services.dns_record_state import RecordState, bounded
from app.services.dns_status import (
    DNS_CACHE,
    DNS_REFRESHER,
    SPF_POLICIES,
    build_spf_record,
    display_status,
    dkim_display,
    mx_display,
)
from app.services.domain_removal import DomainRemovalPlan
from app.services.mail_objects import PasswordPolicy
from app.services.onboarding_activation import ActivationError, ActivationStatus
from app.services.ports import PermissionDeniedError
from app.services.spf_overview import SpfOverview, build_spf_overview
from app.services.staging import POSTMASTER, ChangeItemView, StagingError
from app.settings.registry import KEY_DOMAIN_EXISTS, KEY_MAILBOX_EXISTS, logical_key, template_value
from app.web.support import (
    Ctx,
    FieldError,
    FormValues,
    as_toast,
    attempt,
    connected_read_error,
    draft,
    first,
    fragment,
    open_items,
    page,
    raw_value,
    read_view,
    render,
    stage_value,
)
from app.web.views.mailboxes import NEW_ASSETS, require_connected, stage_creation

router = APIRouter()
BODY = "web/domains_body.html"
EDIT_BODY = "web/domain_edit_body.html"
MAX_DKIM_LOOKUPS = 100
# Names listed in a sentence or a dialog; the staged changes themselves are never cut.
MAX_NAMED = 10
# The DKIM, SPF and DMARC panels poll the background lookup every 2 seconds; after this many polls they say unknown.
MAX_LOOKUP_WAIT = 8
DKIM_PANEL = "web/domains_dkim.html"
SPF_PANEL = "web/domains_spf.html"
DMARC_PANEL = "web/domains_dmarc.html"
STATUS_PANEL = "web/domains_status.html"
ASSETS = {**NEW_ASSETS, "page_scripts": [*NEW_ASSETS["page_scripts"], "/static/js/copy-text.js"]}


def _count(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def named(items: tuple[str, ...]) -> str:
    """The first names of a list for a sentence; the rest is counted."""
    shown = ", ".join(items[:MAX_NAMED])
    return shown if len(items) <= MAX_NAMED else f"{shown} and {len(items) - MAX_NAMED} more"


def _removal_notice(plan: DomainRemovalPlan) -> str:
    kept = []
    if plan.regex_aliases:
        kept.append(f"regex aliases to review: {named(plan.regex_aliases)}")
    if plan.forwarders:
        kept.append(f"forwarders that stay: {named(plan.forwarders)}")
    tail = f"; {'; '.join(kept)}" if kept else ""
    return (
        f"Removal of {plan.domain} staged: {_count(len(plan.mailboxes), 'mailbox', 'mailboxes')}, "
        f"{_count(len(plan.aliases), 'alias', 'aliases')}. Mail data is handled in the review{tail}."
    )


def _removal_plans(ctx: Ctx, names: list[str]) -> dict[str, DomainRemovalPlan]:
    """What each removal takes with it; empty when the mail objects cannot be read, which hides the removal."""
    if not names or not ctx.access.stage:
        return {}
    try:
        return ctx.services.staging.preview_domain_removals(ctx.actor, names)
    except StagingError, PermissionDeniedError:
        return {}


def _removal_staged(staged: dict[str, ChangeItemView], name: str) -> bool:
    item = staged.get(logical_key(KEY_DOMAIN_EXISTS, name))
    return item is not None and item.new_value is False


def _context(ctx: Ctx, *, lookup: bool = True) -> dict[str, Any]:
    """The overview context; ``lookup`` allows a background DNS refresh."""
    connection = ctx.services.dms_connection()
    view, problem = (None, None)
    if connection.connected:
        view, problem = read_view(lambda: ctx.services.views.domains(ctx.actor), ctx.services.dms_connection)
        problem = connected_read_error(problem)
    staged = open_items(ctx)
    names = [] if view is None else sorted(item.name for item in view.data)
    rows = []
    host = _mail_host(ctx) or ""
    tls = _tls_status(ctx)
    for index, name in enumerate(names):
        looked_up = index < MAX_DKIM_LOOKUPS
        dkim = dkim_problem = None
        if looked_up:
            dkim, dkim_problem = read_view(lambda name=name: ctx.services.views.dkim_status(ctx.actor, name))
        cached = DNS_CACHE.get(name)
        row_selector = None if dkim is None else dkim.data.selector
        rows.append(
            {
                "name": name,
                "dns": mx_display(None if cached is None else cached.mx, host),
                "spf_dns": display_status(None if cached is None else cached.spf),
                "spf_detail": None if cached is None or cached.spf is None else bounded(cached.spf.actual),
                "dkim_dns": dkim_display(None if cached is None else cached.dkim),
                "lookup_pending": cached is None and _expects_lookup(ctx, 0, lookup=lookup),
                "tls": tls,
                "dkim": None if dkim is None else dkim.data.state.value,
                "selector": row_selector,
                "dkim_not_queried": not looked_up,
                "dkim_problem": None if dkim_problem is None else dkim_problem.state,
                "removal_staged": _removal_staged(staged, name),
            }
        )
    requested = {row["name"] for row in rows if row["lookup_pending"]}
    for name in sorted(requested):
        target = _dkim_subject(ctx, name, next(row["selector"] for row in rows if row["name"] == name), "")
        DNS_REFRESHER.request(name, lambda target=target: _dkim_lookup(ctx, target))
    listed = ctx.access.view and connection.connected
    manager_only = [d for d in ctx.services.staging.manager_domains() if d not in names] if listed else []
    for name in manager_only:
        removal = _removal_staged(staged, name)
        rows.append({"name": name, "dkim": None, "selector": None, "removal_staged": removal, "not_in_dms": True})
    plans = _removal_plans(ctx, [row["name"] for row in rows])
    for row in rows:
        row["removal_plan"] = plans.get(row["name"])
    created = sorted(
        domain
        for key, item in staged.items()
        if connection.connected
        and item.new_value is True
        and (domain := template_value(KEY_DOMAIN_EXISTS, key)) is not None
        and domain not in names
        and domain not in manager_only
    )
    return {
        "connection": connection,
        "rows": rows,
        "created": created,
        "problem": problem,
        "status": None if view is None else view.status,
        "min_password": PasswordPolicy.min_length,
        "max_named": MAX_NAMED,
    }


def _dkim_subject(ctx: Ctx, name: str, dms_selector: str | None, hint: str) -> DkimTarget:
    """The selector to look up: a staged key wins, then the selector DMS reports, then the default.

    The expected record comes from a staged key alone: a published record never validates itself.
    """
    normalized: dict[str, str | None] = {}
    mapped = ctx.services.dkim_selectors(name)[1] or ""
    for label, value in (
        ("hint", hint),
        ("active", dms_selector or ""),
        ("map", mapped),
        ("default", DEFAULT_SELECTOR),
    ):
        try:
            normalized[label] = normalize_selector(value)
        except DkimKeyError:
            normalized[label] = None
    candidates = list(dict.fromkeys(value for value in normalized.values() if value))
    root = ctx.services.dkim_managed_dir
    if root is not None:
        for candidate in candidates:
            try:
                staged = staged_record(root, name, candidate)
            except DkimKeyError:
                continue
            if staged is not None:
                return DkimTarget(name, staged.selector, "staged", staged.record_value)
    for candidate in candidates:
        installed = productive_record(ctx.services.dkim_config_dir, name, candidate)
        if installed is not None:
            return DkimTarget(name, installed.selector, "installed", installed.record_value, installed=True)
    # A mapped selector without a key is not looked up.
    fallback = normalized["hint"] or normalized["active"] or normalized["default"] or candidates[0]
    return DkimTarget(name, fallback, "active" if fallback == normalized["active"] else "default")


def _dkim_lookup(ctx: Ctx, target: DkimTarget) -> DnsReport:
    """Runs in the refresh thread; the staged key, when there is one, is the expected record."""
    host = _mail_host(ctx)
    expectations = DnsExpectations(
        mx_hosts=(host,) if host else (), dkim_selector=target.selector, dkim_record=target.staged_record
    )
    return ctx.services.diagnostics.check_dns(ctx.actor, target.domain, expectations)


def _expects_lookup(ctx: Ctx, wait: int, *, lookup: bool) -> bool:
    """Whether a background lookup may still arrive; never in a simulation or without the right to check DNS."""
    return lookup and ctx.access.operate and not ctx.simulated and wait < MAX_LOOKUP_WAIT


def _request_lookup(ctx: Ctx, target: DkimTarget, *states: RecordState) -> None:
    """Start the background lookup when an overview waits for one; it serves both tabs through the shared cache."""
    if RecordState.CHECKING in states:
        DNS_REFRESHER.request(target.domain, lambda: _dkim_lookup(ctx, target))


def _dkim_origin(ctx: Ctx, target: DkimTarget) -> DkimProvenance | None:
    """Where a prepared key comes from, proven by the generator's audit entry only; never from the key file."""
    if target.staged_record is None:
        return None
    if not ctx.access.audit:
        return DkimProvenance(ORIGIN_RESTRICTED)
    try:
        rows = [
            row
            for action in (GENERATE_ACTION, REGENERATE_ACTION)
            for row in ctx.services.audit.query(ctx.actor, AuditFilter(action=action, newest_first=True))
        ]
    except AuditQueryError, PermissionDeniedError, sqlite3.Error:
        return DkimProvenance(ORIGIN_UNAVAILABLE)
    return dkim_provenance(rows, record_name(target.domain, target.selector))


def _dkim_overview(ctx: Ctx, target: DkimTarget, wait: int, *, lookup: bool) -> DkimOverview:
    """Judge the cached lookup; without one the panel says checking."""
    waiting = _expects_lookup(ctx, wait, lookup=lookup)
    return build_dkim_overview(
        target, DNS_CACHE.get(target.domain), waiting=waiting, provenance=_dkim_origin(ctx, target)
    )


def _spf_overview(ctx: Ctx, target: DkimTarget, wait: int, *, lookup: bool) -> SpfOverview:
    """Judge the cached SPF lookup; without one the panel says checking."""
    waiting = _expects_lookup(ctx, wait, lookup=lookup)
    return build_spf_overview(target.domain, DNS_CACHE.get(target.domain), waiting=waiting)


def _dmarc_overview(ctx: Ctx, target: DkimTarget, wait: int, *, lookup: bool) -> DmarcOverview:
    """Judge the cached DMARC lookup; without one the panel says checking."""
    waiting = _expects_lookup(ctx, wait, lookup=lookup)
    return build_dmarc_overview(target.domain, DNS_CACHE.get(target.domain), waiting=waiting)


_SECONDS_PER_MINUTE = 60
_MINUTES_PER_HOUR = 60


def _age(seconds: float) -> str:
    minutes = int(seconds // _SECONDS_PER_MINUTE)
    if minutes < 1:
        return "less than a minute ago"
    if minutes < _MINUTES_PER_HOUR:
        return f"{_count(minutes, 'minute', 'minutes')} ago"
    return f"{_count(minutes // _MINUTES_PER_HOUR, 'hour', 'hours')} ago"


def _status_overview(
    ctx: Ctx, domain: str, dkim: DkimOverview, spf: SpfOverview, dmarc: DmarcOverview
) -> dict[str, Any]:
    """The overview row of one domain: the shared cached lookup and TLS assessment plus the three DNS judgements."""
    cached = DNS_CACHE.get(domain)
    dns = mx_display(None if cached is None else cached.mx, _mail_host(ctx) or "")
    if cached is None and dkim.state is RecordState.CHECKING:
        dns = RecordState.CHECKING.value
    rows = [
        ("DNS", dns),
        ("TLS", _tls_status(ctx)),
        ("DKIM", dkim.state.value),
        ("SPF", spf.state.value),
        ("DMARC", dmarc.state.value),
    ]
    keys = [key for _, key in rows]
    overall = (
        RecordState.CHECKING.value
        if RecordState.CHECKING.value in keys
        else "correct"
        if all(key == "correct" for key in keys)
        else "mismatch"
        if any(key in ("mismatch", "missing") for key in keys)
        else "unknown"
    )
    return {
        "domain": domain,
        "rows": rows,
        "overall": overall,
        "checked": None if cached is None else _age(time.monotonic() - cached.checked_at),
    }


def _edit_context(ctx: Ctx, domain: str, selector: str = "", *, lookup: bool = True) -> dict[str, Any]:
    """The DKIM, SPF and DMARC overviews of one managed domain; the page exists only for a managed domain.

    Raises:
        ValueError: the domain is not managed by this mail server.
    """
    connection = ctx.services.dms_connection()
    context: dict[str, Any] = {
        "connection": connection,
        "domain": domain.strip().lower(),
        "dkim_overview": None,
        "dkim_reuse_offered": False,
        "dkim_install_offered": False,
        "dkim_selectors": (),
        "dkim_selected": None,
        "spf_overview": None,
        "dmarc_overview": None,
        "status_overview": None,
        "spf_policies": list(SPF_POLICIES.items()),
        "dkim_wait": 0,
        "status_wait": 0,
        "spf_wait": 0,
        "dmarc_wait": 0,
    }
    if not connection.connected:
        return context
    name, dms_selector, _ = _managed_domain(ctx, domain)
    target = _dkim_subject(ctx, name, dms_selector, selector)
    dkim = _dkim_overview(ctx, target, 0, lookup=lookup)
    spf = _spf_overview(ctx, target, 0, lookup=lookup)
    dmarc = _dmarc_overview(ctx, target, 0, lookup=lookup)
    _request_lookup(ctx, target, dkim.state, spf.state, dmarc.state)
    return {
        **context,
        "domain": name,
        "dkim_overview": dkim,
        "dkim_reuse_offered": ctx.services.dkim_reuse_offered(ctx.actor, name, dkim.selector),
        "dkim_install_offered": ctx.services.dkim_install_offered(ctx.actor, name, dkim.selector),
        "dkim_selectors": ctx.services.dkim_selectors(name)[0],
        "dkim_selected": ctx.services.dkim_selectors(name)[1],
        "spf_overview": spf,
        "dmarc_overview": dmarc,
        "status_overview": _status_overview(ctx, name, dkim, spf, dmarc),
    }


def _edit_fragment(
    ctx: Ctx, domain: str, notice: Any, selector: str = "", *, always_toast: bool = False, **extra: Any
) -> HTMLResponse:
    """The edit page body after an action; the overview body when the domain is not managed.

    A freshly generated key (``dkim_generated`` in ``extra``) suppresses the background lookup.
    """
    toast = always_toast or as_toast(notice)
    lookup = extra.get("dkim_generated") is None
    try:
        context = _edit_context(ctx, domain, selector, lookup=lookup)
    except ValueError:
        return fragment(ctx, BODY, notice, toast=toast, **_context(ctx))
    return fragment(ctx, EDIT_BODY, notice, toast=toast, **extra, **context)


@router.get("/domains")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Domains", active="domains", **ASSETS, **_context(ctx))


def _edit_page(ctx: Ctx, domain: str) -> Response:
    if not ctx.access.operate:
        return RedirectResponse("/ui/domains", status_code=HTTPStatus.SEE_OTHER)
    try:
        context = _edit_context(ctx, domain)
    except ValueError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "Unknown domain.") from None
    return page(ctx, EDIT_BODY, title=f"Domain {context['domain']}", active="domains", **ASSETS, **context)


def _postmaster_known(ctx: Ctx, address: str) -> bool:
    staged = open_items(ctx).get(logical_key(KEY_MAILBOX_EXISTS, address))
    if staged is not None:
        return staged.new_value is True
    view, _ = read_view(lambda: ctx.services.views.mailboxes(ctx.actor))
    return view is not None and any(box.address == address for box in view.data)


_DOMAIN_NAME = TypeAdapter(DomainName)


def _stage_creation(ctx: Ctx, domain: str, password: str) -> str:
    """DMS knows no empty domain, so its creation carries postmaster@<domain> unless that mailbox exists."""
    try:
        _DOMAIN_NAME.validate_python(domain)
    except ValidationError:
        message = "Enter a valid domain name, such as example.org."
        raise ValueError(message) from None
    key = logical_key(KEY_DOMAIN_EXISTS, domain)
    was_staged = key in open_items(ctx)
    item = stage_value(ctx, key, True)
    address = f"{POSTMASTER}@{domain}"
    if _postmaster_known(ctx, address):
        return f"Creation of domain {domain} staged."
    try:
        stage_creation(ctx, address, password, None)
    except StagingError, ValueError:
        if not was_staged:
            ctx.services.staging.discard_change(ctx.actor, draft(ctx).id, item.id)
        raise
    return f"Creation of domain {domain} with mailbox {address} staged."


def _respond(ctx: Ctx, work: Callable[[], str], field: str = "domain") -> HTMLResponse:
    notice = attempt(work, "Staged", field, ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=as_toast(notice), **_context(ctx))


@router.post("/domains/add")
def add(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        require_connected(ctx)
        return _stage_creation(ctx, first(values, "domain").lower(), raw_value(values, "password"))

    return _respond(ctx, work)


@router.post("/domains/remove")
def remove(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Staging after the confirmation dialog: the domain with all its mailboxes and aliases, or nothing."""
    domain = first(values, "domain").strip().lower()

    def work() -> str:
        require_connected(ctx)
        if first(values, "confirm_domain").strip().lower() != domain:
            message = "Enter the domain name to confirm."
            raise FieldError(message, "confirm_domain")
        plan = ctx.services.staging.stage_domain_removal(ctx.actor, draft(ctx).id, domain)
        return _removal_notice(plan)

    return _respond(ctx, work, "confirm_domain")


def _activation(ctx: Ctx) -> ActivationStatus | None:
    service = ctx.services.activation
    if service is None:
        return None
    try:
        return service.status(ctx.principal)
    except PermissionDeniedError, ActivationError:
        return None


def _mail_host(ctx: Ctx) -> str | None:
    status = _activation(ctx)
    return None if status is None else status.hostname or None


def _tls_status(ctx: Ctx) -> str:
    """Status key of the setup-time trust assessment of the mail host certificate; unassessed is unknown."""
    status = _activation(ctx)
    trusted = None if status is None else status.tls_trusted
    return "unknown" if trusted is None else "correct" if trusted else "mismatch"


def _split(text: str) -> list[str]:
    return text.replace(",", " ").split()


def _verify(ctx: Ctx, values: FormValues, key: str, expectations: DnsExpectations, label: str) -> HTMLResponse:
    report: dict[str, Any] = {}

    def work() -> str:
        require_connected(ctx)
        result = ctx.services.diagnostics.check_dns(ctx.actor, first(values, "domain").lower(), expectations)
        DNS_CACHE.store(result)
        report["dns"] = result
        return f"{label} check completed for {result.domain}."

    notice = attempt(work, f"{label} check", connection=ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, toast=True, **{key: report.get("dns")}, **_context(ctx))


@router.post("/domains/dns-refresh", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def dns_refresh(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Row action: look up SPF and DKIM of one domain and cache the result for the table."""
    domain = first(values, "domain").lower()
    dkim, _ = read_view(lambda: ctx.services.views.dkim_status(ctx.actor, domain))
    selector = None if dkim is None else dkim.data.selector
    return _verify(ctx, values, "dns_report", DnsExpectations(dkim_selector=selector), "DNS")


_UNKNOWN_DOMAIN = "This domain is not managed by this mail server. Choose a domain from the list."


def _managed_domain(ctx: Ctx, wanted: str) -> tuple[str, str | None, list[str]]:
    """The managed domain named by the request, the selector DMS reports for it and all managed domains.

    Raises:
        ValueError: the domain is not managed by this mail server.
    """
    name = wanted.strip().lower()
    view, _ = read_view(lambda: ctx.services.views.domains(ctx.actor))
    names = [] if view is None else sorted(item.name for item in view.data)
    if name not in names:
        raise ValueError(_UNKNOWN_DOMAIN)
    dkim, _ = read_view(lambda: ctx.services.views.dkim_status(ctx.actor, name))
    return name, None if dkim is None else dkim.data.selector, names


def _recheck(ctx: Ctx, values: FormValues, label: str) -> HTMLResponse:
    """Look up the published records again; the selector and the expected DKIM record are composed by the server."""

    def work() -> str:
        require_connected(ctx)
        name, dms_selector, _ = _managed_domain(ctx, first(values, "domain"))
        target = _dkim_subject(ctx, name, dms_selector, "")
        expectations = DnsExpectations(dkim_selector=target.selector, dkim_record=target.staged_record)
        result = ctx.services.diagnostics.check_dns(ctx.actor, name, expectations)
        DNS_CACHE.store(result)
        return f"{label} check completed for {result.domain}."

    notice = attempt(work, f"{label} check", connection=ctx.services.dms_connection)
    return _edit_fragment(ctx, first(values, "domain"), notice, always_toast=True)


def _panel(ctx: Ctx, template: str, domain: str, wait: int) -> HTMLResponse:
    """One panel alone, polled while the background lookup of the published record is pending."""
    if not ctx.access.operate:
        raise HTTPException(HTTPStatus.FORBIDDEN, "You do not have permission to check DNS.")
    connection = ctx.services.dms_connection()
    if not connection.connected:
        key = {DKIM_PANEL: "dkim_overview", DMARC_PANEL: "dmarc_overview", STATUS_PANEL: "status_overview"}.get(
            template, "spf_overview"
        )
        return render(ctx, template, {"connection": connection, key: None})
    try:
        name, dms_selector, _ = _managed_domain(ctx, domain)
    except ValueError:
        raise HTTPException(HTTPStatus.NOT_FOUND, "Unknown domain.") from None
    target = _dkim_subject(ctx, name, dms_selector, "")
    if template == STATUS_PANEL:
        dkim = _dkim_overview(ctx, target, wait, lookup=True)
        spf = _spf_overview(ctx, target, wait, lookup=True)
        dmarc = _dmarc_overview(ctx, target, wait, lookup=True)
        _request_lookup(ctx, target, dkim.state, spf.state, dmarc.state)
        status = _status_overview(ctx, name, dkim, spf, dmarc)
        return render(ctx, template, {"status_overview": status, "status_wait": wait, "connection": connection})
    if template == DKIM_PANEL:
        dkim = _dkim_overview(ctx, target, wait, lookup=True)
        context: dict[str, Any] = {"dkim_overview": dkim, "dkim_wait": wait}
        state = dkim.state
    elif template == DMARC_PANEL:
        dmarc = _dmarc_overview(ctx, target, wait, lookup=True)
        context = {"dmarc_overview": dmarc, "dmarc_wait": wait}
        state = dmarc.state
    else:
        spf = _spf_overview(ctx, target, wait, lookup=True)
        context = {"spf_overview": spf, "spf_policies": list(SPF_POLICIES.items()), "spf_wait": wait}
        state = spf.state
    _request_lookup(ctx, target, state)
    return render(ctx, template, {**context, "connection": connection})


@router.post("/domains/status-recheck", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def status_recheck(ctx: Ctx, values: FormValues) -> HTMLResponse:
    return _recheck(ctx, values, "Status")


@router.get("/domains/status-state")
def status_state(ctx: Ctx, domain: str = "", wait: Annotated[int, Query(ge=0, le=MAX_LOOKUP_WAIT)] = 0) -> HTMLResponse:
    """The status panel alone."""
    return _panel(ctx, STATUS_PANEL, domain, wait)


@router.post("/domains/dkim-recheck", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def dkim_recheck(ctx: Ctx, values: FormValues) -> HTMLResponse:
    return _recheck(ctx, values, "DKIM")


@router.get("/domains/dkim-state")
def dkim_state(ctx: Ctx, domain: str = "", wait: Annotated[int, Query(ge=0, le=MAX_LOOKUP_WAIT)] = 0) -> HTMLResponse:
    """The DKIM panel alone."""
    return _panel(ctx, DKIM_PANEL, domain, wait)


@router.post("/domains/spf-recheck", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def spf_recheck(ctx: Ctx, values: FormValues) -> HTMLResponse:
    return _recheck(ctx, values, "SPF")


@router.get("/domains/spf-state")
def spf_state(ctx: Ctx, domain: str = "", wait: Annotated[int, Query(ge=0, le=MAX_LOOKUP_WAIT)] = 0) -> HTMLResponse:
    """The SPF panel alone."""
    return _panel(ctx, SPF_PANEL, domain, wait)


@router.post("/domains/dmarc-recheck", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def dmarc_recheck(ctx: Ctx, values: FormValues) -> HTMLResponse:
    return _recheck(ctx, values, "DMARC")


@router.get("/domains/dmarc-state")
def dmarc_state(ctx: Ctx, domain: str = "", wait: Annotated[int, Query(ge=0, le=MAX_LOOKUP_WAIT)] = 0) -> HTMLResponse:
    """The DMARC panel alone."""
    return _panel(ctx, DMARC_PANEL, domain, wait)


@router.post("/domains/spf-build", dependencies=[Depends(rate_limit(RATE_LIMIT_HEAVY))])
def spf_build(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Compose the recommended SPF TXT value; nothing is stored or published."""
    built: dict[str, Any] = {}

    def work() -> str:
        built["record"] = build_spf_record(
            use_mx=first(values, "use_mx") == "1",
            includes=_split(first(values, "includes")),
            addresses=_split(first(values, "addresses")),
            policy=first(values, "policy"),
        )
        return "SPF record composed; publish it as a TXT record at the domain apex."

    notice = attempt(work, "SPF record")
    return _edit_fragment(ctx, first(values, "domain"), notice, always_toast=True, spf_built=built.get("record"))


DKIM_STAGED_NOTICE = "DKIM key staged. It is not installed and does not sign mail."
_DKIM_FIELD_TEXT = {
    "the domain is not a valid DNS name": ("domain", "Enter a valid domain name, such as example.org."),
    "the domain is not managed by this mail server": (
        "domain",
        "This domain is not managed by this mail server; no key was generated. Choose a domain from the domain list.",
    ),
    "the selector must be one DNS label: letters, digits and inner hyphens, at most 63": (
        "selector",
        "Enter a selector of letters, digits and inner hyphens, at most 63 characters, such as mail.",
    ),
}
_DKIM_REFUSAL_TEXT = {
    "a DKIM key for this selector is already installed": (
        "A DKIM key for this domain and selector is already installed; it was left unchanged. Choose another selector."
    ),
    "a DKIM key for this selector is already staged": (
        "A DKIM key for this domain and selector is already staged; it was left unchanged. Choose another selector."
    ),
    "the productive DKIM configuration could not be checked": (
        "The productive DKIM keys of the mail server could not be checked; no key was generated."
    ),
    "the managed domains could not be read": (
        "The managed domains of the mail server could not be read; no key was generated."
    ),
}
_DKIM_UNSAFE_TEXT = "The DKIM staging directory is not safe to use; no key was generated."
_DKIM_INVALID_TARGET = "(invalid input)"
_DKIM_UNAVAILABLE = "DKIM key generation is unavailable: the managed directory is not configured."
_DKIM_WRITE_FAILED = "The DKIM key could not be written to the staging directory; no key was generated."


def _dkim_target(domain: str, selector: str) -> str:
    """The audit target from normalized input only, so no user-supplied control character reaches the log."""
    try:
        return f"{normalize_selector(selector)}._domainkey.{normalize_domain(domain)}"
    except DkimKeyError:
        return _DKIM_INVALID_TARGET


def _managed_domains(ctx: Ctx) -> frozenset[str] | None:
    """The domains of the authoritative DMS domain list, or None when it is unavailable or only a stale copy."""
    view, _ = read_view(lambda: ctx.services.views.domains(ctx.actor))
    if view is None or view.stale_since is not None:
        return None
    return frozenset(item.name for item in view.data)


def _dkim_generate(ctx: Ctx, domain: str, selector: str, *, regenerate: bool = False) -> StagedKey:
    """Stage a key for an Administrator; the audit entry names the DNS record only, never key material.

    A regeneration is audited as `dkim.regenerate`.
    """
    target = _dkim_target(domain, selector)
    action = REGENERATE_ACTION if regenerate else GENERATE_ACTION

    def audit(result: str) -> None:
        event = AuditEvent(ctx.actor.name, action, result, target, ctx.actor.source_ip)
        ctx.services.audit_log.record(event)

    if not ctx.access.settings:
        audit("denied")
        raise PermissionDeniedError(ctx.actor.name, PERMISSION_SETTINGS)
    root = ctx.services.dkim_managed_dir
    if root is None:
        audit("unavailable")
        raise ValueError(_DKIM_UNAVAILABLE)
    try:
        managed = _managed_domains(ctx)
        staged = generate_staged_key(root, ctx.services.dkim_config_dir, domain, selector, managed_domains=managed)
    except DkimKeyError as error:
        audit("rejected")
        reason = str(error)
        if reason in _DKIM_FIELD_TEXT:
            field, text = _DKIM_FIELD_TEXT[reason]
            raise FieldError(text, field) from None
        raise ValueError(_DKIM_REFUSAL_TEXT.get(reason, _DKIM_UNSAFE_TEXT)) from None
    except OSError:
        audit("failed")
        raise ValueError(_DKIM_WRITE_FAILED) from None
    audit("success")
    return staged


@router.post("/domains/dkim-generate", dependencies=[Depends(rate_limit(RATE_LIMIT_OUTBOUND))])
def dkim_generate(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Explicit Administrator action: stage an RSA 2048 key and show only its public DNS TXT record."""
    generated: dict[str, StagedKey] = {}

    def work() -> str:
        require_connected(ctx)
        generated["key"] = _dkim_generate(ctx, first(values, "domain"), first(values, "selector"))
        return DKIM_STAGED_NOTICE

    notice = attempt(work, "DKIM key", connection=ctx.services.dms_connection)
    return _edit_fragment(
        ctx,
        first(values, "domain"),
        notice,
        first(values, "selector"),
        dkim_generated=generated.get("key"),
    )


_DKIM_SAME_SELECTOR_TEXT = (
    "Confirm that signing breaks until DNS and the installed key match, or choose a new selector."
)


@router.post("/domains/dkim-regenerate", dependencies=[Depends(rate_limit(RATE_LIMIT_OUTBOUND))])
def dkim_regenerate(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Administrator action: stage a new key, by default under a new selector."""
    generated: dict[str, StagedKey] = {}
    domain, selector = first(values, "domain"), first(values, "selector")

    def work() -> str:
        require_connected(ctx)
        name, dms_selector, _ = _managed_domain(ctx, domain)
        current = _dkim_subject(ctx, name, dms_selector, "").selector
        if selector.strip().lower() == current and first(values, "same_selector") != "1":
            raise FieldError(_DKIM_SAME_SELECTOR_TEXT, "selector")
        generated["key"] = _dkim_generate(ctx, domain, selector, regenerate=True)
        return DKIM_STAGED_NOTICE

    notice = attempt(work, "DKIM key", connection=ctx.services.dms_connection)
    return _edit_fragment(ctx, domain, notice, selector, dkim_generated=generated.get("key"))


_DKIM_REUSE_MISSING = "No productive DKIM key exists for this domain and selector."
DKIM_REUSE_NOTICE = (
    "The existing DKIM key is kept; nothing was changed. The DNS check stays Unknown or Missing "
    "until a readable local public key exists."
)


@router.post("/domains/dkim-reuse", dependencies=[Depends(rate_limit(RATE_LIMIT_OUTBOUND))])
def dkim_reuse(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Administrator decision: keep the productive key; the application decides, audits and writes nothing."""
    domain, selector = first(values, "domain"), first(values, "selector")

    def work() -> str:
        require_connected(ctx)
        result = ctx.services.reuse_dkim_key(ctx.actor, domain, selector)
        if result is DkimReuseResult.DENIED:
            raise PermissionDeniedError(ctx.actor.name, PERMISSION_SETTINGS)
        if result is DkimReuseResult.NO_KEY:
            raise ValueError(_DKIM_REUSE_MISSING)
        return DKIM_REUSE_NOTICE

    notice = attempt(work, "DKIM key", connection=ctx.services.dms_connection)
    return _edit_fragment(ctx, domain, notice, selector)


DKIM_INSTALLED_NOTICE = (
    "DKIM key installed and Rspamd reloaded. It signs only once the selector is chosen below; "
    "the state stays Pending until a check sees signatures."
)
DKIM_INSTALLED_NOT_RELOADED_NOTICE = (
    "DKIM key installed, but Rspamd was not reloaded. It reads the key at its next start or reload; "
    "the state stays Pending until a check sees signatures."
)
DKIM_SELECTED_NOTICE = "Signing selector saved and Rspamd reloaded. It stays Pending until a check sees signatures."
DKIM_SELECTED_NOT_RELOADED_NOTICE = (
    "Signing selector saved, but Rspamd was not reloaded. It reads the choice at its next start or reload; "
    "the state stays Pending until a check sees signatures."
)


@router.post("/domains/dkim-install", dependencies=[Depends(rate_limit(RATE_LIMIT_OUTBOUND))])
def dkim_install(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Administrator action: install the staged key through the executor; nothing is generated or published."""
    domain, selector = first(values, "domain"), first(values, "selector")

    def work() -> str:
        require_connected(ctx)
        reloaded = ctx.services.install_dkim_key(ctx.actor, domain, selector)
        return DKIM_INSTALLED_NOTICE if reloaded else DKIM_INSTALLED_NOT_RELOADED_NOTICE

    notice = attempt(work, "DKIM key", connection=ctx.services.dms_connection)
    return _edit_fragment(ctx, domain, notice, selector)


@router.post("/domains/dkim-select", dependencies=[Depends(rate_limit(RATE_LIMIT_OUTBOUND))])
def dkim_select(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Administrator action: choose which installed selector signs for the domain."""
    domain, selector = first(values, "domain"), first(values, "selector")

    def work() -> str:
        require_connected(ctx)
        reloaded = ctx.services.select_dkim_selector(ctx.actor, domain, selector)
        return DKIM_SELECTED_NOTICE if reloaded else DKIM_SELECTED_NOT_RELOADED_NOTICE

    notice = attempt(work, "DKIM selector", connection=ctx.services.dms_connection)
    return _edit_fragment(ctx, domain, notice, selector)


@router.get("/domains/{domain}")
def edit(ctx: Ctx, domain: str) -> Response:
    """The DKIM, SPF and DMARC settings of one domain; declared last so the static panel paths match first."""
    return _edit_page(ctx, domain)
