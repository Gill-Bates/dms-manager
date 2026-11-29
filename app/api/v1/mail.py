#!/usr/bin/env python3
#
# app/api/v1/mail.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Read side of domains, mailboxes, aliases, quotas and DKIM (Requirements 16, 17, 18, 15.5).

Changes to these objects are staged as Change_Sets (`/change-sets`); nothing here writes to DMS.
Every answer carries the capability status and the simulation mark.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.api.v1.deps import ActorDep, ServicesDep, SimulatedDep, mark_simulated
from app.api.v1.models import (
    AliasList,
    DkimResponse,
    DomainList,
    MailboxList,
    QuotaList,
    QuotaTarget,
    QuotaUsageResponse,
)
from app.schemas.domain import Address, DomainName

router = APIRouter(dependencies=[Depends(mark_simulated)])

AddressPath = Annotated[Address, Path()]
DomainPath = Annotated[DomainName, Path()]


@router.get("/domains", tags=["domains"], summary="List the domains")
def list_domains(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> DomainList:
    """Domains derived from mailboxes and aliases; an empty domain has no proven representation."""
    view = services.views.domains(actor)
    return DomainList(simulated=simulated, capability=view.status, items=list(view.data), total=len(view.data))


@router.get("/mailboxes", tags=["mailboxes"], summary="List the mailboxes")
def list_mailboxes(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> MailboxList:
    """Mailboxes with their target quota; passwords are never part of an answer."""
    view = services.views.mailboxes(actor)
    return MailboxList(simulated=simulated, capability=view.status, items=list(view.data), total=len(view.data))


@router.get("/aliases", tags=["aliases"], summary="List aliases and forwardings")
def list_aliases(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> AliasList:
    """Aliases of every kind: address, catch-all and regular expression."""
    view = services.views.aliases(actor)
    return AliasList(simulated=simulated, capability=view.status, items=list(view.data), total=len(view.data))


@router.get("/quotas", tags=["quotas"], summary="Target quotas of the mailboxes")
def list_quotas(services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> QuotaList:
    """The target limit per mailbox; the used quota is a separate function that is not supported."""
    view = services.views.mailboxes(actor)
    items = [QuotaTarget(address=box.address, limit_bytes=box.quota.limit_bytes) for box in view.data]
    return QuotaList(simulated=simulated, capability=view.status, items=items, total=len(items))


@router.get("/quotas/{address}/usage", tags=["quotas"], summary="Used quota of a mailbox")
def quota_usage(
    address: AddressPath, services: ServicesDep, actor: ActorDep, simulated: SimulatedDep
) -> QuotaUsageResponse:
    """Not supported while no integration path for the used quota is proven: the answer is 501."""
    view = services.views.quota_usage(actor, address)
    return QuotaUsageResponse(
        simulated=simulated, capability=view.status, address=view.data.address, used_bytes=view.data.used_bytes
    )


@router.get("/dkim/{domain}", tags=["dkim"], summary="DKIM state of a domain")
def dkim_status(domain: DomainPath, services: ServicesDep, actor: ActorDep, simulated: SimulatedDep) -> DkimResponse:
    """The public DKIM state; private key material is never part of an answer."""
    view = services.views.dkim_status(actor, domain)
    return DkimResponse(simulated=simulated, capability=view.status, dkim=view.data)
