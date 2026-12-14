#!/usr/bin/env python3
#
# app/api/v1/errors.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""One error format for the whole Management_API (Requirements 9.4, 9.5, 23.5, design E.1).

Every error answers ``code``, ``message``, ``correlation_id`` and, where it helps, ``details``. The
service layer's own errors keep their stable codes; this module only decides the HTTP status.
"""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import RedirectResponse, Response

from app.adapters.base import ExecutionNotPermittedError
from app.adapters.contract import ParameterError
from app.apply.model import ApplyError
from app.audit.service import AuditQueryError
from app.auth.service import AuthError, AuthErrorCode
from app.middleware.responses import error_response
from app.middleware.route_limit import RouteRateLimitedError
from app.services.backup import BackupError
from app.services.dashboard_layout import LayoutInvalidError
from app.services.diagnostics import DiagnosticsError
from app.services.dms_views import DmsUnavailableError, NotSupportedError
from app.services.drift import DriftError
from app.services.export_import import TransferError
from app.services.metrics import UnknownMetricError, UnsupportedRangeError
from app.services.ports import AuditWriteError, PermissionDeniedError
from app.services.staging import StagingError

SIMULATED_HEADER = "X-DMS-Simulated"
BROWSER_HOME_URL = "/ui/dashboard"
_VALIDATION_FIELDS = ("loc", "msg", "type")

_CONFLICT_CODES = frozenset(
    {
        "status_conflict",
        "already_staged",
        "invalid_transition",
        "transition_reserved",
        "apply_busy",
        "apply_running",
        "confirmation_void",
        "already_initialized",
        "not_initialized",
        "nothing_to_restore",
        "actual_incomplete",
        "no_drift",
        "duplicate_address",
        "domain_has_dependents",
        "alias_loop",
        "stale_base_revision",
        "overlapping_key",
        "shared_dependency",
        "unresolved_conflicts",
    }
)
_NOT_FOUND_CODES = frozenset({"change_set_not_found", "item_not_found", "snapshot_not_found", "backup_not_found"})
_UNAVAILABLE_CODES = frozenset(
    {
        "inventory_unavailable",
        "dms_not_connected",
        "shutting_down",
        "management_backup_unavailable",
        "backup_unavailable",
    }
)
_AUTH_STATUS = {
    AuthErrorCode.INVALID_CREDENTIALS: HTTPStatus.UNAUTHORIZED,
    AuthErrorCode.LOCKED: HTTPStatus.TOO_MANY_REQUESTS,
    AuthErrorCode.REAUTH_REQUIRED: HTTPStatus.FORBIDDEN,
    AuthErrorCode.REAUTH_FAILED: HTTPStatus.FORBIDDEN,
    AuthErrorCode.REAUTH_UNAVAILABLE: HTTPStatus.FORBIDDEN,
    AuthErrorCode.LAST_ADMINISTRATOR: HTTPStatus.CONFLICT,
    AuthErrorCode.INVALID_INPUT: HTTPStatus.UNPROCESSABLE_ENTITY,
    AuthErrorCode.NOT_FOUND: HTTPStatus.NOT_FOUND,
    AuthErrorCode.CONFLICT: HTTPStatus.CONFLICT,
    AuthErrorCode.SETUP_DONE: HTTPStatus.CONFLICT,
}
_REASON_BY_STATUS = {
    HTTPStatus.UNAUTHORIZED: "unauthenticated",
    HTTPStatus.FORBIDDEN: "forbidden",
    HTTPStatus.NOT_FOUND: "not_found",
    HTTPStatus.METHOD_NOT_ALLOWED: "method_not_allowed",
}


class ErrorBody(BaseModel):
    """The unified error body; it is the documented response of every error status."""

    code: str
    message: str
    correlation_id: str
    details: dict[str, Any] | None = None


class ApiError(Exception):
    """An error the route raises itself."""

    def __init__(self, status: HTTPStatus, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def status_for_code(code: str, default: HTTPStatus) -> HTTPStatus:
    if code == "upload_too_large":
        return HTTPStatus.CONTENT_TOO_LARGE
    if code in _CONFLICT_CODES:
        return HTTPStatus.CONFLICT
    if code in _NOT_FOUND_CODES:
        return HTTPStatus.NOT_FOUND
    if code in _UNAVAILABLE_CODES:
        return HTTPStatus.SERVICE_UNAVAILABLE
    return default


def _respond(
    request: Request, status: HTTPStatus, code: str, message: str, details: dict[str, Any] | None = None
) -> Response:
    headers = {SIMULATED_HEADER: "true"} if getattr(request.state, "dms_simulated", False) else None
    return error_response(status, code, message, headers, details)


def _validation(request: Request, error: RequestValidationError) -> Response:
    # The offending input is left out on purpose: it may be a password.
    items = [
        {key: str(item.get(key, "")) if key != "loc" else list(item["loc"]) for key in _VALIDATION_FIELDS}
        for item in error.errors()
    ]
    return _respond(
        request,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        "validation_error",
        "The request violates the schema.",
        {"errors": items},
    )


def _is_page_navigation(request: Request) -> bool:
    """A browser opening an address; API clients, fragments and assets keep the JSON error."""
    path = request.url.path
    return (
        request.method in ("GET", "HEAD")
        and not path.startswith(("/api/", "/static/"))
        and not request.headers.get("HX-Request")
        and "text/html" in request.headers.get("accept", "")
    )


def _http(request: Request, error: StarletteHTTPException) -> Response:
    status = HTTPStatus(error.status_code)
    # The dashboard sends a visitor without a valid session on to the login page.
    if status == HTTPStatus.NOT_FOUND and _is_page_navigation(request):
        return RedirectResponse(BROWSER_HOME_URL, status_code=HTTPStatus.SEE_OTHER)
    code = _REASON_BY_STATUS.get(status, status.name.lower())
    response = _respond(request, status, code, str(error.detail) or status.phrase)
    response.headers.update(error.headers or {})
    return response


def _simple(
    status: HTTPStatus | Callable[[Any], HTTPStatus], code: str | Callable[[Any], str] | None = None
) -> Callable[[Request, Any], Response]:
    def handle(request: Request, error: Any) -> Response:
        resolved = status(error) if callable(status) else status
        resolved_code = code(error) if callable(code) else (code or getattr(error, "code", resolved.name.lower()))
        message = getattr(error, "message", None) or str(error) or resolved.phrase
        return _respond(request, resolved, str(resolved_code), message)

    return handle


def _auth(request: Request, error: AuthError) -> Response:
    response = _respond(request, _AUTH_STATUS[error.code], error.code.value, error.message)
    if error.retry_after is not None:
        response.headers["Retry-After"] = str(max(1, int(error.retry_after.total_seconds())))
    return response


def _rate_limited(request: Request, error: RouteRateLimitedError) -> Response:
    response = _respond(request, error.status, "rate_limited", "too many requests")
    response.headers["Retry-After"] = str(error.retry_after)
    return response


def _permission(request: Request, error: PermissionDeniedError) -> Response:
    return _respond(
        request,
        HTTPStatus.FORBIDDEN,
        "forbidden",
        "The permission is missing; nothing was changed.",
        {"permission": error.permission},
    )


def _not_supported(request: Request, error: NotSupportedError) -> Response:
    details: dict[str, Any] = {"simulated": False}
    if error.status is not None:
        details = {"capability": error.status.model_dump(), "simulated": error.status.simulated}
    response = _respond(request, HTTPStatus.NOT_IMPLEMENTED, "not_supported", f"unsupported: {error.reason}", details)
    if details["simulated"]:
        response.headers[SIMULATED_HEADER] = "true"
    return response


def _coded(request: Request, error: ApplyError | StagingError) -> Response:
    return _respond(
        request,
        status_for_code(error.code, HTTPStatus.UNPROCESSABLE_ENTITY),
        error.code,
        error.message,
        error.detail or None,
    )


def _parameter(request: Request, error: ParameterError) -> Response:
    return _respond(request, HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_parameter", str(error))


def _api(request: Request, error: ApiError) -> Response:
    return _respond(request, error.status, error.code, error.message, error.details)


def _on[E: Exception](app: FastAPI, kind: type[E], handler: Callable[[Request, E], Response]) -> None:
    """Starlette types every handler as taking Exception; the isinstance check gives the handler its own type."""

    def dispatch(request: Request, error: Exception) -> Response:
        if not isinstance(error, kind):
            raise error
        return handler(request, error)

    app.add_exception_handler(kind, dispatch)


def install(app: FastAPI) -> None:
    """Register the handlers; they apply to every route of the application."""
    _on(app, RequestValidationError, _validation)
    _on(app, StarletteHTTPException, _http)
    _on(app, ApiError, _api)
    _on(app, AuthError, _auth)
    _on(app, PermissionDeniedError, _permission)
    _on(app, RouteRateLimitedError, _rate_limited)
    _on(app, ExecutionNotPermittedError, _simple(HTTPStatus.FORBIDDEN, "forbidden"))
    _on(app, NotSupportedError, _not_supported)
    _on(app, ApplyError, _coded)
    _on(app, StagingError, _coded)
    _on(app, DriftError, _simple(lambda error: status_for_code(error.code, HTTPStatus.UNPROCESSABLE_ENTITY)))
    _on(app, BackupError, _simple(lambda error: status_for_code(error.code, HTTPStatus.UNPROCESSABLE_ENTITY)))
    _on(app, DiagnosticsError, _simple(HTTPStatus.UNPROCESSABLE_ENTITY))
    _on(app, TransferError, _simple(HTTPStatus.UNPROCESSABLE_ENTITY))
    _on(app, AuditQueryError, _simple(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_filter"))
    _on(app, LayoutInvalidError, _simple(HTTPStatus.UNPROCESSABLE_ENTITY, "layout_invalid"))
    _on(app, ParameterError, _parameter)
    _on(app, UnknownMetricError, _simple(HTTPStatus.UNPROCESSABLE_ENTITY, "unknown_metric"))
    _on(app, UnsupportedRangeError, _simple(HTTPStatus.UNPROCESSABLE_ENTITY, "unsupported_range"))
    _on(app, DmsUnavailableError, _simple(HTTPStatus.BAD_GATEWAY, lambda error: f"dms_{error.code}"))
    _on(app, AuditWriteError, _simple(HTTPStatus.SERVICE_UNAVAILABLE, "audit_unavailable"))
