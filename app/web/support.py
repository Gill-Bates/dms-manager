#!/usr/bin/env python3
#
# app/web/support.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Shared parts of the Web_GUI views: session identity, permissions, page rendering and staging helpers.

The views call the same Service_Layer functions as the Management_API and hold no business rule of their own
(Requirement 8.2, 32.11). A refused action is answered as a fragment that carries the notice.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs

from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app import __build__, __version__
from app.api.v1.deps import ServicesDep, client_ip
from app.audit.service import PERMISSION_AUDIT_VIEW
from app.auth.cookies import SESSION_COOKIE
from app.auth.roles import PERMISSION_API_KEYS, PERMISSION_OPERATIONAL_ACTION, PERMISSION_SETTINGS, PERMISSION_USERS
from app.auth.service import AuthError, Principal
from app.container import Services
from app.provisioning.legacy import detect_legacy_state
from app.services.backup import BackupError
from app.services.diagnostics import DiagnosticsError
from app.services.dms_views import CapabilityStatus, DmsUnavailableError, NotSupportedError
from app.services.drift import PERMISSION_DECIDE
from app.services.ports import Actor, PermissionDeniedError
from app.services.readiness import STATE_LABELS, change_set_state
from app.services.staging import (
    PERMISSION_APPLY,
    PERMISSION_STAGE,
    PERMISSION_VIEW,
    STATUS_AWAITING_EXTERNAL,
    STATUS_IN_REVIEW,
    STATUS_STAGED,
    ChangeItemView,
    ChangeSetView,
    StagingError,
)
from app.web.change_text import describe_change
from app.web.locale_format import local_number, local_time
from app.web.text import ERROR_TEXT, display_text, error_text

TEMPLATES = Jinja2Templates(directory=Path(__file__).resolve().parent.parent / "templates")
TEMPLATES.env.filters["ui_text"] = display_text
TEMPLATES.env.filters["ui_error"] = error_text
TEMPLATES.env.filters["local_time"] = local_time
TEMPLATES.env.filters["local_number"] = local_number
HOME_URL = "/ui/dashboard"
LOGIN_URL = "/ui/login"
REQUIRED_CHANGE_URL = "/ui/change-password"
FRAGMENT_HEADER = "X-UI-Fragment"
PENDING_TRIGGER = "pending-changed"
OPEN_STATUSES = (STATUS_STAGED, STATUS_IN_REVIEW)
CHANGES_URL = "/ui/changes"
PENDING_MENU_LIMIT = 5
# The largest form (the dashboard arrangement) submits about 40 fields; the body limit alone does not bound the count.
MAX_FORM_FIELDS = 500
_REASON_NO_PERMISSION = ERROR_TEXT["permission_denied"]

NAVIGATION: tuple[tuple[str, str, str, str, str, bool], ...] = (
    # key, heading, label, href, icon, sub
    ("dashboard", "Overview", "Dashboard", "/ui/dashboard", "dashboard", False),
    ("setup", "", "Setup", "/ui/setup", "rocket_launch", False),
    ("domains", "Management", "Domains", "/ui/domains", "language", False),
    ("mailboxes", "", "Mailboxes", "/ui/mailboxes", "mail", False),
    ("aliases", "", "Aliases", "/ui/aliases", "alt_route", False),
    ("antispam", "", "Antispam", "/ui/antispam", "shield", False),
    ("queue", "", "Mail queue", "/ui/queue", "outbox", False),
    ("logs", "", "Logs", "/ui/logs", "receipt_long", False),
    ("changes", "Changes", "Configuration Review", "/ui/changes", "rule", False),
    ("apply", "", "Apply Status", "/ui/apply-status", "published_with_changes", False),
    ("drift", "", "Configuration Drift", "/ui/drift", "compare_arrows", False),
    ("system", "System", "System", "/ui/system", "monitor_heart", False),
    ("services", "", "Services (Preview)", "/ui/system/services", "dns", True),
    ("administration", "", "Administration", "/ui/administration", "admin_panel_settings", False),
)


class LoginRequiredError(Exception):
    """The request carries no valid session; the Web_GUI sends the browser to the login page."""


class PasswordChangeRequiredError(Exception):
    """A valid session is limited to changing its initial password or signing out."""


def request_environment(request: Request) -> Mapping[str, str]:
    """The configuration the application was created with; it holds secrets and never enters a template context."""
    return request.app.state.environ


def login_required_handler(request: Request, _error: Exception) -> Response:
    if request.headers.get("HX-Request"):
        return Response(status_code=HTTPStatus.UNAUTHORIZED, headers={"HX-Redirect": LOGIN_URL})
    return RedirectResponse(LOGIN_URL, status_code=HTTPStatus.SEE_OTHER)


def password_change_required_handler(request: Request, _error: Exception) -> Response:
    if request.headers.get("HX-Request"):
        return Response(status_code=HTTPStatus.SEE_OTHER, headers={"HX-Redirect": REQUIRED_CHANGE_URL})
    return RedirectResponse(REQUIRED_CHANGE_URL, status_code=HTTPStatus.SEE_OTHER)


