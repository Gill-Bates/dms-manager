#!/usr/bin/env python3
#
# app/api/v1/dms.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Services, Rspamd, spam training, filter rules, mail queue and logs (Requirements 19 to 22, 47.7, 47.8).

A function without a proven integration path answers 501 "unsupported" with the capability status
as the reason. It is never replaced by invented data.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from app.adapters.contract import ParameterError, QueueReadingState
from app.api.v1.deps import ActorDep, ServicesDep, SimulatedDep, mark_simulated
from app.api.v1.errors import ErrorBody
from app.api.v1.models import (
    CapabilityList,
    FilterRuleList,
    LogResponse,
    MailQueueResponse,
    ServiceList,
    SpamRulesApplied,
    SpamRulesBody,
    SpamRulesResponse,
    SpamStatisticsResponse,
    TrainBody,
)
from app.services.dms_views import MAX_LOG_PAGE, NotSupportedError
from app.services.spam_rules import MAX_MESSAGE_BYTES, normalize_rules, rule_rows

router = APIRouter(dependencies=[Depends(mark_simulated)])
# Worst case JSON escaping: a control character takes six bytes.
TRAINING_PATH = "/api/v1/spam/training"
TRAINING_BODY_BYTES = 6 * MAX_MESSAGE_BYTES + 1024
NOT_SUPPORTED = {501: {"model": ErrorBody, "description": "unsupported: no proven integration path"}}


@router.get("/services", tags=["services"], summary="Operational state of the DMS services")
def list_services(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> ServiceList:
    """The state of each service of the function profile; a state that cannot be observed is `unknown`."""
    view = services.views.service_status(actor)
    return ServiceList(simulated=simulated, capability=view.status, items=list(view.data))


@router.get("/capabilities", tags=["services"], summary="Capability status of every function")
def list_capabilities(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> CapabilityList:
    """Evidence of the integration proof, availability observed by the adapter and the simulation mark."""
    return CapabilityList(simulated=simulated, items=services.views.capability_statuses(actor))


@router.get("/rspamd/statistics", tags=["rspamd"], summary="Spam filter statistics")
def spam_statistics(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> SpamStatisticsResponse:
    """Counters of the spam filter; the access of the statistics source is not described as read-only."""
    view = services.views.spam_statistics(actor)
    return SpamStatisticsResponse(
        simulated=simulated, capability=view.status, scanned=view.data.scanned, actions=view.data.actions
    )


@router.post(
    "/spam/training",
    tags=["spam-learning"],
    summary="Train a message as spam or ham",
    status_code=204,
    responses=NOT_SUPPORTED,
)
def train(body: TrainBody, services: ServicesDep, actor: ActorDep) -> None:
    """Teach the global spam database one RFC 822 message (at most 1 MiB); 501 while the capability is unverified."""
    services.spam_rules().train(actor, body.message, body.verdict)


@router.get("/spam/rules", tags=["filter-rules"], summary="Allow and block lists", responses=NOT_SUPPORTED)
def spam_rules(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> SpamRulesResponse:
    """Both lists with their scores and the symbols Rspamd's configuration shows for them."""
    view = services.spam_rules().rules(actor)
    reading = view.data
    return SpamRulesResponse(
        simulated=simulated,
        capability=view.status,
        allow=reading.allow.model_dump(),
        block=reading.block.model_dump(),
        expected_symbols=reading.expected_symbols,
        loaded_symbols=reading.loaded_symbols,
    )


@router.put("/spam/rules", tags=["filter-rules"], summary="Replace the allow and block lists", responses=NOT_SUPPORTED)
def replace_spam_rules(
    body: SpamRulesBody, services: ServicesDep, actor: ActorDep, simulated: SimulatedDep
) -> SpamRulesApplied:
    """Replace both lists at once (Administrator). Entries are validated first; `applied` is true only when
    Rspamd's configuration shows the symbols, else the effect is unknown."""
    try:
        rules = normalize_rules(body.model_dump())
    except ValueError as error:
        raise ParameterError("set-spam-rules", "entries", str(error)) from error
    view = services.spam_rules().replace(actor, rules)
    return SpamRulesApplied(simulated=simulated, capability=view.status, **view.data.model_dump())


@router.get("/filter-rules", tags=["filter-rules"], summary="Active filter rules", responses=NOT_SUPPORTED)
def filter_rules(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> FilterRuleList:
    """The entries of the allow and block lists with their scores; no Sieve or regular-expression rules exist."""
    view = services.views.filter_rules(actor)
    return FilterRuleList(simulated=simulated, capability=view.status, items=rule_rows(view.data))


@router.get(
    "/mail-queue",
    tags=["mail-queue"],
    summary="Messages waiting in the mail queue",
    response_model=MailQueueResponse,
    responses=NOT_SUPPORTED,
)
def mail_queue(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> MailQueueResponse:
    """Counts of the combined queue, read-only. Access failures answer 200 with state unknown, never 0; 501 only
    when the read capability is unsupported. No route changes the queue."""
    status = services.views.queue_status(actor)
    if status.state is QueueReadingState.UNSUPPORTED:
        raise NotSupportedError(status.capability, "the mail queue cannot be read: no integration path is configured")
    return MailQueueResponse(
        simulated=simulated,
        capability=status.capability,
        state=status.state,
        reason=status.reason,
        stale=status.stale,
        measured_at=status.measured_at,
        age_seconds=status.age_seconds,
        refresh_interval_seconds=status.refresh_interval_seconds,
        stale_after_seconds=status.stale_after_seconds,
        scope="combined",
        total=status.total,
        deferred=status.deferred,
        active=status.active,
        hold=status.hold,
    )


class LogQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=1, le=MAX_LOG_PAGE)
    q: str | None = Field(default=None, max_length=200, description="Free-text filter")


@router.get("/logs/{category}", tags=["logs"], summary="Log lines of one category")
def logs(
    category: Annotated[Literal["smtp", "imap", "spam", "security"], Path(description="Log category")],
    services: ServicesDep,
    actor: ActorDep,
    simulated: SimulatedDep,
    query: Annotated[LogQuery, Query()],
) -> LogResponse:
    """Masked lines, at most 500 per page; passwords and authentication payloads are removed."""
    result = services.views.logs(actor, category, page=query.page, page_size=query.page_size, contains=query.q)
    return LogResponse(
        simulated=simulated,
        capability=services.views.logs_status(actor),
        category=result.category,
        page=result.page,
        page_size=result.page_size,
        total=result.total,
        lines=result.lines,
        truncated=result.truncated,
    )
