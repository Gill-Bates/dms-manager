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

import hashlib
import ipaddress
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlencode

from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app import __build__, __version__
from app.api.v1.deps import ServicesDep, client_ip
from app.api.v1.errors import BROWSER_HOME_URL
from app.audit.service import PERMISSION_AUDIT_VIEW
from app.auth.cookies import SESSION_COOKIE
from app.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from app.auth.roles import PERMISSION_API_KEYS, PERMISSION_OPERATIONAL_ACTION, PERMISSION_SETTINGS, PERMISSION_USERS
from app.auth.service import AuthError, Principal
from app.container import Services
from app.services.backup import BackupError
from app.services.diagnostics import DiagnosticsError
from app.services.dms_views import (
    CapabilityStatus,
    DmsUnavailableError,
    NotSupportedError,
    ResourceUnreadableError,
    ServiceRuntime,
    ServiceRuntimeRow,
)
from app.services.drift import PERMISSION_DECIDE
from app.services.ports import Actor, PermissionDeniedError
from app.services.read_state import REFRESH_LIMIT, ReadState, exhausted
from app.services.readiness import ConnectionState, DmsConnection
from app.services.staging import (
    DMS_NOT_CONNECTED,
    PERMISSION_APPLY,
    PERMISSION_STAGE,
    PERMISSION_VIEW,
    STATUS_IN_REVIEW,
    STATUS_STAGED,
    ChangeItemView,
    ChangeSetView,
    StagingError,
)
from app.settings.registry import KEY_DOMAIN_EXISTS, template_value
from app.web.change_text import group_changes
from app.web.locale_format import local_number, local_time
from app.web.text import ERROR_TEXT, audit_action, audit_result, display_text, error_text, version_lock_text

TEMPLATES = Jinja2Templates(directory=Path(__file__).resolve().parent.parent / "templates")
TEMPLATES.env.filters["ui_text"] = display_text
TEMPLATES.env.globals["audit_action"] = audit_action
TEMPLATES.env.globals["MIN_PASSWORD_LENGTH"] = MIN_PASSWORD_LENGTH
TEMPLATES.env.globals["MAX_PASSWORD_LENGTH"] = MAX_PASSWORD_LENGTH
TEMPLATES.env.globals["audit_result"] = audit_result


def connection_refresh(request: Request, connection: DmsConnection) -> dict[str, Any] | None:
    """The URL and attempt of a bounded refresh while the connection is PENDING on a GET, else None."""
    if connection.state is not ConnectionState.PENDING or request.method != "GET":
        return None
    raw = request.query_params.get("pending", "0")
    attempt = min(int(raw), REFRESH_LIMIT) if raw.isdecimal() else 0
    if exhausted(attempt):
        return None
    query = urlencode([(key, value) for key, value in request.query_params.multi_items() if key != "pending"])
    return {"url": request.url.path + (f"?{query}" if query else ""), "attempt": attempt}


TEMPLATES.env.globals["connection_refresh"] = connection_refresh
TEMPLATES.env.filters["ui_error"] = error_text
TEMPLATES.env.filters["local_time"] = local_time
TEMPLATES.env.filters["local_number"] = local_number


def _is_ip_literal(value: object) -> bool:
    try:
        ipaddress.ip_address(str(value))
    except ValueError:
        return False
    return True


TEMPLATES.env.tests["ip_literal"] = _is_ip_literal
HOME_URL = BROWSER_HOME_URL
LOGIN_URL = "/ui/login"
REQUIRED_CHANGE_URL = "/ui/change-password"
FRAGMENT_HEADER = "X-UI-Fragment"
PENDING_TRIGGER = "pending-changed"
TOAST_TRIGGER = "dms-toast"
OPEN_STATUSES = (STATUS_STAGED, STATUS_IN_REVIEW)
CHANGES_URL = "/ui/changes"
# The body limit alone does not bound the number of form fields.
MAX_FORM_FIELDS = 500
_REASON_NO_PERMISSION = ERROR_TEXT["permission_denied"]

