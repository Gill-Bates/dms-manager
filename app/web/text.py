#!/usr/bin/env python3
#
# app/web/text.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""English presentation of backend status labels; persisted identifiers and user input stay unchanged."""

from __future__ import annotations

DISPLAY_TEXT = {
    "read_only": "Read only",
    "success": "Success",
    "started": "Started",
    "denied": "Denied",
    "locked": "Locked",
    "rejected": "Rejected",
    "planned": "Planned",
    "done": "Executed",
    "not_run": "Not run",
    "unconfirmed": "Unconfirmed",
    "supported": "Supported",
    "version_unknown": "DMS version unknown",
    "successfully verified": "Successfully verified",
    "awaiting external apply": "Awaiting external apply",
    "external apply verified": "External apply verified",
    "available": "Available",
    "unavailable": "Unavailable",
    "unknown": "Unknown",
    "staged": "Staged",
    "in_review": "In review",
    "applying": "Applying",
    "succeeded": "Applied",
    "partial": "Partially applied",
    "failed": "Failed",
    "conflicted": "Conflicted",
    "discarded": "Discarded",
    "added": "Added",
    "removed": "Removed",
    "changed": "Changed",
    "awaiting_external_apply": "Awaiting external apply",
    "unverified": "Not verified",
    "verified": "Verified",
    "not_feasible": "Not feasible",
    "unsupported": "Not supported",
    "restricted": "Limited support",
    "correct": "Correct",
    "mismatch": "Mismatch",
    "missing": "Missing",
    "timeout": "Timed out",
    "not_observable": "Not observable",
    "open": "Not validated",
    "valid": "Valid",
    "invalid": "Invalid",
}

LEGACY_AUDIT_RESULTS = {
    "gestartet": "started",
    "gesperrt": "locked",
    "erfolgreich": "success",
    "verweigert": "denied",
}

ERROR_TEXT = {
    "already_staged": "This setting is already staged. Edit the existing change instead.",
    "password_policy": "The password does not meet the configured password policy.",
    "invalid_value": "The setting value is invalid.",
    "invalid_address": "Enter a valid mail address.",
    "domain_not_managed": "The address belongs to a domain that is not managed.",
    "domain_has_dependents": "Remove the domain's mailboxes and aliases first.",
    "duplicate_address": "The address already exists.",
    "mailbox_not_found": "Create the mailbox before changing its attributes.",
    "alias_not_found": "The alias does not exist.",
    "alias_loop": "The alias would create a forwarding loop.",
    "regex_invalid": "The alias pattern is not a valid supported regular expression.",
    "status_conflict": "The change set cannot be edited in its current state.",
    "change_set_not_found": "The change set does not exist.",
    "item_not_found": "The staged change does not exist in this change set.",
    "unmanaged_setting": "This setting is not managed by the settings registry.",
    "not_initialized": "Adopt the actual state before applying changes.",
    "nothing_to_restore": "There is no drift to restore.",
    "invalid_credentials": "The account name or password is incorrect.",
    "locked": "Too many failed sign-in attempts. Try again later.",
    "permission_denied": "You do not have permission to perform this action.",
    "reauth_required": "Confirm this action with your current password.",
    "reauth_failed": "Password confirmation failed.",
    "reauth_unavailable": "This action requires an authenticated user session.",
}


def display_text(value: object) -> object:
    if not isinstance(value, str):
        return value
    value = LEGACY_AUDIT_RESULTS.get(value, value)
    for prefix in ("abgewiesen: ", "rejected: "):
        if value.startswith(prefix):
            return f"{DISPLAY_TEXT['rejected']}: {value.removeprefix(prefix)}"
    return DISPLAY_TEXT.get(value, value)


def error_text(error: object) -> str:
    code = getattr(error, "code", None)
    if code is None:
        return str(display_text(str(error)))
    code = str(code)
    return ERROR_TEXT.get(code, f"The request was rejected ({code}).")
