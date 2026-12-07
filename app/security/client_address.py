#!/usr/bin/env python3
#
# app/security/client_address.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Client-address bucketing shared by the request rate limit and the login lockout.

The address fed in here is the one the ProxyHeadersMiddleware resolved against
DMS_MANAGER_TRUSTED_PROXIES; nothing in this module reads a forwarded header.
"""

from __future__ import annotations

import ipaddress

from starlette.types import ASGIApp, Receive, Scope, Send

PEER_SCOPE_KEY = "dms_manager.peer"
UNKNOWN_CLIENT = "unknown"

_RFC1918 = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


def _parse(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def client_bucket(value: str | None) -> str:
    """The budget key of a client: an IPv4 address, or the /64 prefix of an IPv6 address.

    An IPv4-mapped IPv6 address counts as its IPv4 form; rotating inside one IPv6 /64 does not change
    the bucket. A missing value becomes `unknown`; a value that is no address (a test client or a socket
    name) stays as it is.
    """
    address = _parse(value)
    if address is None:
        return (value or "").strip() or UNKNOWN_CLIENT
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    return str(ipaddress.IPv6Network((address, 64), strict=False))


def is_private_ipv4(value: str | None) -> bool:
    """True for an RFC 1918 IPv4 address (also in IPv4-mapped form): a shared NAT or proxy egress is likely."""
    address = _parse(value)
    return isinstance(address, ipaddress.IPv4Address) and any(address in network for network in _RFC1918)


class PeerRecorderMiddleware:
    """Keep the TCP peer in the scope before the ProxyHeadersMiddleware may replace the client."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("client"):
            scope[PEER_SCOPE_KEY] = scope["client"][0]
        await self._app(scope, receive, send)
