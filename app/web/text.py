#!/usr/bin/env python3
#
# app/web/text.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""English presentation of backend status labels; persisted identifiers and user input stay unchanged."""

from __future__ import annotations

from dataclasses import dataclass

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
    "available": "Available",
    "unavailable": "Unavailable",
    "unknown": "Unknown",
    "not_supported": "Not supported by the current DMS Manager adapter",
    "unreadable": "Unknown",
    "healthy": "Healthy",
    "partially_verified": "Partially verified",
    "degraded": "Degraded",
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
    "unverified": "Unknown",
    "verified": "Verified",
    "not_feasible": "Not feasible",
    "unsupported": "Not supported",
    "restricted": "Limited support",
    "correct": "Correct",
    "mismatch": "Mismatch",
    "missing": "Missing",
    "timeout": "Unknown",
    "not_observable": "Unknown",
    "open": "Unknown",
    "valid": "Valid",
    "invalid": "Invalid",
}

_VERSION_LOCK_PREFIX = "The mail server configuration is not read because "
_VERSION_LOCK_RECHECK = " The version is checked again automatically and this page updates once it is confirmed."
_VERSION_LOCK_SYSTEM = " Check the mail server status on the System page."
_VERSION_LOCK_NEUTRAL = "the mail server version is not confirmed." + _VERSION_LOCK_SYSTEM
VERSION_UNCONFIRMED = "version_unconfirmed"
# Keys are the LockState values of app/adapters/version_declaration.py.
VERSION_LOCK_TEXT = {
    "checking": "the first check of the mail server version is running." + _VERSION_LOCK_RECHECK,
    "unreachable": "the mail server is starting or not reachable, so its version cannot be confirmed."
    + _VERSION_LOCK_SYSTEM
    + _VERSION_LOCK_RECHECK,
    "check_failed": "the version check of the mail server failed unexpectedly." + _VERSION_LOCK_RECHECK,
    "no_probes": "no mail server host is configured for the version check." + _VERSION_LOCK_SYSTEM,
    "no_declaration": "the DMS version and image digest are not declared." + _VERSION_LOCK_SYSTEM,
    "bad_digest": "the declared DMS image digest is malformed." + _VERSION_LOCK_SYSTEM,
    "unverified_pair": "the declared DMS version and image digest are not a verified combination."
    + _VERSION_LOCK_SYSTEM,
    "behavior_mismatch": "the mail server does not behave like the declared DMS version." + _VERSION_LOCK_SYSTEM,
    "unconfirmed": _VERSION_LOCK_NEUTRAL,
}


def version_lock_text(code: str, state: str | None) -> str | None:
    """Plain-language text for a version lock; None when the error code is not the version lock."""
    if code != VERSION_UNCONFIRMED:
        return None
    return _VERSION_LOCK_PREFIX + VERSION_LOCK_TEXT.get(state or "", _VERSION_LOCK_NEUTRAL)


