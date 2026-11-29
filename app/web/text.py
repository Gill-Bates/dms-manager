#!/usr/bin/env python3
#
# app/web/text.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""English presentation of backend status labels; persisted identifiers and user input stay unchanged."""

from __future__ import annotations

DISPLAY_TEXT = {
    "lesezugriff": "Read only",
    "aktiv": "Active",
    "deaktiviert": "Disabled",
    "verweigert": "Denied",
    "nicht ausgefuehrt": "Not run",
    "geplant": "Planned",
    "ausgefuehrt": "Executed",
    "unbestaetigt": "Unconfirmed",
    "unterstützt": "Supported",
    "DMS-Version unbekannt": "DMS version unknown",
    "erfolgreich verifiziert": "Successfully verified",
    "wartet auf die externe Anwendung": "Awaiting external apply",
    "externe Anwendung verifiziert": "External apply verified",
    "Deployment_Export wartet auf die externe Anwendung": "Deployment export awaits external apply",
    "Eintrag existiert in DMS, ist aber nicht im Desired_State geführt": "Present in DMS but absent from desired state",
    "verfügbar": "Available",
    "nicht verfügbar": "Unavailable",
    "vorgemerkt": "Staged",
    "in_pruefung": "In review",
    "in_anwendung": "Applying",
    "erfolgreich": "Applied",
    "teilweise": "Partially applied",
    "fehlgeschlagen": "Failed",
    "konfliktbehaftet": "Conflicted",
    "verworfen": "Discarded",
    "angelegt": "Added",
    "entfernt": "Removed",
    "geändert": "Changed",
    "awaiting_external_apply": "Awaiting external apply",
    "AwaitingExternalApply": "Awaiting external apply",
    "nicht verifiziert": "Not verified",
    "nachgewiesen": "Verified",
    "nicht realisierbar": "Not feasible",
    "nicht unterstützt": "Not supported",
    "eingeschränkt unterstützt": "Limited support",
    "Quota-Verbrauch je Postfach": "Quota usage per mailbox",
    "Dovecot-Quota je Postfach (IMAP-Master-Account)": "Dovecot quota per mailbox (IMAP master account)",
    "Quota-Verbrauch wird im Hintergrund gelesen": "Quota usage is being read in the background",
    "Quota-Quelle nicht angebunden": "The quota source is not connected",
    "Quota-Daten nicht lesbar": "Quota data could not be read",
    "Quota-Daten nicht verfügbar": "Quota data is not available",
    "Postfächer": "Mailboxes",
    "Spamquote": "Spam rate",
    "Mailverkehr – letzte 24 Stunden": "Mail traffic – last 24 hours",
    "Anzahl Postfächer und Domains aus dem Actual_State": "Mailbox and domain counts from actual state",
    "Queue-Umfang (postqueue)": "Queue size",
    "Zeitreihe Spam/gesamt der letzten 24 Stunden": "Spam share over the last 24 hours",
    "Operational_State je Dienst": "Observed service status",
    "Zeitreihe ein- und ausgehend": "Inbound and outbound traffic",
    "Anzahl vorgemerkter Änderungen": "Staged configuration changes",
    "letztes Abgleich-Ergebnis": "Latest reconciliation result",
    "keine gültigen Intervalle": "No valid measurement intervals",
    "keine geprüften Nachrichten": "No scanned messages",
    "kein Integrationsweg realisierbar": "No supported integration path is available",
    "kein Integrationsweg nachgewiesen": "No integration path has been verified",
    "Filterregeln: kein Integrationsweg nachgewiesen": "Filter rules: no integration path has been verified",
    "Backend-Schnittstelle nicht verifiziert": "The backend interface is not verified",
    "Backend-Schnittstelle nicht nachgewiesen": "The backend interface is not verified",
    "Zeitreihenerfassung gegen den echten Dienst ist nicht angebunden": "Live time-series collection is not connected",
    "korrekt": "Correct",
    "abweichend": "Mismatch",
    "fehlend": "Missing",
    "Zeitüberschreitung": "Timed out",
    "nicht abfragbar": "Unavailable",
    "verifiziert": "Verified",
    "nicht_beobachtbar": "Not observable",
    "nicht_ausgefuehrt": "Not run",
    "offen": "Not validated",
    "gueltig": "Valid",
    "ungueltig": "Invalid",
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
    return DISPLAY_TEXT.get(value, value) if isinstance(value, str) else value


def error_text(error: object) -> str:
    code = getattr(error, "code", None)
    if code is None:
        return str(display_text(str(error)))
    code = str(code)
    return ERROR_TEXT.get(code, f"The request was rejected ({code}).")
