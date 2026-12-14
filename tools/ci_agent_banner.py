#!/usr/bin/env python3
#
# tools/ci_agent_banner.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Print the agent banner of a CI job: host, OS, interpreter and the agent's addresses.

Runs on the bare runner before any dependency is installed, so it uses the standard library only.
"""

import importlib
import ipaddress
import platform
import socket
import sys

from pipeline_output import print_header

__author__ = "Gill-Bates"
HELP_URL = "https://github.com/Gill-Bates/dms-manager"
RFC1918 = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
MASKED = "masked (not an RFC 1918 address)"
# RFC 5737 documentation address: a UDP connect to it sends no datagram.
PROBE_ADDRESS = ("192.0.2.1", 9)


def in_rfc1918(address: str) -> bool:
    return any(ipaddress.ip_address(address) in net for net in RFC1918)


def private_ipv4() -> list[str] | None:
    """Private IPv4 addresses of all interfaces, or None where psutil is not installed."""
    try:
        psutil = importlib.import_module("psutil")
    except ImportError:
        return None
    found = {nic.address for nics in psutil.net_if_addrs().values() for nic in nics if nic.family == socket.AF_INET}
    return sorted((address for address in found if in_rfc1918(address)), key=ipaddress.ip_address)


def outbound_ipv4() -> str | None:
    """Local address the OS picks for the default route, or None without a route."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(PROBE_ADDRESS)
            address = probe.getsockname()[0]
    except OSError:
        return None
    return None if ipaddress.ip_address(address).is_unspecified else address


def outbound_line(address: str | None) -> str:
    """Banner value of the outbound address: an address outside RFC 1918 is never printed."""
    if address is None:
        return "not available"
    return address if in_rfc1918(address) else MASKED


def main() -> int:
    print_header(__file__, (__doc__ or "").strip().splitlines()[0], __author__, HELP_URL)
    print("========== Agent Network Information ==========")
    print(f"Hostname: {socket.gethostname()}")
    print(f"OS: {platform.platform()}")
    print(f"Python: {platform.python_version()} ({platform.python_implementation()})")
    addresses = private_ipv4()
    if addresses is None:
        print("Agent Private IP: not available (psutil is not installed)")
    for address in addresses or []:
        print(f"Agent Private IP: {address}")
    print(f"Agent Outbound IP: {outbound_line(outbound_ipv4())}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
