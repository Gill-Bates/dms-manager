#!/usr/bin/env python3
#
# tools/integration-gate/single-image/probe/tests/test_compose.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Unit checks of the image compose file (Requirements 1.3, 3.3); the gate script checks the real image."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from app.adapters.v17.start_set import value_file_pointers

COMPOSE = Path(__file__).resolve().parents[2] / "compose.yml"
MANAGER_PORT = "8000"
MAIL_PORTS = {"25", "465", "587", "993"}
LOOPBACK_DYNAMIC = "127.0.0.1::"


@pytest.fixture(scope="module")
def service() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["image"]


def test_value_file_pointers_equal_the_adapter(service: dict[str, Any]) -> None:
    pointers = {name: value for name, value in service["environment"].items() if name.endswith("__FILE")}
    if pointers != value_file_pointers():
        pytest.fail(f"pointer drift: {sorted(set(pointers.items()) ^ set(value_file_pointers().items()))}")


def test_every_port_is_loopback_with_a_dynamic_host_port(service: dict[str, Any]) -> None:
    ports = service["ports"]
    outside_loopback = [port for port in ports if not port.startswith(LOOPBACK_DYNAMIC) or ":" in port.split("::")[1]]
    if outside_loopback:
        pytest.fail(f"not loopback with a dynamic host port: {outside_loopback}")
    if {port.split("::")[1] for port in ports} != {MANAGER_PORT, *MAIL_PORTS}:
        pytest.fail(f"unexpected published container ports: {ports}")