@dataclass(frozen=True)
class Access:
    """What the signed-in role may do; a control without its permission is not rendered."""

    view: bool
    stage: bool
    apply: bool
    decide: bool
    operate: bool
    users: bool
    api_keys: bool
    settings: bool
    audit: bool


@dataclass(frozen=True)
class WebContext:
    request: Request
    services: Services
    principal: Principal
    access: Access

    @property
    def actor(self) -> Actor:
        return self.principal.actor

    @property
    def simulated(self) -> bool:
        return bool(self.services.adapter.simulated)


@dataclass(frozen=True)
class Notice:
    kind: str
    title: str
    text: str

    @property
    def status(self) -> int:
        return HTTPStatus.OK if self.kind in {"success", "info"} else HTTPStatus.UNPROCESSABLE_ENTITY


def _access(services: Services, principal: Principal) -> Access:
    held = services.auth.permissions_of(principal.role)
    return Access(
        view=PERMISSION_VIEW in held,
        stage=PERMISSION_STAGE in held,
        apply=PERMISSION_APPLY in held,
        decide=PERMISSION_DECIDE in held,
        operate=PERMISSION_OPERATIONAL_ACTION in held,
        users=PERMISSION_USERS in held,
        api_keys=PERMISSION_API_KEYS in held,
        settings=PERMISSION_SETTINGS in held,
        audit=PERMISSION_AUDIT_VIEW in held,
    )


def web_context(request: Request, services: ServicesDep) -> WebContext:
    token = request.cookies.get(SESSION_COOKIE)
    principal = services.auth.authenticate_session(token, source_ip=client_ip(request))
    if principal is None:
        raise LoginRequiredError
    if principal.must_change_password and request.url.path not in {REQUIRED_CHANGE_URL, "/ui/logout"}:
        raise PasswordChangeRequiredError
    return WebContext(request, services, principal, _access(services, principal))


Ctx = Annotated[WebContext, Depends(web_context)]


async def form_values(request: Request) -> dict[str, list[str]]:
    """The fields of a form-urlencoded body; HTMX sends this encoding and the middleware bounds its size."""
    body = (await request.body()).decode("utf-8", errors="replace")
    try:
        return parse_qs(body, keep_blank_values=True, max_num_fields=MAX_FORM_FIELDS)
    except ValueError as error:
        raise HTTPException(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "the form has too many fields") from error


FormValues = Annotated[dict[str, list[str]], Depends(form_values)]


def raw_value(values: dict[str, list[str]], name: str) -> str:
    """The last submitted value as typed; passwords must not be stripped."""
    return values.get(name, [""])[-1]


def first(values: dict[str, list[str]], name: str) -> str:
    return raw_value(values, name).strip()


def pending_state(status: str) -> tuple[str, str]:
    """The configuration state key and label a Change_Set status proves."""
    state = change_set_state(status)
    return state.value, STATE_LABELS[state]


def pending_summary(ctx: WebContext) -> dict[str, Any] | None:
    """The open Change_Sets of the Staging_Area as the Pending-Changes indicator (Requirement 32.13)."""
    if not ctx.access.view:
        return None
    open_sets = ctx.services.staging.list_change_sets(ctx.actor, (*OPEN_STATUSES, STATUS_AWAITING_EXTERNAL))
    groups = [
        {
            "id": change_set.id,
            "awaiting": change_set.status == STATUS_AWAITING_EXTERNAL,
            "state": pending_state(change_set.status),
            "url": f"/ui/changes/{change_set.id}/apply"
            if change_set.status == STATUS_AWAITING_EXTERNAL
            else f"/ui/changes/{change_set.id}",
            "changes": [describe_change(item.logical_key, item.old_value, item.new_value) for item in change_set.items],
        }
        for change_set in open_sets
        if change_set.items
    ]
    count = sum(len(group["changes"]) for group in groups)
    if not count:
        return None
    budget = PENDING_MENU_LIMIT
    for group in groups:
        group["changes"] = group["changes"][:budget]
        budget -= len(group["changes"])
    single = groups[0] if len(groups) == 1 else None
    return {
        "count": count,
        "multiple": single is None,
        "groups": [group for group in groups if group["changes"]],
        "more": count - PENDING_MENU_LIMIT if count > PENDING_MENU_LIMIT else 0,
        "review_url": single["url"] if single else CHANGES_URL,
        "review_label": "View apply status" if single and single["awaiting"] else "Review changes",
        "all_url": CHANGES_URL,
    }


def _visible(key: str, access: Access) -> bool:
    if key == "administration":
        return access.users or access.api_keys or access.settings or access.audit
    if key in {"system", "services"}:
        return access.view
    return True


def navigation(active: str, access: Access | None = None, *, setup_offered: bool = False) -> list[dict[str, Any]]:
    """The sidebar entries; a heading is rendered only above the first entry the role may see."""
    items: list[dict[str, Any]] = []
    pending_heading = ""
    for key, heading, label, href, icon, sub in NAVIGATION:
        if heading:
            pending_heading = heading
        if key == "setup" and not setup_offered:
            continue
        if access is not None and not _visible(key, access):
            continue
        shown = pending_heading
        pending_heading = ""
        items.append(
            {"heading": shown, "label": label, "href": href, "icon": icon, "sub": sub, "current": key == active}
        )
    return items


