#!/usr/bin/env python3
#
# app/web/readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Collects the observable facts for the readiness banner; judging them is app.services.readiness."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from app.adapters.incompatible import IncompatibleDmsAdapter
from app.provisioning.inputs import directories
from app.services.diagnostics import DnsExpectations, DnsReport
from app.services.dkim_keygen import DkimKeyError, staged_record
from app.services.dms_views import DmsUnavailableError, NotSupportedError
from app.services.dns_status import DNS_CACHE, DNS_REFRESHER, dns_verdict
from app.services.drift import StateView
from app.services.onboarding_activation import ActivationError, ActivationState
from app.services.onboarding_verification import CheckResult
from app.services.ports import PermissionDeniedError
from app.services.provisioning_status import prepared_status
from app.services.readiness import Readiness, ReadinessFacts, assess
from app.web.support import read_view
from app.web.text import STARTING_POINT_DEFAULT, STARTING_POINT_REASONS

if TYPE_CHECKING:
    from app.web.support import WebContext

_READY = "ready"
_PENDING = "pending"


def _setup_offered(ctx: WebContext) -> bool | None:
    service = ctx.services.onboarding
    return None if service is None else service.offer().offered


def _version_confirmed(ctx: WebContext) -> bool | None:
    if ctx.simulated:
        return False
    explain = getattr(ctx.services.adapter, "version_lock_reason", None)
    return None if explain is None else explain() is None


def _observe(ctx: WebContext) -> tuple[StateView | None, bool | None]:
    """The cached state view and whether it is a complete real read (False: failed, None: nobody could look)."""
    try:
        state = ctx.services.drift.state_view(ctx.actor, cached=True)
    except DmsUnavailableError:
        return None, False
    except NotSupportedError, PermissionDeniedError:
        return None, None
    return state, state.actual.complete and not state.actual.simulated


def collect_facts(ctx: WebContext) -> ReadinessFacts:
    """Only what was observed; everything else stays None. The Docker healthcheck is never consulted."""
    environment = ctx.request.app.state.environ
    state, reachable = _observe(ctx)
    prepared = None
    if state is not None:
        marker = prepared_status(directories(environment)[0])
        prepared = {_READY: True, _PENDING: False}.get(marker.status)
    facts = ReadinessFacts(
        setup_offered=_setup_offered(ctx),
        prepared=prepared,
        dms_reachable=reachable,
        version_confirmed=_version_confirmed(ctx),
        adapter_selected=not isinstance(ctx.services.adapter, IncompatibleDmsAdapter),
    )
    return with_activation(ctx, facts)


def with_activation(ctx: WebContext, facts: ReadinessFacts) -> ReadinessFacts:
    """Fold in the stored activation outcome: a failed start is a failed fact; a verified one adds only what the current
    observation cannot show, and never turns reachability or the version lock into a pass."""
    service = ctx.services.activation
    if service is None:
        return facts
    try:
        status = service.status(ctx.principal)
    except PermissionDeniedError, ActivationError:
        return facts
    state = status.state
    if state is ActivationState.NOT_ACTIVATED:
        return facts
    facts = replace(facts, setup_offered=False, activation=state.value)
    if state is ActivationState.FAILED:
        return replace(facts, dms_reachable=False, prepared=False)
    if state is ActivationState.VERIFIED:
        passed = {check.name.value for check in status.checks if check.result is CheckResult.PASSED}
        dns, detail = dns_fact(ctx, status.mail_domain, status.hostname)
        return replace(
            facts,
            postmaster_configured=True if "postmaster" in passed else None,
            tls_trusted=status.tls_trusted,
            dns_configured=dns,
            dns_detail=detail,
        )
    return facts


def dns_fact(ctx: WebContext, domain: str | None, hostname: str | None) -> tuple[bool | None, str]:
    """The cached DNS verdict of the mail domain; without one a background lookup starts and the fact stays unknown."""
    if not domain or not hostname or ctx.simulated:
        return None, ""
    name = domain.lower()
    cached = DNS_CACHE.get(name)
    if cached is None:
        if ctx.access.operate:
            DNS_REFRESHER.request(name, lambda: dns_lookup(ctx, name, hostname))
        return None, "not looked up yet; run the DNS check on the Domains page"
    return dns_verdict(cached, hostname)


def dns_lookup(ctx: WebContext, domain: str, hostname: str) -> DnsReport:
    """Runs in the refresh thread: MX must name the mail host; the DKIM selector comes from DMS."""
    view, _ = read_view(lambda: ctx.services.views.dkim_status(ctx.actor, domain))
    selector = None if view is None else view.data.selector
    return ctx.services.diagnostics.check_dns(
        ctx.actor,
        domain,
        DnsExpectations(mx_hosts=(hostname,), dkim_selector=selector, dkim_record=_staged_dkim(ctx, domain, selector)),
    )


def _staged_dkim(ctx: WebContext, domain: str, selector: str | None) -> str | None:
    """The public record of the key staged for this selector, the only thing a published key may be compared with."""
    root = ctx.services.dkim_managed_dir
    if root is None or not selector:
        return None
    try:
        staged = staged_record(root, domain, selector)
    except DkimKeyError:
        return None
    return None if staged is None else staged.record_value


def readiness_view(ctx: WebContext) -> Readiness | None:
    return assess(collect_facts(ctx)) if ctx.access.view else None


def starting_point_reason(ctx: WebContext) -> str:
    """Why the starting point is missing: the stored refusal of the setup, else the default text."""
    service = ctx.services.activation
    if service is None:
        return STARTING_POINT_DEFAULT
    try:
        refusal = service.starting_point_refusal(ctx.principal)
    except PermissionDeniedError, ActivationError:
        return STARTING_POINT_DEFAULT
    return STARTING_POINT_REASONS.get(refusal or "", STARTING_POINT_DEFAULT)
