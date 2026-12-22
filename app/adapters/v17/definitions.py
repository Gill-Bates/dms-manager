#!/usr/bin/env python3
#
# app/adapters/v17/definitions.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""DMS 17 variable definitions: service switches and the function profile of the start set."""

from __future__ import annotations

SERVICE_ENV: dict[str, str] = {
    "rspamd": "ENABLE_RSPAMD",
    "opendkim": "ENABLE_OPENDKIM",
    "opendmarc": "ENABLE_OPENDMARC",
    "policyd_spf": "ENABLE_POLICYD_SPF",
    "amavis": "ENABLE_AMAVIS",
    "spamassassin": "ENABLE_SPAMASSASSIN",
    "postgrey": "ENABLE_POSTGREY",
    "clamav": "ENABLE_CLAMAV",
    "fail2ban": "ENABLE_FAIL2BAN",
    "imap": "ENABLE_IMAP",
    "pop3": "ENABLE_POP3",
    "managesieve": "ENABLE_MANAGESIEVE",
    "fetchmail": "ENABLE_FETCHMAIL",
    "getmail": "ENABLE_GETMAIL",
}
STARTING_PROPOSAL_ENV: dict[str, str] = {
    "ENABLE_RSPAMD": "1",
    "ENABLE_RSPAMD_VALKEY": "1",
    "ENABLE_AMAVIS": "0",
    "ENABLE_SPAMASSASSIN": "0",
    "ENABLE_OPENDKIM": "0",
    "ENABLE_OPENDMARC": "0",
    "ENABLE_POLICYD_SPF": "0",
    "ENABLE_POSTGREY": "0",
    "ENABLE_CLAMAV": "0",
    "ENABLE_FETCHMAIL": "0",
    "ENABLE_GETMAIL": "0",
    "ENABLE_POP3": "0",
    "ENABLE_MANAGESIEVE": "0",
    "RSPAMD_GREYLISTING": "0",
    "RSPAMD_LEARN": "0",
}
# Postfix SMTP and submission have no ENABLE switch; IMAP is required unless the start set disables it.
CORE_SERVICES = ("smtp", "submission", "imap")
MONITORED_SERVICES = ("rspamd",)
SERVICE_NAMES = ("smtp", "submission", *SERVICE_ENV, "srs")
# Service to the Supervisord program of the pinned DMS 17.0.0 that runs it (the executor's DMS_PROGRAMS).
SERVICE_PROGRAM: dict[str, str] = {
    "rspamd": "rspamd",
    "opendkim": "opendkim",
    "opendmarc": "opendmarc",
    "amavis": "amavis",
    "postgrey": "postgrey",
    "clamav": "clamav",
    "fail2ban": "fail2ban",
    "fetchmail": "fetchmail",
    "getmail": "getmail",
    "srs": "postsrsd",
}
# Services DMS does not run as a program of their own, to the program they run inside.
SERVICE_PARENT_PROGRAM: dict[str, str] = {
    "policyd_spf": "postfix",
    "spamassassin": "amavis",
    "pop3": "dovecot",
    "managesieve": "dovecot",
}
PROGRAM_CHECK_PREFIX = "program:"
