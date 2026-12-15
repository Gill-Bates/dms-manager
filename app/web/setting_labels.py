#!/usr/bin/env python3
#
# app/web/setting_labels.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The one place that names managed settings for people: the antispam page and the change list read it."""

from __future__ import annotations

ANTISPAM_SETTINGS: tuple[tuple[str, str, str], ...] = (
    ("spam.greylisting.enabled", "Greylisting", "Rspamd defers mail from unknown senders."),
    (
        "spam.learning.auto.enabled",
        "Automatic learning",
        "Affects the shared learning database; test first.",
    ),
    (
        "spam.hfilter.enabled",
        "Host name check",
        "Score mail from servers with an unresolvable host name.",
    ),
    (
        "spam.hfilter.hostname_unknown_score",
        "Score for unresolvable host names",
        "A whole number from 0 to 20. Higher counts as spam sooner.",
    ),
    (
        "spam.move_to_junk.enabled",
        "Move spam to Junk folder",
        "Deliver mail marked as spam into the Junk folder instead of the inbox.",
    ),
    (
        "spam.mark_as_read.enabled",
        "Mark spam as read",
        "Spam arrives already read, so it no longer shows in unread counts. Spam is easier to overlook.",
    ),
    (
        "spam.check_authenticated.enabled",
        "Spam check for authenticated senders",
        "Also scan mail from your own users. Off by default: it can mark their mail as spam.",
    ),
)
POSTSCREEN_SETTINGS: tuple[tuple[str, str, str], ...] = (
    (
        "smtp.dnsbl.enabled",
        "DNS block list check",
        "Check connecting servers against DNS block lists and reject listed ones.",
    ),
    (
        "smtp.reject_unknown_client_hostname.enabled",
        "Reverse DNS check",
        "Mail from servers without valid reverse DNS is deferred; their senders must retry.",
    ),
    (
        "smtp.postscreen.action",
        "Postscreen action",
        "What the SMTP pre-screen does with a client that fails its tests.",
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
    **{key: label for key, label, _ in (*ANTISPAM_SETTINGS, *POSTSCREEN_SETTINGS)},
    "mail.message_size_limit": "Message size limit (bytes)",
    "mail.mailbox_size_limit": "Mailbox size limit (bytes)",
    "dkim.signing.engine": "DKIM signing engine",
    "security.sender_spoof_protection.enabled": "Sender spoofing protection",
    "tls.level": "TLS security level",
    "relay.default_host": "Outgoing mail relay (smarthost)",
    "forwarding.srs.enabled": "Rewrite the sender of forwarded mail (SRS)",
    "forwarding.srs.exclude_domains": "Domains excluded from SRS",
    "forwarding.srs.sender_classes": "Sender addresses SRS rewrites",
    "reports.pflogsumm.trigger": "Mail log summary report",
    "reports.pflogsumm.recipient": "Mail log summary recipients",
    "reports.pflogsumm.sender": "Mail log summary sender",
    "reports.logwatch.interval": "Logwatch report interval",
    "reports.logwatch.recipient": "Logwatch report recipients",
    "reports.logwatch.sender": "Logwatch report sender",
    "reports.recipient": "Report recipient (all reports)",
    "reports.sender": "Report sender (all reports)",
    "logs.rotation.interval": "Log rotation interval",
    "logs.rotation.count": "Rotated log files kept",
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
