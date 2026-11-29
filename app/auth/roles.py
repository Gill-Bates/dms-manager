#!/usr/bin/env python3
#
# app/auth/roles.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Roles, permissions and their default assignment (Requirements 23.1, 23.7, 23.8).

The four permissions of 23.7 are separate: "Konfiguration vormerken", "Change_Set anwenden",
"Reconciliation entscheiden" and "Operational_Action ausführen". The default assignment gives the
Operator staging and Operational_Action and only the Administrator additionally applying and deciding.
The Administrator always holds every permission (an override cannot lock the last way back in); the
assignable permissions of the other two roles can be changed by an Administrator after re-authentication.
"""

from __future__ import annotations

from enum import StrEnum

from app.audit.service import PERMISSION_AUDIT_VIEW
from app.services.drift import PERMISSION_DECIDE
from app.services.staging import PERMISSION_APPLY, PERMISSION_STAGE, PERMISSION_VIEW

PERMISSION_OPERATIONAL_ACTION = "operational_action.execute"
PERMISSION_USERS = "users.manage"
PERMISSION_API_KEYS = "apikeys.manage"
PERMISSION_SETTINGS = "settings.manage"


class Role(StrEnum):
    ADMINISTRATOR = "administrator"
    OPERATOR = "operator"
    READ_ONLY = "lesezugriff"


ASSIGNABLE_PERMISSIONS = frozenset(
    {PERMISSION_VIEW, PERMISSION_STAGE, PERMISSION_APPLY, PERMISSION_DECIDE, PERMISSION_OPERATIONAL_ACTION}
)
ADMINISTRATION_PERMISSIONS = frozenset(
    {PERMISSION_USERS, PERMISSION_API_KEYS, PERMISSION_SETTINGS, PERMISSION_AUDIT_VIEW}
)
ALL_PERMISSIONS = ASSIGNABLE_PERMISSIONS | ADMINISTRATION_PERMISSIONS

DEFAULT_PERMISSIONS: dict[Role, frozenset[str]] = {
    Role.ADMINISTRATOR: ALL_PERMISSIONS,
    Role.OPERATOR: frozenset({PERMISSION_VIEW, PERMISSION_STAGE, PERMISSION_OPERATIONAL_ACTION}),
    Role.READ_ONLY: frozenset({PERMISSION_VIEW}),
}

# Roles whose assignable permissions an Administrator may change.
CONFIGURABLE_ROLES = frozenset({Role.OPERATOR, Role.READ_ONLY})


def parse_role(value: str) -> Role:
    try:
        return Role(value)
    except ValueError:
        message = f"unknown role {value!r}"
        raise ValueError(message) from None