NAVIGATION: tuple[tuple[str, str, str, str, str, bool], ...] = (
    # key, heading, label, href, icon, sub
    ("dashboard", "Overview", "Dashboard", "/ui/dashboard", "dashboard", False),
    ("setup", "", "Setup", "/ui/setup", "rocket_launch", False),
    ("domains", "Management", "Domains", "/ui/domains", "language", False),
    ("mailboxes", "", "Mailboxes", "/ui/mailboxes", "mail", False),
    ("aliases", "", "Aliases", "/ui/aliases", "alt_route", False),
    ("antispam", "", "Anti-Spam", "/ui/antispam", "shield", False),
    ("queue", "", "Mail queue", "/ui/queue", "outbox", False),
    ("logs", "", "Logs", "/ui/logs", "receipt_long", False),
    ("changes", "", "Changes", "/ui/changes", "layers", False),
    ("system", "System", "System", "/ui/system", "monitor_heart", False),
    ("services", "", "Services (Preview)", "/ui/system?tab=services", "dns", True),
    ("mail-server", "", "Mail server", "/ui/system/mail-server", "tune", True),
    ("administration", "", "Administration", "/ui/administration", "admin_panel_settings", False),
    ("about", "", "About", "/ui/about", "info", False),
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
    field_error: bool = False
    field: str = ""

    @property
    def status(self) -> int:
        return HTTPStatus.OK if self.kind in {"success", "info", "warning"} else HTTPStatus.UNPROCESSABLE_ENTITY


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


def pending_count(ctx: WebContext) -> int | None:
    """The number of open changes of every administrator, as the topbar counter shows it (None without view rights)."""
    if not ctx.access.view:
        return None
    open_sets = ctx.services.staging.list_change_sets(ctx.actor, OPEN_STATUSES)
    return sum(len(group_changes(change_set.items)) for change_set in open_sets)


def _visible(key: str, access: Access) -> bool:
    if key == "administration":
        return access.users or access.api_keys or access.settings or access.audit
    if key in {"system", "services", "mail-server"}:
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
        "app_version": __version__,
        "build_hash": __build__,
        "copyright_year": datetime.now(UTC).year,
        **context,
    }
    return TEMPLATES.TemplateResponse(ctx.request, template, merged, status_code=status_code, headers=headers)


def _prompt_session(principal: Principal) -> str:
    """A one-way marker of the sign-in, so the browser can tell a new session from the one that dismissed the prompt."""
    return hashlib.sha256(b"setup-prompt:" + (principal.session_id or "").encode()).hexdigest()[:16]


def page(
    ctx: WebContext,
    template: str,
    *,
    title: str,
    active: str,
    partials: dict[str, str] | None = None,
    **context: Any,
) -> HTMLResponse:
    """A complete page in the layout shell; an HTMX request for the same URL gets the body fragment only.

    ``partials`` maps an HTMX target id to a template, so a region swap gets just that region.
    """
    onboarding = ctx.services.onboarding
    setup_offered = onboarding is not None and onboarding.may_run(ctx.principal)
    values = {
        "page_title": title,
        "navigation_items": navigation(active, ctx.access, setup_offered=setup_offered),
        "user": {"name": ctx.principal.name, "role": ctx.principal.role.value},
        "theme": ctx.services.theme_preferences.get(ctx.principal.user_id).value,
        "pending_count": pending_count(ctx),
        "setup_offered": setup_offered,
        "setup_prompt": setup_offered and active != "setup",
        "setup_prompt_session": _prompt_session(ctx.principal),
        **context,
        "body_template": template,
    }
    if ctx.request.headers.get("HX-Request") and ctx.request.headers.get("HX-Target") == "view-body":
        return render(ctx, template, values)
    if partials and ctx.request.headers.get("HX-Request") and ctx.request.headers.get("HX-Target") in partials:
        return render(ctx, partials[ctx.request.headers["HX-Target"]], values)
    return render(ctx, "web/page.html", values)


