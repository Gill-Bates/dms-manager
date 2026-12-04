#!/usr/bin/env python3
#
# app/contract_export.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Machine-readable exports of the code-owned contracts (Requirement 10.3 to 10.5).

Paths are relative to the contract directory ``.agents/contracts``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.adapters.contract import export_operations
from app.adapters.v17.start_set import running_observation_contract
from app.container import build_in_memory_services
from app.main import create_app
from app.schemas.domain import export_canonical_model
from app.settings.registry import default_registry
from app.startup import SESSION_KEY_ENV

CONTRACTS_DIR = Path(".agents") / "contracts"
OPENAPI_PATH = "public-api/openapi-v1.json"
SETTINGS_PATH = "settings/settings-schema.json"
CANONICAL_MODEL_PATH = "domain-model/canonical-model.json"
ADAPTER_DIR = "dms-adapter"
OPERATION_READ_RUNNING_SETTINGS = "read-running-settings"
CAPABILITY_MATRIX_PATH = "integration/capability-matrix.json"


def generated_artifacts() -> dict[str, dict[str, Any]]:
    """Exports derived from code, except the OpenAPI document."""
    artifacts: dict[str, dict[str, Any]] = {
        CANONICAL_MODEL_PATH: export_canonical_model(),
        SETTINGS_PATH: default_registry().export_schema(),
    }
    artifacts.update({f"{ADAPTER_DIR}/{name}": data for name, data in export_operations().items()})
    artifacts[f"{ADAPTER_DIR}/{OPERATION_READ_RUNNING_SETTINGS}.json"].update(running_observation_contract())
    return artifacts


def openapi_document() -> dict[str, Any]:
    """The OpenAPI document of the application as it is built right now, with the Management_API mounted."""
    return create_app({SESSION_KEY_ENV: "x8Qz3vN7xW1bT5mY9pL2cD6hJ4sR0aFe"}, build_in_memory_services()).openapi()


def dumps(data: object) -> str:
    """Stable file form: sorted keys, two-space indent, trailing newline."""
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
