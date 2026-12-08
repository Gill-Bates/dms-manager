#!/usr/bin/env python3
#
# app/web/views/mailboxes.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Mailbox view: list, quotas, staging of create, quota, password and removal (Requirement 32.3, 17)."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.services.dashboard import TileView, settle_tile
from app.services.mail_objects import PasswordPolicy
from app.services.quota_tile import (
    LEVEL_UNLIMITED,
    REASON_NO_REASON,
    REASON_NO_SOURCE,
)
from app.services.quota_tile import TILE_ID as QUOTA_TILE_ID
from app.services.read_state import REFRESH_LIMIT, ReadState
from app.services.staging import DMS_NOT_CONNECTED, StagingError
from app.settings.registry import (
    KEY_MAILBOX_CREDENTIAL,
    KEY_MAILBOX_EXISTS,
    KEY_MAILBOX_QUOTA,
    logical_key,
    template_value,
)
from app.web.support import (
    Ctx,
    FieldError,
    FormValues,
    Problem,
    as_toast,
    attempt,
    domain_options,
    first,
    fragment,
    open_items,
    page,
    raw_value,
    read_view,
    stage_secret,
    stage_value,
)

router = APIRouter()
BODY = "web/mailboxes_body.html"
NEW_BODY = "web/mailbox_new_body.html"
QUOTA_FRAGMENT = "web/mailboxes_quota_fragment.html"
LIST_URL = "/ui/mailboxes"
NEW_ASSETS = {
    "page_styles": ["/static/css/mailbox-create.css"],
    "page_scripts": ["/static/js/mailbox-create.js"],
}
MIB = 1024 * 1024


def _read_error(problem: Problem | None) -> Problem | None:
    """With a connected DMS a failed read is this page's *Unknown*, never *Unavailable* (DMS-STATUS-002)."""
    if problem is None or problem.state != "unavailable":
        return problem
    return Problem("unknown", problem.reason, problem.status)


def require_connected(ctx: Ctx) -> None:
    """Refuse a DMS-backed action while the DMS is not connected, with the Readiness reason."""
    signal = ctx.services.dms_connection()
    if not signal.connected:
        raise StagingError(DMS_NOT_CONNECTED, signal.reason, {"state": signal.state.value})


def _quota_tile(ctx: Ctx, attempt: int = 0) -> TileView | None:
    """The quota tile; once the bounded refresh is used up a still pending read shows as unknown, never Analyzing."""
    tiles, _ = read_view(lambda: ctx.services.dashboard.tiles(ctx.actor))
    tile = next((item for item in tiles or () if item.id == QUOTA_TILE_ID), None)
    return None if tile is None else settle_tile(tile, attempt)


def _usage_cells(tile: TileView | None, addresses: list[str]) -> dict[str, dict[str, Any]]:
    """The Storage usage cell per mailbox from the quota snapshot: bytes, still pending, or n/a with its badge word."""
    if tile is None:
        return {address: {"kind": "na", "word": "Unavailable", "reason": REASON_NO_SOURCE} for address in addresses}
    if tile.value is None:
        cell = {"kind": "pending"} if tile.pending else {"kind": "na", "word": "Unavailable", "reason": tile.reason}
        return dict.fromkeys(addresses, cell)
    rows = {row["address"]: row for row in tile.value["rows"]}
    reads = {read.key: read for read in tile.fields}
    cells: dict[str, dict[str, Any]] = {}
    for address in addresses:
        row, read = rows.get(address), reads.get(address)
        if row is not None and row["used_bytes"] is not None:
            cells[address] = {"kind": "bytes", "bytes": row["used_bytes"]}
        elif read is not None and read.state is ReadState.PENDING:
            cells[address] = {"kind": "pending"}
        else:
            word = "Disabled" if row is not None and row["level"] == LEVEL_UNLIMITED else "Unknown"
            reason = read.reason if read is not None and read.reason else REASON_NO_REASON
            cells[address] = {"kind": "na", "word": word, "reason": reason}
    return cells


def _context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    view, problem, quota_tile = None, None, None
    if connection.connected:
        view, problem = read_view(lambda: ctx.services.views.mailboxes(ctx.actor), ctx.services.dms_connection)
        problem = _read_error(problem)
        quota_tile = _quota_tile(ctx)
    staged = open_items(ctx)
    boxes = [] if view is None else sorted(view.data, key=lambda box: box.address)
    usage = _usage_cells(quota_tile, [box.address for box in boxes])
    rows = []
    for box in boxes:
        quota = staged.get(logical_key(KEY_MAILBOX_QUOTA, box.address))
        removal = staged.get(logical_key(KEY_MAILBOX_EXISTS, box.address))
        rows.append(
            {
                "address": box.address,
                "limit_bytes": box.quota.limit_bytes,
                "usage": usage[box.address],
                "removal_staged": removal is not None and removal.new_value is False,
                "quota_staged": None if quota is None else quota.new_value,
                "password_staged": logical_key(KEY_MAILBOX_CREDENTIAL, box.address) in staged,
            }
        )
    known = {box.address for box in boxes}
    created = sorted(
        address
        for key, item in staged.items()
        if connection.connected
        and (address := template_value(KEY_MAILBOX_EXISTS, key)) is not None
        and item.new_value is True
        and address not in known
    )
    return {
        "connection": connection,
        "rows": rows,
        "created": created,
        "problem": problem,
        "status": None if view is None else view.status,
        "quota_tile": quota_tile,
        "min_password": PasswordPolicy.min_length,
    }


