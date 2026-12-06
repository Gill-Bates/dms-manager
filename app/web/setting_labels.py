#!/usr/bin/env python3
#
# app/web/setting_labels.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The one place that names managed settings for people: the antispam page and the change list read it."""

from __future__ import annotations

ANTISPAM_SETTINGS: tuple[tuple[str, str, str], ...] = (
    ("spam.greylisting.enabled", "Greylisting", "Rspamd temporarily defers unknown senders."),
    (
        "spam.learning.auto.enabled",
        "Automatic learning",
        "Training any mailbox affects the shared learning database. Enable this only after testing.",
    ),
)

# Changeable service switches shown as tiles on the Anti-Spam page: key, tile title, switch label, hint.
ANTISPAM_SERVICE_SWITCHES: tuple[tuple[str, str, str, str], ...] = (
    (
        "services.postgrey.enabled",
        "Postgrey greylisting",
        "Enable Postgrey greylisting",
        "The separate Postgrey service, independent of the Rspamd greylisting.",
    ),
    (
        "services.clamav.enabled",
        "Virus scanning",
        "Enable ClamAV virus scanning",
        "ClamAV scans mail for viruses.",
    ),
)
SERVICE_NAMES: dict[str, str] = {
    "rspamd": "Rspamd",
    "opendkim": "OpenDKIM",
    "opendmarc": "OpenDMARC",
    "policyd_spf": "SPF policy daemon",
    "amavis": "Amavis",
    "spamassassin": "SpamAssassin",
    "postgrey": "Postgrey",
    "clamav": "ClamAV",
    "fail2ban": "Fail2ban",
    "imap": "IMAP",
    "pop3": "POP3",
    "managesieve": "ManageSieve",
    "fetchmail": "Fetchmail",
    "getmail": "Getmail",
}

_LABELS = {
    **{key: label for key, label, _ in ANTISPAM_SETTINGS},
    "mail.message_size_limit": "Message size limit (bytes)",
    "mail.mailbox_size_limit": "Mailbox size limit (bytes)",
    "dkim.signing.engine": "DKIM signing engine",
    "security.sender_spoof_protection.enabled": "Sender spoofing protection",
    "tls.level": "TLS security level",
    "smtp.dnsbl.enabled": "DNS block list check",
    "smtp.postscreen.action": "Postscreen action",
    "relay.default_host": "Outgoing mail relay (smarthost)",
    "forwarding.srs.enabled": "Rewrite the sender of forwarded mail (SRS)",
    "forwarding.srs.exclude_domains": "Domains excluded from SRS",
    "forwarding.srs.sender_classes": "Sender addresses SRS rewrites",
    "reports.pflogsumm.trigger": "Postfix log summary report",
    "reports.pflogsumm.recipient": "Postfix log summary recipients",
    "reports.pflogsumm.sender": "Postfix log summary sender",
    "reports.logwatch.interval": "Logwatch report interval",
    "reports.logwatch.recipient": "Logwatch report recipients",
    "reports.logwatch.sender": "Logwatch report sender",
    "reports.recipient": "Report recipient (all reports)",
    "reports.sender": "Report sender (all reports)",
    "logs.rotation.interval": "Log rotation interval",
    "logs.rotation.count": "Rotated log files kept",
    "spam.move_to_junk.enabled": "Move spam to Junk folder",
    "spam.check_authenticated.enabled": "Spam check for authenticated senders",
    "metrics.retention.raw_days": "Raw metrics retention (days)",
    "metrics.retention.aggregate_days": "Aggregated metrics retention (days)",
}


def service_name(key: str) -> str | None:
    """The display name of the service a ``services.<name>.enabled`` key switches, or None for any other key."""
    head, _, rest = key.partition(".")
    name, _, tail = rest.rpartition(".")
    if head != "services" or tail != "enabled" or not name:
        return None
    return SERVICE_NAMES.get(name, name.replace("_", " ").capitalize())


def setting_label(key: str) -> str | None:
    """The readable name of a managed setting, or None where no label exists."""
    if (service := service_name(key)) is not None:
        return f"{service} service"
    return _LABELS.get(key)