def render(
    ctx: WebContext,
    template: str,
    context: dict[str, Any],
    *,
    status_code: int = HTTPStatus.OK,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    merged = {
        "access": ctx.access,
        "simulated": ctx.simulated,
        "actual_as_of": ctx.services.snapshot.read_at,
        "app_version": __version__,
        "build_hash": __build__,
        "copyright_year": datetime.now(UTC).year,
        **context,
    }
    return TEMPLATES.TemplateResponse(ctx.request, template, merged, status_code=status_code, headers=headers)


def page(ctx: WebContext, template: str, *, title: str, active: str, **context: Any) -> HTMLResponse:
    """A complete page in the layout shell; an HTMX request for the same URL gets the body fragment only."""
    onboarding = ctx.services.onboarding
    setup_offered = onboarding is not None and onboarding.may_run(ctx.principal)
    values = {
        "page_title": title,
        "navigation_items": navigation(active, ctx.access, setup_offered=setup_offered),
        "user": {"name": ctx.principal.name, "role": ctx.principal.role.value},
        "theme": ctx.services.theme_preferences.get(ctx.principal.user_id).value,
        "pending": pending_summary(ctx),
        "setup_offered": setup_offered,
        "setup_prompt": setup_offered and active != "setup",
        "legacy_findings": detect_legacy_state(request_environment(ctx.request)),
        "body_template": template,
        **context,
    }
    if ctx.request.headers.get("HX-Request") and ctx.request.headers.get("HX-Target") == "view-body":
        return render(ctx, template, values)
    return render(ctx, "web/page.html", values)


def fragment(
    ctx: WebContext, template: str, notice: Notice | None = None, *, stage_changed: bool = False, **context: Any
) -> HTMLResponse:
    """A body fragment for an HTMX action; a refused action is a 4xx that the page script still swaps in."""
    headers = {FRAGMENT_HEADER: "1"}
    if stage_changed:
        headers["HX-Trigger"] = PENDING_TRIGGER
    status = notice.status if notice else HTTPStatus.OK
    return render(ctx, template, {"notice": notice, **context}, status_code=status, headers=headers)


@dataclass(frozen=True)
class Problem:
    """Why a view has no data: no proven integration path, or DMS not reachable."""

    state: str
    reason: str
    status: CapabilityStatus | None


def read_view[T](call: Callable[[], T]) -> tuple[T | None, Problem | None]:
    """The data of a read through the Service_Layer or the reason it is not available (Requirement 47.8)."""
    try:
        return call(), None
    except NotSupportedError as error:
        return None, Problem("unsupported", str(display_text(error.reason)), error.status)
    except DmsUnavailableError as error:
        return None, Problem("unavailable", error.message or error.code, None)
    except PermissionDeniedError:
        return None, Problem("unavailable", _REASON_NO_PERMISSION, None)


def attempt(action: Callable[[], str], title: str) -> Notice:
    """Run a Service_Layer action; the notice names the result or the reason it was refused."""
    try:
        return Notice("success", title, action())
    except PermissionDeniedError:
        return Notice("error", "Not authorized", _REASON_NO_PERMISSION)
    except (StagingError, DiagnosticsError, BackupError, AuthError) as error:
        return Notice("error", "Rejected", error_text(error))
    except NotSupportedError as error:
        return Notice("error", "Not supported", f"not supported: {error.reason}")
    except DmsUnavailableError as error:
        return Notice("error", "DMS unavailable", error.message or error.code)
    except ValueError as error:
        return Notice("error", "Invalid input", str(error))


def open_items(ctx: WebContext) -> dict[str, ChangeItemView]:
    """The staged changes of every open Change_Set by Logical_Key; shown as staged next to the objects."""
    if not ctx.access.view:
        return {}
    found: dict[str, ChangeItemView] = {}
    for change_set in ctx.services.staging.list_change_sets(ctx.actor, OPEN_STATUSES):
        for item in change_set.items:
            found[item.logical_key] = item
    return found


def draft(ctx: WebContext) -> ChangeSetView:
    """The own Change_Set that is still being staged, or a new one."""
    staging = ctx.services.staging
    own = [c for c in staging.list_change_sets(ctx.actor, (STATUS_STAGED,)) if c.creator == ctx.actor.name]
    return own[-1] if own else staging.create_change_set(ctx.actor)


def stage_value(ctx: WebContext, key: str, value: object) -> ChangeItemView:
    """Stage the change of one Logical_Key in the draft; a key that is already staged is edited."""
    change_set = draft(ctx)
    existing = next((item for item in change_set.items if item.logical_key == key), None)
    staging = ctx.services.staging
    if existing is not None:
        return staging.edit_change(ctx.actor, change_set.id, existing.id, value)
    return staging.stage_change(ctx.actor, change_set.id, key, value)


def stage_secret(ctx: WebContext, address: str, password: str) -> ChangeItemView:
    return ctx.services.staging.stage_password(ctx.actor, draft(ctx).id, address, password)