def fragment(
    ctx: WebContext,
    template: str,
    notice: Notice | None = None,
    *,
    stage_changed: bool = False,
    toast: bool = False,
    **context: Any,
) -> HTMLResponse:
    """A body fragment for an HTMX action; a refused action is a 4xx that the page script still swaps in.

    With ``toast`` the notice is sent only as a ``dms-toast`` event and not rendered inline, so it never
    appears twice; the status code still follows the notice.
    """
    headers = {FRAGMENT_HEADER: "1"}
    triggers: dict[str, object] = {}
    if stage_changed:
        triggers[PENDING_TRIGGER] = True
    status = notice.status if notice else HTTPStatus.OK
    if toast and notice is not None:
        triggers[TOAST_TRIGGER] = {"kind": notice.kind, "title": notice.title, "text": notice.text}
        notice = None
    if TOAST_TRIGGER in triggers:
        headers["HX-Trigger"] = json.dumps(triggers)
    elif triggers:
        headers["HX-Trigger"] = PENDING_TRIGGER
    return render(ctx, template, {"notice": notice, **context}, status_code=status, headers=headers)


@dataclass(frozen=True)
class Problem:
    """Why a view has no data: no proven integration path, or DMS not reachable."""

    state: str
    reason: str
    status: CapabilityStatus | None


def _missing_connection(connection: Callable[[], DmsConnection] | None) -> DmsConnection | None:
    """The signal when the DMS is not connected; checked before a refusal is called a capability gap."""
    if connection is None:
        return None
    signal = connection()
    return None if signal.connected else signal


def read_view[T](
    call: Callable[[], T], connection: Callable[[], DmsConnection] | None = None
) -> tuple[T | None, Problem | None]:
    """The data of a read through the Service_Layer or the reason it is not available (Requirement 47.8).

    ``connection`` is the DMS connection signal; without a connection a refusal is never "unsupported".
    """
    try:
        return call(), None
    except NotSupportedError as error:
        missing = _missing_connection(connection)
        if missing is not None:
            return None, Problem(missing.badge, missing.reason, None)
        return None, Problem("unsupported", str(display_text(error.reason)), error.status)
    except ResourceUnreadableError as error:
        return None, Problem("unavailable", error.message, error.status)
    except DmsUnavailableError as error:
        locked = version_lock_text(error.code, error.detail)
        state = ReadState.PENDING.badge_key if error.pending else "unavailable"
        return None, Problem(state, locked or error.message or error.code, None)
    except PermissionDeniedError:
        return None, Problem("unavailable", _REASON_NO_PERMISSION, None)


def service_runtime_row(ctx: Ctx, service: str) -> ServiceRuntimeRow | None:
    """The observed state of one service; None without a connection or the permission to read it."""
    if not (ctx.access.view and ctx.services.dms_connection().connected):
        return None
    runtime, problem = read_view(lambda: ctx.services.views.service_runtime(ctx.actor), ctx.services.dms_connection)
    if runtime is None:
        runtime = ServiceRuntime({}, None if problem is None else problem.reason)
    return runtime.row(service)