ERROR_TEXT = {
    "already_staged": "This setting is already staged. Edit the existing change instead.",
    "inventory_unavailable": (
        "The current mailboxes and aliases could not be read from the mail server, so nothing was staged. "
        "Check that the mail server is running on the System page, then try again."
    ),
    "dms_not_connected": (
        "The mail server is not connected or its version is not confirmed, so nothing was staged. "
        "Check the status on the System page, then try again."
    ),
    "reset_not_supported": "This setting has no stored value to reset.",
    "reset_not_editable": "A reset has no value to edit. Remove it and stage a value instead.",
    "profile_fixed_setting": "This setting is fixed by the setup and cannot be reset.",
    "unchanged": "This setting already uses the DMS default.",
    "sensitive_setting": "This setting holds a secret and cannot be staged here. Use its dedicated form instead.",
    "operation_not_stageable": "This change cannot be staged directly. Use the form for the object instead.",
    "unknown_operation": "This operation is not supported. Reload the page and try again.",
    "invalid_transition": "The change set cannot move to that state. Reload the page to see its current state.",
    "transition_reserved": "Only the apply run can set this state. Start an apply from the Changes page instead.",
    "password_policy": "The password does not meet the configured password policy.",
    "invalid_value": "The setting value is invalid.",
    "invalid_address": "Enter a valid mail address.",
    "domain_not_managed": "The address belongs to a domain that is not managed.",
    "domain_has_dependents": (
        "A domain can only be removed together with all of its mailboxes and aliases in the same change set."
    ),
    "duplicate_address": "The address already exists.",
    "mailbox_not_found": "Create the mailbox before changing its attributes.",
    "alias_not_found": "The alias does not exist.",
    "alias_loop": "The alias would create a forwarding loop.",
    "regex_invalid": "The alias pattern is not a valid supported regular expression.",
    "unresolved_conflicts": (
        "These changes conflict with another change set or an outdated configuration, so they cannot be reviewed or "
        "applied yet. Resolve the conflicts shown on the Changes page first."
    ),
    "status_conflict": "The change set cannot be edited in its current state.",
    "change_set_not_found": "The change set does not exist.",
    "item_not_found": "The staged change does not exist in this change set.",
    "unmanaged_setting": "This setting is not managed by the settings registry.",
    "not_initialized": "Save the mail server's current state as the starting point before applying changes.",
    "foreign_configuration": "The mail server holds mailboxes or aliases that the setup did not create.",
    "volume_changed": "Managed files on the mail server volume were changed outside DMS Manager.",
    "apply_running": "An apply is running. Try again when it has finished.",
    "actual_incomplete": "The mail server state could not be read completely.",
    "not_owner": "These changes belong to another administrator.",
    "nothing_to_restore": "There is no drift to restore.",
    "volume_unreadable": "The managed volume cannot be read, so nothing was taken over.",
    "invalid_credentials": "The account name or password is incorrect.",
    "locked": "Too many failed sign-in attempts. Try again later.",
    "permission_denied": "You do not have permission to perform this action.",
    "reauth_required": "Confirm this action with your current password.",
    "reauth_failed": "Password confirmation failed.",
    "reauth_unavailable": "This action requires an authenticated user session.",
    "upload_too_large": "The backup file is larger than the upload limit. Nothing was stored.",
    "backup_unavailable": "No backup key is configured, so there are no backups.",
    "backup_not_found": "The backup file does not exist.",
    "confirmation_required": "Confirm the restore before it can start.",
    "restore_in_progress": "A backup or restore is already running. Try again when it has finished.",
    "format_invalid": "The file is not a management backup of this application.",
    "incompatible": "The backup does not match this application version or database schema. Nothing was replaced.",
    "checksum_missing": "The checksum file of the backup is missing. Nothing was replaced.",
    "checksum_mismatch": "The backup does not match its checksum. Nothing was replaced.",
    "missing_key": "The backup key is not available. Nothing was replaced.",
    "unknown_key": "The backup was made with a key that is not configured. Nothing was replaced.",
    "authentication_failed": "The backup could not be authenticated with the configured key. Nothing was replaced.",
    "integrity_failed": "The backup failed the database integrity checks. Nothing was replaced.",
    "restore_failed": "The restore failed. Check the restore protocol in the backup directory.",
    "restore_incomplete": "The restore did not finish. Check the restore protocol in the backup directory.",
    "backup_failed": "The backup could not be created.",
    "verification_failed": "The new backup failed its verification and was not kept.",
}


STARTING_POINT_REASONS = {
    "foreign_configuration": "The mail server already holds mailboxes or aliases that the setup did not create.",
    "volume_changed": "Managed files on the mail server volume were changed outside DMS Manager.",
    "apply_running": "Another apply was running when the setup finished.",
    "actual_incomplete": "Part of the mail server state could not be read when the setup finished.",
    "volume_unreadable": "The managed files on the mail server volume could not be read.",
    "permission_denied": "The setup was not allowed to save the starting point.",
}
STARTING_POINT_DEFAULT = "No starting point has been saved for this mail server yet."


def display_text(value: object) -> object:
    if not isinstance(value, str):
        return value
    if value.startswith("rejected: "):
        return f"{DISPLAY_TEXT['rejected']}: {value.removeprefix('rejected: ')}"
    return DISPLAY_TEXT.get(value, value)


def error_text(error: object) -> str:
    code = getattr(error, "code", None)
    if code is None:
        return str(display_text(str(error)))
    code = str(code)
    return ERROR_TEXT.get(code, f"The request was rejected ({code}). Reload the page and try again.")


AUDIT_ACTION_TEXT = {
    "login": "Sign in",
    "theme.preference.update": "Theme preference updated",
    "changeset.stage": "Stage change",
    "changeset.stage_domain_removal": "Stage domain removal",
}

# Keys are `ui.status_badge` statuses chosen for their tone; refusals never use a success tone.
_AUDIT_RESULT_STATUSES = frozenset({"success", "failed", "rejected", "denied", "locked", "started", "pending"})


@dataclass(frozen=True, slots=True)
class AuditResult:
    status: str
    reason: str
    explanation: str | None


def audit_action(code: object) -> str | None:
    """Readable name of a recorded audit action, or None when the code has no approved wording."""
    return AUDIT_ACTION_TEXT.get(code) if isinstance(code, str) else None


def audit_result(value: object) -> AuditResult:
    """Badge status key and known reason explanation for a stored `result` such as `rejected: <code>`."""
    raw = "" if value is None else str(value)
    outcome, _, reason = raw.partition(": ")
    if outcome not in _AUDIT_RESULT_STATUSES:
        return AuditResult("unknown", raw, None)
    return AuditResult(outcome, reason, ERROR_TEXT.get(reason) if reason else None)