def _quota_bytes(text: str) -> int | None:
    if not text:
        return None
    try:
        mebibytes = int(text)
    except ValueError:
        message = "Enter the quota as a whole number of MiB."
        raise FieldError(message, "quota_mib") from None
    if mebibytes < 0:
        message = "The quota cannot be negative."
        raise FieldError(message, "quota_mib")
    return mebibytes * MIB


@router.get("/mailboxes")
def show(ctx: Ctx) -> HTMLResponse:
    return page(ctx, BODY, title="Mailboxes", active="mailboxes", **_context(ctx))


@router.get("/mailboxes/quota-usage")
def quota_usage(ctx: Ctx, pending: Annotated[int, Query(ge=0, le=REFRESH_LIMIT)] = 0) -> HTMLResponse:
    """The Quota monitoring panel as an HTMX fragment for the bounded refresh while a first read is pending."""
    connection = ctx.services.dms_connection()
    tile = _quota_tile(ctx, pending) if connection.connected else None
    if tile is None and connection.connected:
        raise HTTPException(HTTPStatus.NOT_FOUND, "Quota monitoring is not available.")
    return fragment(ctx, QUOTA_FRAGMENT, connection=connection, quota_tile=tile, quota_attempt=pending)


def _answer(ctx: Ctx, work: Callable[[], str], title: str, field: str = "") -> HTMLResponse:
    notice = attempt(work, title, field, ctx.services.dms_connection)
    return fragment(ctx, BODY, notice, stage_changed=notice.kind == "success", toast=as_toast(notice), **_context(ctx))


def _new_context(ctx: Ctx) -> dict[str, Any]:
    connection = ctx.services.dms_connection()
    domains, domain_problem = domain_options(ctx) if connection.connected else ([], None)
    return {
        "connection": connection,
        "domains": domains,
        "domain_problem": domain_problem,
        "min_password": PasswordPolicy.min_length,
    }


@router.get("/mailboxes/new")
def new(ctx: Ctx) -> Response:
    if not ctx.access.stage:
        return RedirectResponse(LIST_URL, status_code=HTTPStatus.SEE_OTHER)
    return page(ctx, NEW_BODY, title="Create mailbox", active="mailboxes", **NEW_ASSETS, **_new_context(ctx))


def composed_address(values: dict[str, list[str]]) -> str:
    """The address of the form's local part and domain fields."""
    local, domain = first(values, "local_part"), first(values, "domain")
    if not local or "@" in local:
        message = "Enter only the part of the address before the @."
        raise FieldError(message, "local_part")
    if not domain:
        message = "Select a domain."
        raise FieldError(message, "domain")
    return f"{local}@{domain}".lower()


def _submitted_address(values: dict[str, list[str]]) -> str:
    if "local_part" not in values:
        return first(values, "address").lower()
    return composed_address(values)


def stage_creation(ctx: Ctx, address: str, password: str, quota: int | None) -> None:
    with ctx.services.staging.atomic_changes():
        stage_value(ctx, logical_key(KEY_MAILBOX_EXISTS, address), True)
        if quota is not None:
            stage_value(ctx, logical_key(KEY_MAILBOX_QUOTA, address), quota)
        stage_secret(ctx, address, password)


@router.post("/mailboxes/create")
def create(ctx: Ctx, values: FormValues) -> HTMLResponse:
    def work() -> str:
        require_connected(ctx)
        address = _submitted_address(values)
        quota = _quota_bytes(first(values, "quota_mib"))
        stage_creation(ctx, address, raw_value(values, "password"), quota)
        return f"Creation of mailbox {address} staged."

    notice = attempt(work, "Staged", "local_part", ctx.services.dms_connection)
    staged = notice.kind == "success"
    if not staged or first(values, "after") == "new":
        return fragment(ctx, NEW_BODY, notice, stage_changed=staged, toast=as_toast(notice), **_new_context(ctx))
    response = fragment(ctx, BODY, notice, stage_changed=True, toast=True, **_context(ctx))
    response.headers["HX-Push-Url"] = LIST_URL
    return response


@router.post("/mailboxes/quota")
def quota(ctx: Ctx, values: FormValues) -> HTMLResponse:
    address = first(values, "address").lower()

    def work() -> str:
        require_connected(ctx)
        limit = _quota_bytes(first(values, "quota_mib"))
        stage_value(ctx, logical_key(KEY_MAILBOX_QUOTA, address), 0 if limit is None else limit)
        return f"Quota change for {address} staged."

    return _answer(ctx, work, "Staged", "quota_mib")


@router.post("/mailboxes/password")
def password(ctx: Ctx, values: FormValues) -> HTMLResponse:
    address = first(values, "address").lower()

    def work() -> str:
        require_connected(ctx)
        stage_secret(ctx, address, raw_value(values, "password"))
        return f"Password change for {address} staged."

    return _answer(ctx, work, "Staged", "password")


@router.post("/mailboxes/remove")
def remove(ctx: Ctx, values: FormValues) -> HTMLResponse:
    """Staging after the confirmation dialog; the address typed in the dialog must match."""
    address = first(values, "address").lower()

    def work() -> str:
        require_connected(ctx)
        if first(values, "confirm_address").lower() != address:
            message = "Enter the mailbox address to confirm."
            raise ValueError(message)
        stage_value(ctx, logical_key(KEY_MAILBOX_EXISTS, address), False)
        return f"Removal of mailbox {address} staged. Mail data is handled in the review."

    return _answer(ctx, work, "Staged", "confirm_address")