def connected_read_error(problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is the page's *Unknown*, never *Unavailable* (DMS-STATUS-002)."""
    if problem is None or problem.state != "unavailable":
        return problem
    return Problem("unknown", problem.reason, problem.status)


# Refusals caused by a submitted value stay at the form; every other action result is a toast (DMS-TOAST-001).
_FIELD_ERROR_CODES = frozenset(
    {
        "password_policy",
        "invalid_value",
        "invalid_address",
        "domain_not_managed",
        "duplicate_address",
        "alias_loop",
        "regex_invalid",
    }
)


# The control a refusal belongs to when the code alone names it; otherwise the view's default field applies.
_FIELD_OF_CODE = {"password_policy": "password"}


class FieldError(ValueError):
    """A refused submitted value; ``field`` is the name of the form control that holds it."""

    def __init__(self, message: str, field: str) -> None:
        super().__init__(message)
        self.field = field


def _refusal_notice(error: NotSupportedError, connection: Callable[[], DmsConnection] | None) -> Notice:
    missing = _missing_connection(connection)
    if missing is not None:
        return Notice("error", missing.title, missing.reason)
    return Notice("error", "Not supported", f"not supported: {error.reason}")


_NOTHING_STAGED = "Nothing was staged."


def attempt(
    action: Callable[[], str],
    title: str,
    field: str = "",
    connection: Callable[[], DmsConnection] | None = None,
) -> Notice:
    """Run a Service_Layer action; the notice names the result or the reason it was refused.

    ``field`` is the control a value refusal belongs to when nothing more specific is known. Given the DMS
    connection signal, a refusal without a connection is that signal's notice, never "Not supported".
    """
    try:
        return Notice("success", title, action())
    except PermissionDeniedError:
        return Notice("error", "Not authorized", _REASON_NO_PERMISSION)
    except (StagingError, DiagnosticsError, BackupError, AuthError) as error:
        code = getattr(error, "code", None)
        # The Readiness reason is the specific answer; the generic code text would hide it.
        if code == DMS_NOT_CONNECTED and isinstance(error, StagingError):
            text = f"{error.message} {_NOTHING_STAGED}"
        else:
            text = error_text(error)
        return Notice("error", "Rejected", text, code in _FIELD_ERROR_CODES, _FIELD_OF_CODE.get(code, field))
    except NotSupportedError as error:
        return _refusal_notice(error, connection)
    except DmsUnavailableError as error:
        title = "Unavailable" if isinstance(error, ResourceUnreadableError) else "DMS unavailable"
        return Notice("error", title, error.message or error.code)
    except ValueError as error:
        return Notice("error", "Invalid input", str(error), True, getattr(error, "field", field))


def as_toast(notice: Notice) -> bool:
    return not notice.field_error


def open_items(ctx: WebContext) -> dict[str, ChangeItemView]:
    """The staged changes of every open Change_Set by Logical_Key; shown as staged next to the objects."""
    if not ctx.access.view:
        return {}
    found: dict[str, ChangeItemView] = {}
    # Conflicting changes are shown on the Changes page; here the viewer's own change wins, else the oldest set.
    sets = ctx.services.staging.list_change_sets(ctx.actor, OPEN_STATUSES)
    for change_set in sorted(sets, key=lambda c: (c.creator == ctx.actor.name, -c.id)):
        for item in change_set.items:
            found[item.logical_key] = item
    return found


def draft(ctx: WebContext) -> ChangeSetView:
    """The own change set that is still editable, or a new one: the administrator's cart.

    A set that is in review is editable too: staging into it returns it to "staged", so a review never forks a
    second cart.
    """
    staging = ctx.services.staging
    own = [c for c in staging.list_change_sets(ctx.actor, OPEN_STATUSES) if c.creator == ctx.actor.name]
    return max(own, key=lambda change_set: change_set.id) if own else staging.create_change_set(ctx.actor)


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


def domain_options(ctx: WebContext) -> tuple[list[str], str | None]:
    """The managed and newly staged domains without those staged for removal, or why none can be read."""
    view, problem = read_view(lambda: ctx.services.views.domains(ctx.actor), ctx.services.dms_connection)
    if view is None:
        return [], None if problem is None else problem.reason
    names = {item.name for item in view.data}
    for key, item in open_items(ctx).items():
        name = template_value(KEY_DOMAIN_EXISTS, key)
        if name is not None:
            if item.new_value is True:
                names.add(name)
            else:
                names.discard(name)
    return sorted(names), None
