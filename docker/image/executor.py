#!/usr/bin/env python3
#
# docker/image/executor.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Privileged_Executor of the unified image: root, one Unix socket, a fixed Operation_Catalog.

It runs no shell command line: only fixed programs (`supervisorctl`, `postconf`, wrapper scripts) with fixed arguments.
Start values reach DMS through a validated copy: staging file (manager-owned) to root-owned active file.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import fnmatch
import hashlib
import ipaddress
import json
import logging
import math
import os
import pwd
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import pristine
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from gillbates_logging import LineLog

from app.adapters.formats.accounts import ACCOUNTS_FORMAT
from app.adapters.formats.base import CONTROL_CHARACTERS, ConfigFormatError
from app.adapters.formats.quotas import QUOTAS_FORMAT
from app.adapters.formats.regexp import REGEXP_FORMAT
from app.adapters.formats.virtual import VIRTUAL_FORMAT
from app.adapters.v17.start_probe import RunningObservation, observe_message_size_limit
from app.adapters.v17.start_set import ALLOWED_VARIABLES, DMS_MANAGED_MOUNT, TLS_MOUNT, render_start_set
from app.adapters.version_declaration import SHIPPED_RELEASE
from app.config import inplace
from app.provisioning.tls import CERT_FILE, KEY_FILE, observe_pair

log = logging.getLogger("dms-executor")
LOG_LEVEL_ENV = "DMS_MANAGER_LOG_LEVEL"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

MANAGER_UID = 10001
MAX_REQUEST_BYTES = 16384
MAX_STAGED_BYTES = 1024
MAX_TLS_BYTES = 65536
MAX_MANAGED_BYTES = inplace.MAX_BYTES
QUOTAS_FILE = "dovecot-quotas.cf"
TLS_PENDING_FILE = ".tls-pair-pending.json"
RESTORE_MARKER_FILE = ".dms-restore-needed"
# The closed set of install-managed targets, each with the parser of the format DMS reads.
MANAGED_FORMATS = {
    "postfix-accounts.cf": ACCOUNTS_FORMAT,
    "postfix-virtual.cf": VIRTUAL_FORMAT,
    "postfix-regexp.cf": REGEXP_FORMAT,
    QUOTAS_FILE: QUOTAS_FORMAT,
}
CONNECTION_TIMEOUT = 5.0
# Programs of dms-services.conf that supervisord can show; the image's own programs are never listed.
DMS_PROGRAMS = (
    "mailserver",
    "cron",
    "rsyslog",
    "fail2ban",
    "opendkim",
    "opendmarc",
    "dovecot",
    "clamav",
    "postgrey",
    "amavis",
    "rspamd",
    "rspamd-valkey",
    "fetchmail",
    "postfix",
    "changedetector",
    "postsrsd",
    "update-check",
    "mta-sts-daemon",
    "getmail",
    "saslauthd_ldap",
    "saslauthd_rimap",
)
_BUSY_STATES = frozenset({"RUNNING", "STARTING", "BACKOFF", "STOPPING"})
_STATUS_LINE = re.compile(r"^(\S+)\s+([A-Z]+)\b")
# The closed set of states `supervisorctl status` prints; anything else is not passed on.
SUPERVISOR_STATES = frozenset({"STOPPED", "STARTING", "RUNNING", "BACKOFF", "STOPPING", "EXITED", "FATAL", "UNKNOWN"})
READ_STATE_AREAS = (
    "dms",
    "clamav",
    "message_size",
    "services",
    "fail2ban",
    "rspamd",
    "spam_lists",
    "postfix",
    "srs",
    "dovecot",
    "reports",
    "tls",
)
# Per operation: what this code itself starts and opens (enforced); effects of DMS functions are measured elsewhere.
OPERATION_CATALOG: dict[str, dict[str, Any]] = {
    "start-dms": {
        "programs": ["supervisorctl start mailserver", "supervisorctl status mailserver"],
        "opens_paths": ["<data>/setup-complete (lstat)", "<run>/dms-failure.json (unlink)"],
    },
    "read-state": {
        "programs": [
            "supervisorctl status",
            "postconf -h smtpd_recipient_restrictions",
            "rspamadm configdump greylist",
            "rspamadm configdump settings",
            "postconf -h <the parameters of POSTFIX_PARAMETERS>",
            "postconf -h <the parameters of SRS_PARAMETERS>",
            "supervisorctl status (the cron program of the reports area)",
        ],
        "opens_paths": [
            "<run>/dms-failure.json (read)",
            "the ClamAV files of CLAMAV_OBSERVED (read)",
            "tcp 127.0.0.1:25 (EHLO, QUIT)",
            "tcp 127.0.0.1:10023 (connect, close)",
            "the Dovecot Sieve files of RSPAMD_OBSERVED (read)",
            "<tls>/fullchain.pem, privkey.pem (read, tls area)",
            "the Dovecot quota file POSTFIX_QUOTA_CONF (read)",
            "the postsrsd defaults file SRS_DEFAULTS_FILE (read)",
            "tcp 127.0.0.1:10001 and 127.0.0.1:10002 (connect, close)",
            "tcp 127.0.0.1:995 and 127.0.0.1:4190 (connect, close)",
            "the logrotate files, report cron files and logwatch.conf of REPORTS_* (read)",
        ],
    },
    "read-services": {
        "programs": ["supervisorctl status"],
        "opens_paths": [],
    },
    "apply-start-settings": {
        "programs": [
            "supervisorctl status",
            "/opt/dms-image/wrappers/clamav-on",
            "/opt/dms-image/wrappers/clamav-off",
            "/opt/dms-image/wrappers/postgrey-on",
            "/opt/dms-image/wrappers/postgrey-off",
            "/opt/dms-image/wrappers/fail2ban-on",
            "/opt/dms-image/wrappers/fail2ban-off",
            "/opt/dms-image/wrappers/rspamd-apply",
            "/opt/dms-image/wrappers/postfix-apply",
            "/opt/dms-image/wrappers/srs-apply",
            "/opt/dms-image/wrappers/dovecot-apply",
            "/opt/dms-image/wrappers/reports-apply",
        ],
        "opens_paths": ["<staging>/<NAME> (read)", "<managed>/start/<NAME> (replace)", "the monitored paths (read)"],
    },
    "install-tls": {
        "programs": [],
        "opens_paths": [
            "<data>/executor-staging/tls/fullchain.pem, privkey.pem (read)",
            "<tls>/fullchain.pem, privkey.pem (replace)",
        ],
    },
    "install-dkim-key": {
        "programs": ["supervisorctl signal SIGHUP rspamd"],
        "opens_paths": [
            "<managed>/dkim-staging/<domain>-<selector>.private (read)",
            "<dms-config>/rspamd/dkim/<domain>-<selector>.private, .public.dns.txt (create, never replace)",
        ],
    },
    "set-dkim-selector": {
        "programs": ["supervisorctl signal SIGHUP rspamd"],
        "opens_paths": [
            "<dms-config>/rspamd/dkim/<domain>-<selector>.private (lstat)",
            "<dms-config>/rspamd/dkim_selectors.map or its link target <managed>/rspamd/dkim_selectors.map (replace)",
        ],
    },
    "set-spam-rules": {
        "programs": ["/opt/dms-image/wrappers/rspamd-lists-apply", "rspamadm configdump multimap"],
        "opens_paths": [
            "<data>/executor-staging/spam/rules.json (read)",
            "<managed>/rspamd/manager-lists.json, manager-multimap.conf (replace)",
            "<managed>/rspamd/maps/manager-<list>-<kind>.map (replace)",
            "/etc/rspamd/local.d/multimap.conf (replaced by the wrapper)",
        ],
    },
    "train-spam": {
        "programs": ["rspamc stat", "rspamc learn_spam", "rspamc learn_ham"],
        "opens_paths": ["<data>/executor-staging/spam/message.eml (read)", "tcp 127.0.0.1:11334 (rspamc)"],
    },
    "install-managed": {
        "programs": [],
        "opens_paths": [
            "<data>/executor-staging/managed/<NAME> (read)",
            "<managed>/<NAME> (replace; dovecot-quotas.cf rewritten in place)",
            "<managed>/.dovecot-quotas.cf.pending (recovery record)",
        ],
    },
}
CLAMAV_VARIABLE = "ENABLE_CLAMAV"
POSTGREY_VARIABLE = "ENABLE_POSTGREY"
RSPAMD_VARIABLE = "ENABLE_RSPAMD"
AMAVIS_VARIABLE = "ENABLE_AMAVIS"
FAIL2BAN_VARIABLE = "ENABLE_FAIL2BAN"
FAIL2BAN_SOCKET = "/var/run/fail2ban/fail2ban.sock"
GROUP_FIELDS = 4
# Switch variable to its wrapper pair (on, off) and the supervisord program the pair starts and stops.
HANDLERS: dict[str, tuple[str, str, str]] = {
    CLAMAV_VARIABLE: ("clamav-on", "clamav-off", "clamav"),
    POSTGREY_VARIABLE: ("postgrey-on", "postgrey-off", "postgrey"),
    FAIL2BAN_VARIABLE: ("fail2ban-on", "fail2ban-off", "fail2ban"),
}
# Convergent wrapper to the variables it reads (with the DMS default of an absent file) and the program it restarts.
RSPAMD_WRAPPER = "rspamd-apply"
POSTFIX_WRAPPER = "postfix-apply"
SRS_WRAPPER = "srs-apply"
DOVECOT_WRAPPER = "dovecot-apply"
REPORTS_WRAPPER = "reports-apply"
CONVERGENT: dict[str, tuple[dict[str, str], str]] = {
    RSPAMD_WRAPPER: (
        {
            "RSPAMD_GREYLISTING": "0",
            "RSPAMD_LEARN": "0",
            "MOVE_SPAM_TO_JUNK": "1",
            "RSPAMD_CHECK_AUTHENTICATED": "0",
            "RSPAMD_HFILTER": "1",
            "RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE": "6",
            "MARK_SPAM_AS_READ": "0",
        },
        "rspamd",
    ),
    POSTFIX_WRAPPER: (
        {
            "SPOOF_PROTECTION": "0",
            "TLS_LEVEL": "modern",
            "ENABLE_DNSBL": "0",
            "POSTSCREEN_ACTION": "enforce",
            "POSTFIX_MESSAGE_SIZE_LIMIT": "10240000",
            "POSTFIX_MAILBOX_SIZE_LIMIT": "0",
            "DEFAULT_RELAY_HOST": "",
            "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME": "0",
        },
        "postfix",
    ),
    SRS_WRAPPER: ({"ENABLE_SRS": "0", "SRS_EXCLUDE_DOMAINS": "", "SRS_SENDER_CLASSES": "envelope_sender"}, "postsrsd"),
    DOVECOT_WRAPPER: ({"ENABLE_POP3": "0", "ENABLE_MANAGESIEVE": "0"}, "dovecot"),
    # The wrapper restarts nothing; "cron" is the program that has to stay RUNNING because it picks the files up.
    REPORTS_WRAPPER: (
        {
            "LOGROTATE_INTERVAL": "weekly",
            "LOGROTATE_COUNT": "4",
            "PFLOGSUMM_TRIGGER": "",
            "PFLOGSUMM_RECIPIENT": "",
            "PFLOGSUMM_SENDER": "",
            "LOGWATCH_INTERVAL": "none",
            "LOGWATCH_RECIPIENT": "",
            "LOGWATCH_SENDER": "",
            "REPORT_RECIPIENT": "",
            "REPORT_SENDER": "",
        },
        "cron",
    ),
}
WRAPPER_NAMES = frozenset(
    (*(name for on, off, _ in HANDLERS.values() for name in (on, off)), *CONVERGENT),
)
# A convergent wrapper is its own counter: after the previous value files are back, the same call converges again.
COUNTER_WRAPPER = {
    **{name: counter for on, off, _ in HANDLERS.values() for name, counter in ((on, off), (off, on))},
    **{name: name for name in CONVERGENT},
}
WRAPPER_PROGRAM = {
    **{name: program for on, off, program in HANDLERS.values() for name in (on, off)},
    **{name: program for name, (_, program) in CONVERGENT.items()},
}
RSPAMD_GREYLIST_CONF = "/etc/rspamd/local.d/greylist.conf"
RSPAMD_HFILTER_CONF = "/etc/rspamd/local.d/hfilter_group.conf"
RSPAMD_SIEVE_CONF = "/etc/dovecot/conf.d/90-sieve.conf"
RSPAMD_IMAP_CONF = "/etc/dovecot/conf.d/20-imap.conf"
RSPAMD_SIEVE_PIPE = "/usr/lib/dovecot/sieve-pipe"
RSPAMD_SIEVE_AFTER = "/usr/lib/dovecot/sieve-global/after"
RSPAMD_CONFIGDUMP_TIMEOUT = 30
_CONFIGDUMP_ENABLED = re.compile(r"^\s*enabled\s*=\s*(true|false)\s*;?\s*$", re.MULTILINE)
_HFILTER_SCORE = re.compile(r"^\s*score\s*=\s*([0-9]{1,2})\s*;", re.MULTILINE)
_HFILTER_SCORE_MAX = 20
_AUTHENTICATED_SETTING = re.compile(r'^\s*"?authenticated"?\s*[=:]?\s*\{', re.MULTILINE)
POSTFIX_QUOTA_CONF = "/etc/dovecot/conf.d/90-quota.conf"
REJECT_UNKNOWN_HOSTNAME_RESTRICTION = "reject_unknown_client_hostname"
# Read-only `postconf -h` list of the Postfix observation; the answer has one line per name, in this order.
POSTFIX_PARAMETERS = (
    "smtpd_sender_login_maps",
    "mua_sender_restrictions",
    "tls_high_cipherlist",
    "postscreen_dnsbl_sites",
    "postscreen_dnsbl_action",
    "postscreen_greet_action",
    "postscreen_bare_newline_action",
    "mailbox_size_limit",
    "virtual_mailbox_limit",
    "relayhost",
    "dms_smtpd_sender_restrictions",
)
# The cipher lists `_setup_tls_level` of DMS v17.0.0 writes; a changed list makes the level readout unknown.
TLS_CIPHER_LISTS = {
    "modern": (
        "ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:"
        "ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305"
    ),
    "intermediate": (
        "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:ECDHE-ECDSA-AES128-GCM-SHA256:"
        "ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
        "ECDHE-ECDSA-AES128-SHA256:ECDHE-RSA-AES128-SHA256:ECDHE-RSA-AES256-SHA384:ECDHE-ECDSA-AES256-SHA384"
    ),
}
POSTFIX_CONFIGDUMP_TIMEOUT = 30
SRS_VARIABLE = "ENABLE_SRS"
SRS_DEFAULTS_FILE = "/etc/default/postsrsd"
SRS_KEYFILE_LINK = "/etc/postsrsd.secret"
SRS_KEYFILE_STATE = "/var/mail-state/etc-postsrsd.secret"
SRS_STATE_LINKS = ("/var/lib/postsrsd", "/var/mail-state/lib-postsrsd")
SRS_PORTS = (10001, 10002)
SRS_SENDER_MAP = "tcp:localhost:10001"
SRS_RECIPIENT_MAP = "tcp:localhost:10002"
SRS_SENDER_CLASS_VALUES = frozenset({"envelope_sender", "header_sender", "envelope_sender,header_sender"})
SRS_RECIPIENT_CLASSES = "envelope_recipient,header_recipient"
# The four canonical parameters `_setup_SRS` writes; the answer of `postconf -h` has one line per name, in this order.
SRS_PARAMETERS = (
    "sender_canonical_maps",
    "sender_canonical_classes",
    "recipient_canonical_maps",
    "recipient_canonical_classes",
)
_SRS_EXCLUDE_LINE = re.compile(r"^SRS_EXCLUDE_DOMAINS=(\S*)\s*$", re.MULTILINE)
REPORTS_LOGROTATE_FILES = tuple(f"/etc/logrotate.d/{name}" for name in ("maillog", "rspamd", "fail2ban"))
REPORTS_PFLOGSUMM_CRON = "/etc/cron.daily/postfix-summary"
REPORTS_LOGWATCH_CRON = {"daily": "/etc/cron.daily/logwatch", "weekly": "/etc/cron.weekly/logwatch"}
REPORTS_LOGWATCH_CONF = "/etc/logwatch/conf/logwatch.conf"
REPORTS_CLAM_UPDATE_CONF = "/etc/logwatch/conf/logfiles/clam-update.conf"
_ROTATE_COUNT = re.compile(r"^[ \t]*rotate[ \t]+([0-9]+)[ \t]*$", re.MULTILINE)
_ROTATE_INTERVAL = re.compile(r"^[ \t]*(daily|weekly|monthly)[ \t]*$", re.MULTILINE)
_POSTROTATE = re.compile(r"^[ \t]*postrotate[ \t]*$", re.MULTILINE)
_PFLOGSUMM_CRON_LINE = re.compile(r"^/usr/local/bin/report-pflogsumm-yesterday (\S+) (\S+) (\S+)[ \t]*$", re.MULTILINE)
_PFLOGSUMM_ROTATE_LINE = re.compile(r"^[ \t]*/usr/local/bin/postfix-summary (\S+) (\S+) (\S+)[ \t]*$", re.MULTILINE)
_LOGWATCH_CRON_LINE = re.compile(r"^/usr/sbin/logwatch .*--mailto (\S+)[ \t]*$", re.MULTILINE)
_LOGWATCH_MAIL_FROM = re.compile(r"^[ \t]*MailFrom[ \t]*=[ \t]*(\S+)[ \t]*$", re.MULTILINE)
_LOGWATCH_MAILER = re.compile(r"^[ \t]*Mailer[ \t]*=", re.MULTILINE)
POSTGREY_FRAGMENT = "check_policy_service inet:127.0.0.1:10023"
POSTGREY_PORT = 10023
# State field to the port that proves the Dovecot protocol is served.
DOVECOT_PORTS = {"pop3": 995, "managesieve": 4190}
WRAPPER_TIMEOUT = 300
WRAPPER_OUTPUT_LIMIT = 4000
SMTP_HOST = "127.0.0.1"
MONITORED_FILE_LIMIT = 2 * 1024 * 1024
# Effect_Bound, measured side: what the wrappers may touch. Everything else that changes is a deviation.
MONITORED_TREES = (
    "/etc/amavis",
    "/etc/clamav",
    "/etc/cron.d",
    "/etc/cron.daily",
    "/etc/cron.weekly",
    "/etc/dovecot",
    "/etc/fail2ban",
    "/etc/logrotate.d",
    "/etc/logwatch",
    "/etc/opendkim",
    "/etc/opendmarc",
    "/etc/postfix",
    "/etc/rspamd",
    "/etc/supervisor",
    "/usr/lib/dovecot/sieve-global",
    "/usr/lib/dovecot/sieve-pipe",
    SHIPPED_RELEASE.config_root,
)
MONITORED_FILES = (
    "/etc/dms-settings",
    "/root/.bashrc",
    "/etc/default/postgrey",
    SRS_DEFAULTS_FILE,
    SRS_KEYFILE_STATE,
    "/etc/passwd",
    "/etc/shadow",
    "/etc/group",
    "/etc/gshadow",
    "/etc/group-",
    "/etc/gshadow-",
)
MONITORED_LINKS = (
    "/var/lib/clamav",
    "/var/mail-state/lib-clamav",
    "/var/lib/postgrey",
    "/var/mail-state/lib-postgrey",
    "/var/lib/fail2ban",
    "/var/mail-state/lib-fail2ban",
    SRS_KEYFILE_LINK,
    *SRS_STATE_LINKS,
)
CLAMAV_COMMON_CHANGES = (
    "/etc/dms-settings",
    "/root/.bashrc",
    "/etc/amavis/conf.d/61-dms_auto_generated",
    "/etc/rspamd/local.d/antivirus.conf",
    "/etc/cron.d/clamav-freshclam",
    "/etc/logrotate.d/clamav-*",
    "/etc/group",
    "/etc/gshadow",
    "/etc/group-",
    "/etc/gshadow-",
)
POSTGREY_COMMON_CHANGES = ("/etc/dms-settings", "/root/.bashrc", "/etc/postfix/main.cf")
FAIL2BAN_COMMON_CHANGES = ("/etc/dms-settings", "/root/.bashrc", "/etc/logrotate.d/fail2ban")
EXPECTED_CHANGES = {
    "fail2ban-on": (
        *FAIL2BAN_COMMON_CHANGES,
        "/etc/fail2ban/fail2ban.local",
        "/etc/fail2ban/jail.d/user-jail.local",
        "/etc/fail2ban/action.d/nftables-common.local",
        "/etc/fail2ban/filter.d/custom.conf",
        "/var/lib/fail2ban",
        "/var/mail-state/lib-fail2ban",
    ),
    "fail2ban-off": FAIL2BAN_COMMON_CHANGES,
    "clamav-on": (*CLAMAV_COMMON_CHANGES, "/var/lib/clamav", "/var/mail-state/lib-clamav"),
    "clamav-off": CLAMAV_COMMON_CHANGES,
    "postgrey-on": (
        *POSTGREY_COMMON_CHANGES,
        "/etc/default/postgrey",
        "/var/lib/postgrey",
        "/var/mail-state/lib-postgrey",
    ),
    # The edits of /etc/default/postgrey and the state link are kept after OFF, so a repeated switch stays idempotent.
    "postgrey-off": POSTGREY_COMMON_CHANGES,
    # All eight keys share main.cf, so it is allowed as a file; the observation checks each parameter.
    POSTFIX_WRAPPER: (
        "/etc/dms-settings",
        "/root/.bashrc",
        "/etc/postfix/main.cf",
        "/etc/postfix/relayhost_map",
        "/etc/dovecot/conf.d/10-ssl.conf",
        POSTFIX_QUOTA_CONF,
    ),
    # The secret is created once and reused, so an OFF run changes none of the state paths.
    SRS_WRAPPER: (
        "/etc/dms-settings",
        "/root/.bashrc",
        "/etc/postfix/main.cf",
        SRS_DEFAULTS_FILE,
        SRS_KEYFILE_LINK,
        SRS_KEYFILE_STATE,
        *SRS_STATE_LINKS,
    ),
    DOVECOT_WRAPPER: (
        "/etc/dms-settings",
        "/root/.bashrc",
        "/etc/dovecot/dovecot.conf",
        "/etc/dovecot/conf.d/10-master.conf",
        "/etc/dovecot/conf.d/20-managesieve.conf",
    ),
    # Both logwatch files are rebuilt from the image copy and then appended to, so every run may rewrite them.
    REPORTS_WRAPPER: (
        "/etc/dms-settings",
        "/root/.bashrc",
        "/etc/logrotate.d/maillog",
        "/etc/logrotate.d/rspamd",
        "/etc/logrotate.d/fail2ban",
        REPORTS_PFLOGSUMM_CRON,
        *REPORTS_LOGWATCH_CRON.values(),
        REPORTS_LOGWATCH_CONF,
        REPORTS_CLAM_UPDATE_CONF,
    ),
    RSPAMD_WRAPPER: (
        "/etc/dms-settings",
        "/root/.bashrc",
        RSPAMD_GREYLIST_CONF,
        RSPAMD_HFILTER_CONF,
        "/etc/rspamd/local.d/settings.conf",
        RSPAMD_SIEVE_CONF,
        RSPAMD_IMAP_CONF,
        f"{RSPAMD_SIEVE_PIPE}/*",
        f"{RSPAMD_SIEVE_AFTER}/*",
    ),
}
_ANTIVIRUS_ENABLED = re.compile(r"^enabled\s*=\s*(true|false)\s*;?\s*$", re.MULTILINE)
_BYPASS_LINE = "@bypass_virus_checks_maps = (1);"
RESIDENT_GROUP = "clamav"
RSPAMD_USER = "_rspamd"
DKIM_STAGING_DIR = "dkim-staging"
DKIM_SELECTOR_MAP = "dkim_selectors.map"
DKIM_MAP_LINK_TARGET = f"../managed/rspamd/{DKIM_SELECTOR_MAP}"
MAX_DKIM_KEY_BYTES = 8192
SPAM_STAGING_DIR = "spam"
SPAM_RULES_STAGED = "rules.json"
SPAM_MESSAGE_STAGED = "message.eml"
SPAM_LISTS_FILE = "manager-lists.json"
SPAM_FRAGMENT_FILE = "manager-multimap.conf"
SPAM_MAPS_DIR = "maps"
MAX_SPAM_RULES_BYTES = 262144
MAX_SPAM_ENTRIES = 1000
MAX_TRAIN_BYTES = 1048576
SPAM_SCORE_LIMIT = 50
SPAM_LISTS = ("allow", "block")
SPAM_KINDS = ("sender", "domain", "ip")
SPAM_DEFAULT_SCORES = {"allow": -10, "block": 10}
RSPAMC_TIMEOUT = 60
_SPAM_SENDER = re.compile(r"[a-z0-9._%+'-]{1,64}@[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_SPAM_SYMBOL = re.compile(r"\bMANAGER_(?:ALLOW|BLOCK)_(?:SENDER|DOMAIN|IP)\b")
DKIM_KEY_BITS = range(1024, 4097)
RELOAD_RSPAMD_TIMEOUT = 30
_DKIM_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_DKIM_SELECTOR = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class RefusedError(Exception):
    """A request that is turned away; the text goes back to the caller, with measured data when a step ran."""

    def __init__(self, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.data = data


class TLSRollbackError(RefusedError):
    """The active TLS pair could not be restored; keep the validated staged pair for recovery."""


@dataclass(frozen=True)
class Paths:
    """Every path the executor opens itself; tests point them below a temporary directory."""

    run_dir: Path = Path("/run/dms-executor")
    managed_dir: Path = Path(DMS_MANAGED_MOUNT)
    data_dir: Path = Path("/var/lib/dms-manager")
    pristine_dir: Path = Path("/opt/dms-image/pristine")
    config_root: Path = Path("/")
    pristine_owner: int = 0
    tls_dir: Path = Path(TLS_MOUNT)
    tls_group: int = 0
    managed_group: int = MANAGER_UID
    dms_config_dir: Path = Path(DMS_MANAGED_MOUNT).parent

    @property
    def socket(self) -> Path:
        return self.run_dir / "executor.sock"

    @property
    def failure_state(self) -> Path:
        return self.run_dir / "dms-failure.json"

    @property
    def restore_marker(self) -> Path:
        """Durable restore need: in the root-owned TLS directory, which the manager cannot write."""
        return self.tls_dir / RESTORE_MARKER_FILE

    @property
    def staging(self) -> Path:
        return self.data_dir / "executor-staging" / "start"

    @property
    def tls_staging(self) -> Path:
        return self.data_dir / "executor-staging" / "tls"

    @property
    def managed_staging(self) -> Path:
        return self.data_dir / "executor-staging" / "managed"

    @property
    def spam_staging(self) -> Path:
        return self.data_dir / "executor-staging" / SPAM_STAGING_DIR

    @property
    def active(self) -> Path:
        return self.managed_dir / "start"

    @property
    def setup_marker(self) -> Path:
        return self.data_dir / "setup-complete"


class Supervisor(Protocol):
    """The three supervisord calls the executor can make; nothing else reaches the control socket."""

    def status(self, program: str | None = None) -> str: ...

    def start_mailserver(self) -> int: ...


class SupervisorCtl:
    """`supervisorctl` with literal argument lists; the program name of `status` comes from DMS_PROGRAMS only."""

    def status(self, program: str | None = None) -> str:
        if program is None:
            return subprocess.run(
                ["/usr/bin/supervisorctl", "-c", "/etc/supervisor/supervisord.conf", "status"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            ).stdout
        if program != "mailserver":
            message = f"{program} cannot be queried alone"
            raise ValueError(message)
        return subprocess.run(
            ["/usr/bin/supervisorctl", "-c", "/etc/supervisor/supervisord.conf", "status", "mailserver"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).stdout

    def start_mailserver(self) -> int:
        try:
            done = subprocess.run(
                ["/usr/bin/supervisorctl", "-c", "/etc/supervisor/supervisord.conf", "start", "mailserver"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return 124
        return done.returncode


def parse_status(text: str) -> dict[str, str]:
    """`supervisorctl status` output to program name and state, for the listed DMS programs only."""
    states: dict[str, str] = {}
    for line in text.splitlines():
        match = _STATUS_LINE.match(line)
        if match and match.group(1) in DMS_PROGRAMS:
            states[match.group(1)] = match.group(2)
    return states


@dataclass(frozen=True)
class WrapperRun:
    exit_code: int
    output: str


class Wrappers(Protocol):
    """Runs one of the fixed handler wrappers of WRAPPER_NAMES; no other program is reachable through it."""

    def run(self, name: str) -> WrapperRun: ...


class SubprocessWrappers:
    """The wrappers as root-owned scripts without arguments; the environment keeps the `NAME__FILE` pointers."""

    def run(self, name: str) -> WrapperRun:
        if name not in WRAPPER_NAMES:
            message = f"{name} is not a wrapper"
            raise ValueError(message)
        options: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": WRAPPER_TIMEOUT,
            "cwd": "/",
            "stdin": subprocess.DEVNULL,
        }
        try:
            match name:
                case "clamav-on":
                    done = subprocess.run(["/opt/dms-image/wrappers/clamav-on"], check=False, **options)
                case "clamav-off":
                    done = subprocess.run(["/opt/dms-image/wrappers/clamav-off"], check=False, **options)
                case "rspamd-apply":
                    done = subprocess.run(["/opt/dms-image/wrappers/rspamd-apply"], check=False, **options)
                case "postfix-apply":
                    done = subprocess.run(["/opt/dms-image/wrappers/postfix-apply"], check=False, **options)
                case "srs-apply":
                    done = subprocess.run(["/opt/dms-image/wrappers/srs-apply"], check=False, **options)
                case "dovecot-apply":
                    done = subprocess.run(["/opt/dms-image/wrappers/dovecot-apply"], check=False, **options)
                case "reports-apply":
                    done = subprocess.run(["/opt/dms-image/wrappers/reports-apply"], check=False, **options)
                case "postgrey-on":
                    done = subprocess.run(["/opt/dms-image/wrappers/postgrey-on"], check=False, **options)
                case "postgrey-off":
                    done = subprocess.run(["/opt/dms-image/wrappers/postgrey-off"], check=False, **options)
                case "fail2ban-on":
                    done = subprocess.run(["/opt/dms-image/wrappers/fail2ban-on"], check=False, **options)
                case "fail2ban-off":
                    done = subprocess.run(["/opt/dms-image/wrappers/fail2ban-off"], check=False, **options)
                case _:
                    message = f"{name} has no wrapper script"
                    raise ValueError(message)
        except subprocess.TimeoutExpired:
            return WrapperRun(124, f"{name} timed out after {WRAPPER_TIMEOUT} s")
        return WrapperRun(done.returncode, (done.stdout + done.stderr)[-WRAPPER_OUTPUT_LIMIT:])


@dataclass(frozen=True)
class Monitor:
    """Reads the watched paths and groups; `root` moves every absolute path below a test directory."""

    root: Path = Path("/")
    trees: Sequence[str] = MONITORED_TREES
    files: Sequence[str] = MONITORED_FILES
    links: Sequence[str] = MONITORED_LINKS

    def real(self, logical: str) -> Path:
        return self.root / logical.lstrip("/")

    def snapshot(self) -> dict[str, str]:
        """Logical path to its type, uid, gid, mode and content digest or link target; an absent path has no entry."""
        found: dict[str, str] = {}
        for tree in self.trees:
            for current, directories, names in os.walk(self.real(tree), followlinks=False):
                for entry in (*directories, *names):
                    self._record(found, Path(current) / entry)
        for logical in (*self.files, *self.links):
            self._record(found, self.real(logical))
        return found

    def _record(self, found: dict[str, str], path: Path) -> None:
        logical = "/" + path.relative_to(self.root).as_posix()
        try:
            info = os.lstat(path)
        except OSError:
            return
        if stat.S_ISLNK(info.st_mode):
            found[logical] = f"link:{info.st_uid}:{info.st_gid}:{path.readlink()}"
        elif stat.S_ISDIR(info.st_mode):
            found[logical] = f"dir:{_owner(info)}"
        elif stat.S_ISREG(info.st_mode):
            found[logical] = f"file:{_owner(info)}:{_digest(path, info.st_size)}"
        else:
            found[logical] = f"special:{stat.S_IFMT(info.st_mode):o}:{_owner(info)}"

    def groups(self) -> dict[str, list[str]]:
        """Group name to its sorted member list, from /etc/group."""
        try:
            text = self.real("/etc/group").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return {}
        groups: dict[str, list[str]] = {}
        for line in text.splitlines():
            fields = line.split(":")
            if len(fields) == GROUP_FIELDS:
                groups[fields[0]] = sorted(member for member in fields[3].split(",") if member)
        return groups


def _owner(info: os.stat_result) -> str:
    return f"{info.st_uid}:{info.st_gid}:{stat.S_IMODE(info.st_mode):o}"


def _digest(path: Path, size: int) -> str:
    """Streams the complete content; a file over the limit is reported as not checkable, never hashed in part."""
    if size > MONITORED_FILE_LIMIT:
        return f"unchecked:{size}"
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        return "unreadable"
    return digest.hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Executor:
    """The operations; the socket server below only transports requests to `handle`."""

    paths: Paths = field(default_factory=Paths)
    allowed_uids: frozenset[int] = frozenset({0, MANAGER_UID})
    staging_owner: int = MANAGER_UID
    active_owner: int = 0
    supervisor: Supervisor = field(default_factory=SupervisorCtl)
    wrappers: Wrappers = field(default_factory=SubprocessWrappers)
    monitor: Monitor = field(default_factory=Monitor)
    observe_size: Callable[[], RunningObservation] = field(default=partial(observe_message_size_limit, SMTP_HOST))
    # Read-only probes of the services area; tests replace them.
    read_restrictions: Callable[[], str | None] = field(default_factory=lambda: _postfix_restrictions)
    read_configdump: Callable[[str], str | None] = field(default_factory=lambda: _rspamd_configdump)
    read_postconf: Callable[[], dict[str, str] | None] = field(default_factory=lambda: postconf_values)
    read_srs: Callable[[], dict[str, str] | None] = field(default_factory=lambda: srs_values)
    port_open: Callable[[int], bool] = field(default_factory=lambda: _port_open)
    # Fail2ban seams: the NET_ADMIN capability of this process and a connection to the server socket.
    net_admin: Callable[[], bool] = field(default_factory=lambda: _has_net_admin)
    socket_open: Callable[[Path], bool] = field(default_factory=lambda: _socket_open)
    # DKIM seams: the `_rspamd` account and the Rspamd configuration reload; tests replace them.
    rspamd_ids: Callable[[], tuple[int, int]] = field(default_factory=lambda: _rspamd_ids)
    reload_rspamd: Callable[[], bool] = field(default_factory=lambda: _reload_rspamd)
    # Anti-spam seams: the lists wrapper, the Rspamd controller counters and the training call; tests replace them.
    run_lists_wrapper: Callable[[], WrapperRun] = field(default_factory=lambda: _run_lists_wrapper)
    read_learned: Callable[[], tuple[int, int] | None] = field(default_factory=lambda: _rspamc_learned)
    learn: Callable[[str, bytes], bool] = field(default_factory=lambda: _rspamc_learn)
    # Test seam: called after the staged text was read and before it is written, to model a swap in that window.
    after_read: Callable[[], None] | None = None
    # Set when the quota file recovery failed; start-dms and quota writes refuse until it is proven again.
    quota_recovery_blocked: str | None = None
    tls_recovery_blocked: str | None = None

    def handle(self, caller_uid: int, request: object) -> dict[str, Any]:
        """One request in, one answer out; a refusal restores the previous state or names what it could not restore."""
        if caller_uid not in self.allowed_uids:
            return {"ok": False, "error": f"caller uid {caller_uid} is not allowed"}
        try:
            operation, params = _parse_request(request)
            result = self._dispatch(operation, params)
        except RefusedError as refusal:
            answer: dict[str, Any] = {"ok": False, "error": str(refusal)}
            if refusal.data is not None:
                answer["data"] = refusal.data
            return answer
        except OSError as error:
            log.exception("operation failed")
            return {"ok": False, "error": f"operation failed: {error.strerror or error}"}
        return {"ok": True, "result": result}

    def _dispatch(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if operation == "start-dms":
            _no_params(params)
            return self._start_dms()
        with_params: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "read-state": self._read_state,
            "apply-start-settings": self._apply_start_settings,
            "install-managed": self._install_managed,
            "install-dkim-key": self._install_dkim_key,
            "set-dkim-selector": self._set_dkim_selector,
            "set-spam-rules": self._set_spam_rules,
            "train-spam": self._train_spam,
        }
        if operation in with_params:
            return with_params[operation](params)
        if operation == "read-services":
            _no_params(params)
            return self._read_services()
        if operation == "install-tls":
            _no_params(params)
            return self._install_tls()
        message = f"unknown operation: {operation[:64]!r}"
        raise RefusedError(message)

    # --- start-dms -------------------------------------------------------------------------------------------

    def _start_dms(self) -> dict[str, Any]:
        info = _lstat(self.paths.setup_marker)
        if info is None or not stat.S_ISREG(info.st_mode):
            message = "the setup is not complete: no setup marker"
            raise RefusedError(message)
        self._require_quota_integrity()
        self._require_tls_integrity()
        states = parse_status(self.supervisor.status("mailserver"))
        if states.get("mailserver") in _BUSY_STATES:
            message = f"mailserver is already {states['mailserver']}"
            raise RefusedError(message)
        if _lstat(self.paths.failure_state) is not None or _lstat(self.paths.restore_marker) is not None:
            self._restore_pristine()
            try:
                self.paths.restore_marker.unlink(missing_ok=True)
            except OSError as error:
                message = f"the restore marker could not be removed ({_reason(error)})"
                raise RefusedError(message) from error
        # A failure state of an earlier abort must not be shown for the new start.
        with contextlib.suppress(FileNotFoundError):
            self.paths.failure_state.unlink()
        self._converge_spam_lists()
        exit_code = self.supervisor.start_mailserver()
        programs = parse_status(self.supervisor.status())
        if exit_code != 0 or programs.get("mailserver") != "RUNNING":
            reason = (
                f"supervisorctl start exited with {exit_code}" if exit_code != 0 else "it is not RUNNING afterwards"
            )
            message = f"mailserver did not start: {reason}"
            raise RefusedError(message, {"programs": programs})
        return {"programs": programs}

    def _restore_pristine(self) -> None:
        """DMS `_setup()` is not idempotent: after an abort its trees go back to the image state (ADR-005 3.6)."""
        try:
            handled = pristine.restore(self.paths.pristine_dir, self.paths.config_root, self.paths.pristine_owner)
        except (pristine.PristineError, OSError) as error:
            log.exception("pristine restore failed")
            message = "the configuration of the failed start could not be reset to the image state"
            raise RefusedError(message) from error
        log.info("restored the pristine trees %s", ", ".join(handled))

    # --- read-state ------------------------------------------------------------------------------------------

    def _read_state(self, params: dict[str, Any]) -> dict[str, Any]:
        keys = set(params)
        area = params.get("area")
        if area == "tls":
            hostname = params.get("hostname")
            if keys != {"area", "hostname"} or not isinstance(hostname, str) or not hostname:
                message = "read-state tls takes exactly the area and a hostname"
                raise RefusedError(message)
            return self._observe_tls(hostname)
        if keys != {"area"} or not isinstance(area, str) or area not in READ_STATE_AREAS:
            message = f"read-state takes exactly one area of {', '.join(READ_STATE_AREAS)}"
            raise RefusedError(message)
        observers = {
            "clamav": self._observe_clamav,
            "message_size": self._observe_message_size,
            "services": self._observe_postgrey,
            "fail2ban": self._observe_fail2ban,
            "rspamd": self._observe_rspamd,
            "spam_lists": self._observe_spam_lists,
            "postfix": self._observe_postfix,
            "srs": self._observe_srs,
            "dovecot": self._observe_dovecot,
            "reports": self._observe_reports,
        }
        if area in observers:
            return observers[area]()
        programs = parse_status(self.supervisor.status())
        return {
            "programs": programs,
            "dms_running": programs.get("mailserver") in _BUSY_STATES,
            "failure_state": self._failure_state(),
            "quota_recovery_blocked": self.quota_recovery_blocked,
            "tls_recovery_blocked": self.tls_recovery_blocked,
            "restore_pending": _lstat(self.paths.restore_marker) is not None,
        }

    def _read_services(self) -> dict[str, Any]:
        """Program name to Supervisord state for DMS_PROGRAMS only; no output text, no other program name."""
        programs = parse_status(self.supervisor.status())
        return {"programs": {name: state for name, state in programs.items() if state in SUPERVISOR_STATES}}

    def _observe_tls(self, hostname: str) -> dict[str, Any]:
        """Presence and pair check of the installed TLS files, read root-side; the private key never leaves."""
        answer: dict[str, Any] = {
            "cert_present": False,
            "key_present": False,
            "pair_valid": None,
            "hostname_match": None,
            "expired": None,
            "not_after": None,
            "error": None,
        }
        try:
            directory = os.open(self.paths.tls_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            answer["error"] = f"the TLS directory cannot be opened ({error.strerror})"
            return answer
        try:
            info = os.fstat(directory)
            if info.st_uid != self.active_owner or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                answer["error"] = "the TLS directory is not root-owned without group or other write access"
                return answer
            content = {name: self._read_tls_file(directory, name, answer) for name in (CERT_FILE, KEY_FILE)}
        finally:
            os.close(directory)
        answer["cert_present"] = content[CERT_FILE] is not None
        answer["key_present"] = content[KEY_FILE] is not None
        cert, key = content[CERT_FILE], content[KEY_FILE]
        if answer["error"] is not None or cert is None or key is None:
            return answer
        observed = observe_pair(cert, key, hostname)
        answer.update(
            pair_valid=observed.pair_valid,
            hostname_match=observed.hostname_match,
            expired=observed.expired,
            not_after=observed.not_after.isoformat() if observed.not_after else None,
            error=observed.error,
        )
        return answer

    def _read_tls_file(self, directory: int, name: str, answer: dict[str, Any]) -> bytes | None:
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as error:
            answer["error"] = f"{name} cannot be opened as a plain file ({error.strerror})"
            return None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != self.active_owner or info.st_nlink != 1:
                answer["error"] = f"{name} is not a plain root-owned file with one link"
                return None
            return os.read(descriptor, MAX_TLS_BYTES + 1)[:MAX_TLS_BYTES]
        finally:
            os.close(descriptor)

    def _observe_message_size(self) -> dict[str, Any]:
        """The SIZE announced in the EHLO answer of port 25; unknown unless the conversation is unambiguous."""
        observation = self.observe_size()
        return {
            "state": observation.state,
            "value": observation.value,
            "started_at": observation.started_at.isoformat(),
            "observed_at": observation.observed_at.isoformat(),
        }

    def _observe_clamav(self) -> dict[str, Any]:
        """Each ClamAV-related state for both targets; `enabled` is set only when every applicable check agrees."""
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        clamav = programs.get("clamav")
        files = self.monitor
        antivirus = _read_text(files.real("/etc/rspamd/local.d/antivirus.conf"))
        match = None if antivirus is None else _ANTIVIRUS_ENABLED.search(antivirus)
        amavis = _read_text(files.real("/etc/amavis/conf.d/61-dms_auto_generated"))
        members = files.groups().get(RESIDENT_GROUP, [])
        cron = files.real("/etc/cron.d/clamav-freshclam").is_file()
        logrotate = any(files.real("/etc/logrotate.d").glob("clamav-*"))
        restarted = [
            program
            for program, variable in (("rspamd", RSPAMD_VARIABLE), ("amavis", AMAVIS_VARIABLE))
            if self._active_value(variable) == "1"
        ]
        consumers_running = all(programs.get(program) == "RUNNING" for program in restarted)
        checks: dict[str, tuple[bool | None, bool | None]] = {
            "program": (None, None) if not dms_running else (clamav == "RUNNING", clamav not in _BUSY_STATES),
            "consumers": (None, None) if not dms_running else (consumers_running, consumers_running),
            "cron": (cron, not cron),
            "logrotate": (logrotate, not logrotate),
            "amavis_bypass": (None, None)
            if amavis is None
            else (amavis.splitlines().count(_BYPASS_LINE) == 0, amavis.splitlines().count(_BYPASS_LINE) == 1),
            "antivirus_conf": (None, None) if match is None else (match.group(1) == "true", match.group(1) == "false"),
            "rspamd_group": (None, None) if match is None else (RSPAMD_USER in members, RSPAMD_USER not in members),
        }
        enabled = _agreed(checks) if dms_running else None
        return {
            "enabled": enabled,
            "dms_running": dms_running,
            "program": clamav,
            "checks": {name: {"on": pair[0], "off": pair[1]} for name, pair in checks.items()},
            "started_at": started_at,
            "observed_at": _now(),
        }

    def _observe_postgrey(self) -> dict[str, Any]:
        """Postfix policy fragment, supervisord program and policy port; `enabled` only when all three agree."""
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        postgrey = programs.get("postgrey")
        restrictions = self.read_restrictions() if dms_running else None
        count = None if restrictions is None else restrictions.count(POSTGREY_FRAGMENT)
        listening = self.port_open(POSTGREY_PORT) if dms_running else None
        checks: dict[str, tuple[bool | None, bool | None]] = {
            "postfix": (None, None) if count is None else (count == 1, count == 0),
            "program": (None, None) if not dms_running else (postgrey == "RUNNING", postgrey not in _BUSY_STATES),
            "policy_port": (None, None) if listening is None else (listening, not listening),
        }
        # Every check applies to Postgrey: one that could not be read leaves the state unknown.
        readable = dms_running and all(pair != (None, None) for pair in checks.values())
        enabled = _agreed(checks) if readable else None
        return {
            "enabled": enabled,
            "dms_running": dms_running,
            "program": postgrey,
            "fragment_count": count,
            "checks": {name: {"on": pair[0], "off": pair[1]} for name, pair in checks.items()},
            "started_at": started_at,
            "observed_at": _now(),
        }

    def _observe_fail2ban(self) -> dict[str, Any]:
        """Program, server socket and NET_ADMIN; `enabled` only when they agree, so a ban-less server is unknown."""
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        fail2ban = programs.get("fail2ban")
        capable = self.net_admin()
        answering = self.socket_open(self.monitor.real(FAIL2BAN_SOCKET)) if dms_running else None
        checks: dict[str, tuple[bool | None, bool | None]] = {
            "program": (None, None) if not dms_running else (fail2ban == "RUNNING", fail2ban not in _BUSY_STATES),
            "socket": (None, None) if answering is None else (answering, not answering),
            "net_admin": (capable, None),
        }
        return {
            "enabled": _agreed(checks) if dms_running else None,
            "net_admin": capable,
            "dms_running": dms_running,
            "program": fail2ban,
            "started_at": started_at,
            "observed_at": _now(),
        }

    def _observe_dovecot(self) -> dict[str, Any]:
        """Whether each optional Dovecot protocol answers on its port; null unless DMS and Dovecot run."""
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        readable = dms_running and programs.get("dovecot") == "RUNNING"
        return {
            **{name: self.port_open(port) if readable else None for name, port in DOVECOT_PORTS.items()},
            "dms_running": dms_running,
            "program": programs.get("dovecot"),
            "started_at": started_at,
            "observed_at": _now(),
        }

    def _observe_postfix(self) -> dict[str, Any]:
        """One field per H3 key from `postconf -h`; null when DMS is not running, a read failed or the checks disagree.

        The quota file only exists with ENABLE_QUOTAS=1; a mailbox limit is not applicable to it otherwise.
        """
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        values = self.read_postconf() if dms_running else None
        running = (programs.get("postfix") == "RUNNING",) * 2
        quota = _read_text(self.monitor.real(POSTFIX_QUOTA_CONF))
        fields: dict[str, Any] = dict.fromkeys(
            (
                "spoof_protection",
                "tls_level",
                "dnsbl",
                "postscreen_action",
                "mailbox_size_limit",
                "relay_default_host",
                "reject_unknown_hostname",
            )
        )
        if values is not None and running[0]:
            login_maps = values["smtpd_sender_login_maps"]
            checked = "reject_authenticated_sender_login_mismatch" in values["mua_sender_restrictions"]
            fields["spoof_protection"] = _agreed(
                {"login_maps": (bool(login_maps), not login_maps), "mismatch": (checked, not checked)}
            )
            fields["tls_level"] = next(
                (level for level, suite in TLS_CIPHER_LISTS.items() if suite == values["tls_high_cipherlist"]), None
            )
            fields["dnsbl"] = (
                bool(values["postscreen_dnsbl_sites"]) and values.get("postscreen_dnsbl_action") != "ignore"
            )
            greet = values["postscreen_greet_action"]
            fields["postscreen_action"] = greet if greet == values["postscreen_bare_newline_action"] else None
            limit, virtual = values["mailbox_size_limit"], values["virtual_mailbox_limit"]
            fields["mailbox_size_limit"] = int(limit) if limit == virtual and limit.isdecimal() else None
            fields["relay_default_host"] = values["relayhost"]
            fields["reject_unknown_hostname"] = _has_reject_unknown_hostname(values)
            if quota is not None:
                wanted = _quota_text(fields["mailbox_size_limit"])
                match = re.search(r"^\s*quota_storage_size\s*=\s*(\S+)\s*$", quota, re.MULTILINE)
                if wanted is None or match is None or match.group(1) != wanted:
                    fields["mailbox_size_limit"] = None
        return {
            **fields,
            "dms_running": dms_running,
            "quota_applicable": quota is not None,
            "started_at": started_at,
            "observed_at": _now(),
        }

    def _observe_srs(self) -> dict[str, Any]:
        """The three SRS keys; the list and the classes are null while SRS is not on, as is every unreadable field."""
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        values = self.read_srs() if dms_running else None
        fields: dict[str, Any] = dict.fromkeys(("enabled", "exclude_domains", "sender_classes"))
        if values is not None:
            program = programs.get("postsrsd")
            ports = [self.port_open(port) for port in SRS_PORTS]
            fields["enabled"] = _agreed(
                {
                    "maps": (
                        values["sender_canonical_maps"] == SRS_SENDER_MAP
                        and values["recipient_canonical_maps"] == SRS_RECIPIENT_MAP,
                        not values["sender_canonical_maps"] and not values["recipient_canonical_maps"],
                    ),
                    "classes": (
                        values["sender_canonical_classes"] in SRS_SENDER_CLASS_VALUES
                        and values["recipient_canonical_classes"] == SRS_RECIPIENT_CLASSES,
                        None,
                    ),
                    "program": (program == "RUNNING", program == "STOPPED"),
                    "ports": (all(ports), not any(ports)),
                }
            )
            if fields["enabled"] is True:
                fields["sender_classes"] = values["sender_canonical_classes"] or None
                defaults = _read_text(self.monitor.real(SRS_DEFAULTS_FILE))
                match = None if defaults is None else _SRS_EXCLUDE_LINE.search(defaults)
                if defaults is not None:
                    # A commented or absent line is the empty list.
                    fields["exclude_domains"] = match.group(1).split(",") if match and match.group(1) else []
        return {**fields, "dms_running": dms_running, "started_at": started_at, "observed_at": _now()}

    def _observe_reports(self) -> dict[str, Any]:
        """The ten H5 keys, read from the files; a field is null while cron is not RUNNING or the files disagree."""
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        fields = dict.fromkeys(REPORTS_FIELDS)
        if dms_running and programs.get("cron") == "RUNNING":
            texts = {path: _read_text(self.monitor.real(path)) for path in REPORTS_FILES}
            fields = _reports_fields(texts, self._report_defaults_unset(), self._required_rotation_files())
        return {**fields, "dms_running": dms_running, "started_at": started_at, "observed_at": _now()}

    def _required_rotation_files(self) -> tuple[str, ...]:
        """The logrotate files that must exist: maillog, plus those of the services that are switched on."""
        maillog, rspamd, fail2ban = REPORTS_LOGROTATE_FILES
        return (
            maillog,
            *((rspamd,) if self._active_value(RSPAMD_VARIABLE) == "1" else ()),
            *((fail2ban,) if self._active_value("ENABLE_FAIL2BAN") == "1" else ()),
        )

    def _report_defaults_unset(self) -> frozenset[str]:
        """The variables whose own value file is empty or absent, so the REPORT_* default decides their address."""
        return frozenset(name for name in REPORTS_OWN_ADDRESSES if not (self._active_value(name) or "").strip())

    def _observe_rspamd(self) -> dict[str, Any]:
        """Per key of the Rspamd and Sieve group, each check for both targets; a key is set only when the checks agree.

        A key that needs Rspamd is not applicable (null) while ENABLE_RSPAMD is not 1, and all stay null without
        a running DMS; a restarted Rspamd or a Dovecot that is not RUNNING leaves the key unknown.
        """
        started_at = _now()
        programs = parse_status(self.supervisor.status())
        dms_running = programs.get("mailserver") in _BUSY_STATES
        rspamd_enabled = self._active_value(RSPAMD_VARIABLE) == "1"
        files = self.monitor
        sieve = _read_text(files.real(RSPAMD_SIEVE_CONF))
        imap = _read_text(files.real(RSPAMD_IMAP_CONF))
        running = {name: (programs.get(name) == "RUNNING",) * 2 for name in ("rspamd", "dovecot")}

        def count(text: str | None, needle: str) -> int | None:
            return None if text is None else text.count(needle)

        def present(count_: int | None) -> tuple[bool | None, bool | None]:
            return (None, None) if count_ is None else (count_ == 1, count_ == 0)

        def file_state(path: str) -> tuple[bool | None, bool | None]:
            exists = files.real(path).is_file()
            return exists, not exists

        imap_sieve = None if imap is None else re.search(r"^\s*imap_sieve\s*=\s*(yes|no)\s*$", imap, re.MULTILINE)
        junk = file_state(f"{RSPAMD_SIEVE_AFTER}/70-spam_to_junk.svbin")
        mark_read = file_state(f"{RSPAMD_SIEVE_AFTER}/60-spam_mark_as_read.svbin")
        checks: dict[str, dict[str, tuple[bool | None, bool | None]]] = {
            "move_to_junk": {
                "dovecot": running["dovecot"],
                "sieve_conf": present(count(sieve, "sieve_script spam_to_junk {")),
                "compiled": junk,
            },
            "mark_as_read": {
                "dovecot": running["dovecot"],
                "sieve_conf": present(count(sieve, "sieve_script spam_mark_as_read {")),
                "compiled": mark_read,
            },
        }
        hfilter_score: int | None = None
        if rspamd_enabled:
            grey = self.read_configdump("greylist") if dms_running else None
            grey_match = None if grey is None else _CONFIGDUMP_ENABLED.search(grey)
            settings = self.read_configdump("settings") if dms_running else None
            authenticated = None if settings is None else bool(_AUTHENTICATED_SETTING.search(settings))
            checks["greylisting"] = {
                "rspamd": running["rspamd"],
                "configdump": (None, None)
                if grey_match is None
                else (grey_match.group(1) == "true", grey_match.group(1) == "false"),
            }
            checks["check_authenticated"] = {
                "rspamd": running["rspamd"],
                "configdump": (None, None) if authenticated is None else (not authenticated, authenticated),
            }
            hfilter_file = files.real(RSPAMD_HFILTER_CONF)
            hfilter_text = _read_text(hfilter_file) if hfilter_file.is_file() else None
            checks["hfilter"] = {"rspamd": running["rspamd"], "file": file_state(RSPAMD_HFILTER_CONF)}
            score = None if hfilter_text is None else _HFILTER_SCORE.search(hfilter_text)
            if dms_running and running["rspamd"][0] and score is not None and int(score.group(1)) <= _HFILTER_SCORE_MAX:
                hfilter_score = int(score.group(1))
            checks["learning"] = {
                "rspamd": running["rspamd"],
                "dovecot": running["dovecot"],
                "imap_sieve": (None, None)
                if imap_sieve is None
                else (imap_sieve.group(1) == "yes", imap_sieve.group(1) == "no"),
                "learn_spam": present(count(sieve, "sieve_script learn_spam {")),
                "learn_ham": present(count(sieve, "sieve_script learn_ham {")),
                "compiled": _both(
                    file_state(f"{RSPAMD_SIEVE_PIPE}/learn-spam.svbin"),
                    file_state(f"{RSPAMD_SIEVE_PIPE}/learn-ham.svbin"),
                ),
            }
        keys: dict[str, bool | None] = {}
        for key in ("greylisting", "learning", "move_to_junk", "check_authenticated", "hfilter", "mark_as_read"):
            pairs = checks.get(key)
            readable = dms_running and pairs is not None and all(pair != (None, None) for pair in pairs.values())
            keys[key] = _agreed(pairs) if readable and pairs is not None else None
        return {
            **keys,
            "hfilter_score": hfilter_score,
            "dms_running": dms_running,
            "rspamd_enabled": rspamd_enabled,
            "checks": {
                key: {name: {"on": pair[0], "off": pair[1]} for name, pair in pairs.items()}
                for key, pairs in checks.items()
            },
            "started_at": started_at,
            "observed_at": _now(),
        }

    def _failure_state(self) -> dict[str, Any] | None:
        try:
            raw = _read_regular(self.paths.failure_state, 65536)
        except FileNotFoundError:
            return None
        try:
            state = json.loads(raw)
        except ValueError:
            return {"message": "the failure state file is not valid JSON", "time": None, "phase": "unreadable"}
        return state if isinstance(state, dict) else None

    # --- apply-start-settings --------------------------------------------------------------------------------

    def _apply_start_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        names = params.get("variables")
        if set(params) != {"variables"} or not isinstance(names, list) or not names:
            message = "apply-start-settings takes exactly one non-empty list: variables"
            raise RefusedError(message)
        if not all(isinstance(name, str) and name in ALLOWED_VARIABLES for name in names):
            message = "apply-start-settings names a variable that is not in the start set"
            raise RefusedError(message)
        if len(set(names)) != len(names):
            message = "apply-start-settings names a variable twice"
            raise RefusedError(message)
        # DMS stops without OVERRIDE_HOSTNAME, so its file appears last (render_value_files contract).
        ordered = sorted(names, key=lambda name: (name == "OVERRIDE_HOSTNAME", name))
        staged = self._read_staged(ordered)
        if self.after_read is not None:
            self.after_read()
        previous = self._replace_active(staged)
        steps = self._run_handlers(staged, previous)
        _log_apply_steps(steps)
        return {"applied": ordered, "steps": steps}

    def _read_staged(self, names: Sequence[str]) -> dict[str, str]:
        """Read and validate every file first; one bad file means nothing is applied."""
        directory = os.open(self.paths.staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            staged: dict[str, str] = {}
            for name in names:
                text = self._read_staged_file(directory, name)
                try:
                    render_start_set({name: text})
                except ValueError as error:
                    message = f"{name} is not a valid start value: {error}"
                    raise RefusedError(message) from error
                staged[name] = text
            return staged
        finally:
            os.close(directory)

    def _read_staged_file(self, directory: int, name: str) -> str:
        data = self._read_staged_bytes(directory, name, MAX_STAGED_BYTES)
        try:
            return data.decode("ascii")
        except UnicodeDecodeError as error:
            message = f"{name} is not ASCII text"
            raise RefusedError(message) from error

    def _read_staged_bytes(self, directory: int, name: str, limit: int) -> bytes:
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError as error:
            message = f"{name} is not staged"
            raise RefusedError(message) from error
        except OSError as error:
            message = f"{name} cannot be opened as a plain staged file ({error.strerror})"
            raise RefusedError(message) from error
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                message = f"{name} is not a regular file"
                raise RefusedError(message)
            if info.st_uid != self.staging_owner:
                message = f"{name} is owned by uid {info.st_uid}, expected {self.staging_owner}"
                raise RefusedError(message)
            if info.st_nlink != 1:
                message = f"{name} has {info.st_nlink} links; a hard link is refused"
                raise RefusedError(message)
            if info.st_size > limit:
                message = f"{name} is larger than {limit} bytes"
                raise RefusedError(message)
            return os.read(descriptor, limit + 1)
        finally:
            os.close(descriptor)

    # --- install-tls -----------------------------------------------------------------------------------------

    def _install_tls(self) -> dict[str, Any]:
        """Validate the staged pair and replace the root-owned TLS files; no staged path is followed as a link."""
        try:
            staging = os.open(self.paths.tls_staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the TLS staging directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        try:
            answer = self._install_tls_from(staging)
            for name in (KEY_FILE, CERT_FILE):
                # Unlinking by name on the opened directory removes a planted link itself, never its target.
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=staging)
            return answer
        finally:
            os.close(staging)

    def _install_tls_from(self, staging: int) -> dict[str, Any]:
        chain_bytes = self._read_staged_bytes(staging, CERT_FILE, MAX_TLS_BYTES)
        key_bytes = self._read_staged_bytes(staging, KEY_FILE, MAX_TLS_BYTES)
        chain_pem, key_pem = _validated_pair(chain_bytes, key_bytes)
        try:
            target = os.open(self.paths.tls_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the TLS directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        try:
            info = os.fstat(target)
            if info.st_uid != self.active_owner or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                message = f"{self.paths.tls_dir} is not a root-owned directory without group or other write access"
                raise RefusedError(message)
            previous = {}
            for name in (KEY_FILE, CERT_FILE):
                previous[name] = self._snapshot_tls_file(target, name)
            replaced: list[str] = []
            self._require_tls_integrity()
            self._write_tls_pending(target, previous)
            try:
                _write_at(target, KEY_FILE, key_pem, self.rename_entry, (0o400, self.paths.tls_group, None))
                replaced.append(KEY_FILE)
                _write_at(target, CERT_FILE, chain_pem, self.rename_entry)
                replaced.append(CERT_FILE)
            except OSError as error:
                failures = self._restore_tls_files(target, previous, reversed(replaced))
                if failures:
                    message = (
                        "TLS pair installation failed and rollback was incomplete; "
                        + "; ".join(failures)
                        + f". The validated staged pair remains in {self.paths.tls_staging}; "
                        + f"restore the matching {KEY_FILE} and {CERT_FILE} before starting DMS"
                    )
                    raise TLSRollbackError(message) from error
                self._clear_tls_pending(target)
                message = f"TLS pair installation failed; previous pair restored ({error.strerror or 'unknown error'})"
                raise RefusedError(message) from error
            self._clear_tls_pending(target)
        finally:
            os.close(target)
        return {"installed": [KEY_FILE, CERT_FILE]}

    # --- DKIM ------------------------------------------------------------------------------------------------
    def _dkim_pair(self, operation: str, params: dict[str, Any]) -> tuple[str, str]:
        domain, selector = params.get("domain"), params.get("selector")
        if set(params) != {"domain", "selector"} or not isinstance(domain, str) or not isinstance(selector, str):
            message = f"{operation} takes exactly a domain and a selector"
            raise RefusedError(message)
        if not _DKIM_DOMAIN.fullmatch(domain) or not _DKIM_SELECTOR.fullmatch(selector):
            message = f"{operation} got a domain or selector that is not a lowercase DNS name"
            raise RefusedError(message)
        return domain, selector

    def _open_managed_mount(self) -> int:
        """The managed mount: root-owned, and group-writable only when sticky so root entries stay in place."""
        try:
            handle = os.open(self.paths.managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the managed directory cannot be opened as a plain directory ({error.strerror})"
            raise RefusedError(message) from error
        info = os.fstat(handle)
        unsafe = info.st_mode & stat.S_IWOTH or (info.st_mode & stat.S_IWGRP and not info.st_mode & stat.S_ISVTX)
        if info.st_uid != self.active_owner or unsafe:
            os.close(handle)
            message = "the managed directory is not a root-owned directory the manager cannot rearrange"
            raise RefusedError(message)
        return handle

    def _open_root_directory(self, parent: int | Path, name: str | None, label: str) -> int:
        """Open a directory without following a link; it must be root-owned and not writable by group or others."""
        try:
            if name is None:
                handle = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            else:
                handle = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except OSError as error:
            message = f"{label} cannot be opened as a plain directory ({error.strerror})"
            raise RefusedError(message) from error
        info = os.fstat(handle)
        if info.st_uid != self.active_owner or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            os.close(handle)
            message = f"{label} is not a root-owned directory without group or other write access"
            raise RefusedError(message)
        return handle

    def _open_dkim_directory(self, *, create: bool) -> int:
        """`<dms-config>/rspamd/dkim`, created for `_rspamd` (0755) only when the key install needs it."""
        uid, gid = self.rspamd_ids()
        config = self._open_root_directory(self.paths.dms_config_dir, None, "the DMS config directory")
        try:
            rspamd = self._open_root_directory(config, "rspamd", "the Rspamd config directory")
        finally:
            os.close(config)
        try:
            if create:
                try:
                    os.mkdir("dkim", 0o755, dir_fd=rspamd)
                    handle = os.open("dkim", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=rspamd)
                    os.fchown(handle, uid, gid)
                    os.close(handle)
                except FileExistsError:
                    pass
            handle = os.open("dkim", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=rspamd)
        except OSError as error:
            message = f"the DKIM key directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        finally:
            os.close(rspamd)
        info = os.fstat(handle)
        if info.st_uid not in {self.active_owner, uid} or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            os.close(handle)
            message = "the DKIM key directory is not owned by root or _rspamd, or is writable by group or others"
            raise RefusedError(message)
        return handle

    def _install_dkim_key(self, params: dict[str, Any]) -> dict[str, Any]:
        """Install a staged key as `<domain>-<selector>.private` (`_rspamd`, 0600) and reload Rspamd; never replaces."""
        domain, selector = self._dkim_pair("install-dkim-key", params)
        name = f"{domain}-{selector}.private"
        try:
            staging = os.open(self.paths.managed_dir / DKIM_STAGING_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the DKIM staging directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        try:
            if os.fstat(staging).st_uid != self.staging_owner:
                message = "the DKIM staging directory does not belong to the manager"
                raise RefusedError(message)
            private_pem, record = _validated_dkim_key(self._read_staged_bytes(staging, name, MAX_DKIM_KEY_BYTES))
            uid, gid = self.rspamd_ids()
            target = self._open_dkim_directory(create=True)
            try:
                if _exists_at(target, name):
                    message = "a DKIM key for this selector is already installed; it was left unchanged"
                    raise RefusedError(message)
                public_name = f"{domain}-{selector}.public.dns.txt"
                _write_at(target, name, private_pem, self.rename_entry, (0o600, gid, uid))
                try:
                    _write_at(target, public_name, record, self.rename_entry)
                except OSError as error:
                    with contextlib.suppress(OSError):
                        os.unlink(name, dir_fd=target)
                    message = f"the public DKIM record could not be written ({error.strerror}); nothing was installed"
                    raise RefusedError(message) from error
            finally:
                os.close(target)
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=staging)
        finally:
            os.close(staging)
        return {"installed": name, "reloaded": self.reload_rspamd()}

    def _set_dkim_selector(self, params: dict[str, Any]) -> dict[str, Any]:
        """Point the selector map entry of a domain at a selector that has a key here, then reload Rspamd."""
        domain, selector = self._dkim_pair("set-dkim-selector", params)
        keys = self._open_dkim_directory(create=False)
        try:
            info = os.stat(f"{domain}-{selector}.private", dir_fd=keys, follow_symlinks=False)
        except OSError as error:
            message = f"no DKIM key exists for the selector {selector} of {domain}"
            raise RefusedError(message) from error
        finally:
            os.close(keys)
        if not stat.S_ISREG(info.st_mode):
            message = f"the DKIM key of the selector {selector} is not a regular file"
            raise RefusedError(message)
        config = self._open_root_directory(self.paths.dms_config_dir, None, "the DMS config directory")
        try:
            rspamd = self._open_root_directory(config, "rspamd", "the Rspamd config directory")
        finally:
            os.close(config)
        directory = rspamd
        try:
            try:
                linked = os.readlink(DKIM_SELECTOR_MAP, dir_fd=rspamd)
            except FileNotFoundError:
                linked = None
            except OSError as error:
                linked = None if error.errno == errno.EINVAL else ""
            if linked is not None:
                if linked != DKIM_MAP_LINK_TARGET:
                    message = "the selector map is a link that is not the provisioned one; it was left as it is"
                    raise RefusedError(message)
                managed = os.open(self.paths.managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    directory = self._open_root_directory(managed, "rspamd", "the managed Rspamd directory")
                finally:
                    os.close(managed)
            previous = self._snapshot_managed(directory, DKIM_SELECTOR_MAP)
            text = (previous or {"content": b""})["content"].decode("utf-8", "replace")
            kept = [line for line in text.splitlines() if (line.split() or [""])[0].lower() != domain]
            data = ("\n".join([*kept, f"{domain} {selector}"]) + "\n").encode()
            uid, gid = (previous["uid"], previous["gid"]) if previous else (self.active_owner, None)
            _write_at(directory, DKIM_SELECTOR_MAP, data, self.rename_entry, (0o644, gid, uid))
        finally:
            if directory != rspamd:
                os.close(directory)
            os.close(rspamd)
        return {"domain": domain, "selector": selector, "reloaded": self.reload_rspamd()}

    # --- anti-spam lists and training -----------------------------------------------------------------------
    def _converge_spam_lists(self) -> None:
        """A recreated container has no `local.d/multimap.conf`; the generated file in `managed/` restores it."""
        try:
            done = self.run_lists_wrapper()
        except OSError, subprocess.SubprocessError:
            log.exception("the anti-spam lists wrapper could not run")
            return
        if done.exit_code != 0:
            log.warning("the anti-spam lists wrapper exited with %s: %s", done.exit_code, done.output[-300:])

    def _open_spam_staging(self) -> int:
        try:
            handle = os.open(self.paths.spam_staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the anti-spam staging directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        if os.fstat(handle).st_uid != self.staging_owner:
            os.close(handle)
            message = "the anti-spam staging directory does not belong to the manager"
            raise RefusedError(message)
        return handle

    def _open_spam_directories(self) -> tuple[int, int]:
        """`<managed>/rspamd` and its `maps` directory, both root-owned and created 0755 when missing."""
        managed = self._open_managed_mount()
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir("rspamd", 0o755, dir_fd=managed)
            rspamd = self._open_root_directory(managed, "rspamd", "the managed Rspamd directory")
        finally:
            os.close(managed)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(SPAM_MAPS_DIR, 0o755, dir_fd=rspamd)
            maps = self._open_root_directory(rspamd, SPAM_MAPS_DIR, "the manager map directory")
        except BaseException:
            os.close(rspamd)
            raise
        return rspamd, maps

    def _spam_write(self, rspamd: int, maps: int, files: dict[str, bytes | None]) -> None:
        for name, data in files.items():
            directory, leaf = (maps, name.removeprefix(f"{SPAM_MAPS_DIR}/")) if "/" in name else (rspamd, name)
            if data is None:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(leaf, dir_fd=directory)
                continue
            access = (0o640, self.paths.managed_group, None) if name == SPAM_LISTS_FILE else (0o644, None, None)
            _write_at(directory, leaf, data, self.rename_entry, access)

    def _set_spam_rules(self, params: dict[str, Any]) -> dict[str, Any]:
        """Install the staged lists as maps plus a multimap config, converge `local.d` and reload; undo on failure."""
        _no_params(params)
        staging = self._open_spam_staging()
        try:
            rules = _validated_spam_rules(self._read_staged_bytes(staging, SPAM_RULES_STAGED, MAX_SPAM_RULES_BYTES))
            rspamd, maps = self._open_spam_directories()
            try:
                files = _spam_files(rules, self.paths.managed_dir)
                previous = {
                    name: _read_at(maps if "/" in name else rspamd, name.rpartition("/")[2], MAX_SPAM_RULES_BYTES)
                    for name in files
                }
                try:
                    self._spam_write(rspamd, maps, files)
                except OSError as error:
                    self._spam_write(rspamd, maps, previous)
                    message = f"the lists could not be written ({error.strerror or 'unknown error'}); nothing changed"
                    raise RefusedError(message) from error
                done = self._run_lists_wrapper_checked()
                if done.exit_code != 0:
                    self._spam_write(rspamd, maps, previous)
                    self._converge_spam_lists()
                    message = (
                        f"the lists wrapper failed ({done.output[-200:].strip()}); the previous lists were restored"
                    )
                    raise RefusedError(message)
            finally:
                os.close(maps)
                os.close(rspamd)
            with contextlib.suppress(OSError):
                os.unlink(SPAM_RULES_STAGED, dir_fd=staging)
        finally:
            os.close(staging)
        observation = self._observe_spam_lists()
        counts = {name: len(rules[name]["entries"]) for name in SPAM_LISTS}
        return {
            "entries": counts,
            "reloaded": "reloaded" in done.output,
            "symbols": observation["symbols"],
            "expected_symbols": observation["expected_symbols"],
        }

    def _run_lists_wrapper_checked(self) -> WrapperRun:
        try:
            return self.run_lists_wrapper()
        except (OSError, subprocess.SubprocessError) as error:
            return WrapperRun(1, f"the wrapper could not run: {error}")

    def _observe_spam_lists(self) -> dict[str, Any]:
        """The manager symbols the generated config names and those Rspamd's configuration dump shows."""
        programs = parse_status(self.supervisor.status())
        directory = self._open_managed_mount()
        try:
            rspamd = self._open_root_directory(directory, "rspamd", "the managed Rspamd directory")
        except RefusedError:
            return {"rules": None, "lists_hash": None, "expected_symbols": [], "symbols": None, "rspamd_running": False}
        finally:
            os.close(directory)
        try:
            lists = _read_at(rspamd, SPAM_LISTS_FILE, MAX_SPAM_RULES_BYTES)
            fragment = _read_at(rspamd, SPAM_FRAGMENT_FILE, MAX_SPAM_RULES_BYTES) or b""
        finally:
            os.close(rspamd)
        expected = sorted(set(_SPAM_SYMBOL.findall(fragment.decode("utf-8", "replace"))))
        running = programs.get("mailserver") in _BUSY_STATES and programs.get("rspamd") == "RUNNING"
        dump = self.read_configdump("multimap") if running else None
        shown = None if dump is None else sorted(set(_SPAM_SYMBOL.findall(dump)))
        try:
            document = None if lists is None else json.loads(lists)
        except ValueError:
            document = None
        return {
            "rules": document,
            "lists_hash": None if lists is None else hashlib.sha256(lists).hexdigest(),
            "expected_symbols": expected,
            "symbols": shown,
            "rspamd_running": running,
        }

    def _train_spam(self, params: dict[str, Any]) -> dict[str, Any]:
        """Teach the Rspamd controller one staged message as spam or ham; answers the counters before and after."""
        verdict = params.get("verdict")
        if set(params) != {"verdict"} or verdict not in {"spam", "ham"}:
            message = "train-spam takes exactly a verdict of spam or ham"
            raise RefusedError(message)
        staging = self._open_spam_staging()
        try:
            data = self._read_staged_bytes(staging, SPAM_MESSAGE_STAGED, MAX_TRAIN_BYTES)
            _validated_training_message(data)
            before = self.read_learned()
            if not self.learn(verdict, data):
                message = "Rspamd did not accept the message for learning"
                raise RefusedError(message)
            after = self.read_learned()
            with contextlib.suppress(OSError):
                os.unlink(SPAM_MESSAGE_STAGED, dir_fd=staging)
        finally:
            os.close(staging)
        answer: dict[str, Any] = {"verdict": verdict, "before": None, "after": None}
        for key, value in (("before", before), ("after", after)):
            if value is not None:
                answer[key] = {"spam": value[0], "ham": value[1]}
        return answer

    # --- install-managed -------------------------------------------------------------------------------------

    def _install_managed(self, params: dict[str, Any]) -> dict[str, Any]:
        """Validate one staged managed file and install it; the staged copy is never followed as a link."""
        name = params.get("name")
        if set(params) != {"name"} or not isinstance(name, str) or name not in MANAGED_FORMATS:
            message = f"install-managed takes exactly one name out of {', '.join(MANAGED_FORMATS)}"
            raise RefusedError(message)
        try:
            staging = os.open(self.paths.managed_staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the managed staging directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        try:
            data = self._read_staged_bytes(staging, name, MAX_MANAGED_BYTES)
            text = _validated_managed_text(name, data)
            answer = self._install_managed_from(name, text)
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=staging)
            return answer
        finally:
            os.close(staging)

    def _install_managed_from(self, name: str, text: str) -> dict[str, Any]:
        try:
            directory = os.open(self.paths.managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            message = f"the managed directory cannot be opened ({error.strerror})"
            raise RefusedError(message) from error
        try:
            if name == QUOTAS_FILE:
                self._require_quota_integrity()
                self._rewrite_quotas(directory, name, text.encode())
            else:
                self._replace_managed(directory, name, text.encode())
            return self._observe_managed(directory, name)
        finally:
            os.close(directory)

    def _replace_managed(self, directory: int, name: str, data: bytes) -> None:
        previous = self._snapshot_managed(directory, name)
        # Root-owned and group-readable for the manager: it can read the file but never write it.
        access = (0o640, self.paths.managed_group, None)
        undo = access if previous is None else (previous["mode"], previous["gid"], previous["uid"])
        try:
            _write_at(directory, name, data, self.rename_entry, access)
        except OSError as error:
            message = (
                f"{name} could not be installed ({error.strerror or 'unknown error'}); the previous content is kept"
            )
            raise RefusedError(message) from error
        if _read_at(directory, name, MAX_MANAGED_BYTES) == data:
            return
        restored = previous is not None and self._restore_managed(directory, name, previous, undo)
        suffix = "the previous content was restored" if restored else "the previous content could not be restored"
        message = f"{name} read back differently after the install; {suffix}"
        raise RefusedError(message)

    def _restore_managed(
        self, directory: int, name: str, previous: dict[str, Any], access: tuple[int, int | None, int | None]
    ) -> bool:
        try:
            _write_at(directory, name, previous["content"], self.rename_entry, access)
        except OSError:
            log.exception("could not restore %s", name)
            return False
        return True

    def _snapshot_managed(self, directory: int, name: str) -> dict[str, Any] | None:
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError as error:
            message = f"{name} cannot be opened as a plain file ({error.strerror})"
            raise RefusedError(message) from error
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                message = f"{name} is not a regular file with one link"
                raise RefusedError(message)
            if info.st_size > MAX_MANAGED_BYTES:
                message = f"{name} is larger than {MAX_MANAGED_BYTES} bytes"
                raise RefusedError(message)
            content = os.read(descriptor, MAX_MANAGED_BYTES + 1)
            return {"content": content, "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}
        finally:
            os.close(descriptor)

    def _rewrite_quotas(self, directory: int, name: str, data: bytes) -> None:
        """Same protocol as app/config/inplace.py: pending record, in-place rewrite, read-back, record removed."""
        try:
            descriptor = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError as error:
            message = f"{name} is missing; the image bootstrap creates it"
            raise RefusedError(message) from error
        except OSError as error:
            message = f"{name} cannot be opened as a plain file ({error.strerror})"
            raise RefusedError(message) from error
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != self.active_owner
                or info.st_mode & stat.S_IWOTH
            ):
                message = f"{name} is not a root-owned regular file with one link and no world write access"
                raise RefusedError(message)
            if info.st_size > MAX_MANAGED_BYTES:
                message = f"{name} is larger than {MAX_MANAGED_BYTES} bytes"
                raise RefusedError(message)
            root = self.paths.managed_dir
            self._recover_quotas(root, name, descriptor)
            # Same inode, no rename: the manager group can read the file but never write it.
            os.fchmod(descriptor, 0o640)
            if self.paths.managed_group is not None:
                os.fchown(descriptor, -1, self.paths.managed_group)
            previous = os.pread(descriptor, MAX_MANAGED_BYTES + 1, 0)
            record = inplace.PendingWrite(name, None, inplace.digest(previous), inplace.digest(data), data.decode())
            inplace.store_pending(root, record)
            try:
                _write_verified(descriptor, data)
            except BaseException as error:
                try:
                    inplace.write_all(descriptor, previous)
                    inplace.remove_pending(root, name)
                except OSError as rollback_error:
                    message = (
                        f"{name} could not be restored after a failed install ({rollback_error.strerror}); "
                        f"the pending record {inplace.pending_name(name)} stays and completes the write"
                    )
                    raise RefusedError(message) from error
                if isinstance(error, OSError):
                    message = (
                        f"{name} could not be installed ({error.strerror or error}); the previous content is restored"
                    )
                    raise RefusedError(message) from error
                raise
            inplace.remove_pending(root, name)
        finally:
            os.close(descriptor)

    def _recover_quotas(self, root: Path, name: str, descriptor: int) -> None:
        def validate(data: bytes) -> None:
            _validated_managed_text(name, data)

        try:
            outcome = inplace.recover_pending(root, name, descriptor, validate)
        except inplace.InPlaceError as error:
            raise RefusedError(str(error)) from error
        if outcome is not None:
            log.warning("interrupted in-place write of %s %s", name, outcome)

    def recover_managed(self) -> None:
        """Complete or discard an interrupted quota write; a failure blocks start-dms and quota writes."""
        try:
            with contextlib.ExitStack() as stack:
                directory = os.open(self.paths.managed_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, directory)
                descriptor = os.open(QUOTAS_FILE, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                stack.callback(os.close, descriptor)
                self._recover_quotas(self.paths.managed_dir, QUOTAS_FILE, descriptor)
        except FileNotFoundError:
            self.quota_recovery_blocked = None
        except (OSError, RefusedError) as error:
            log.exception("recovery of %s failed", QUOTAS_FILE)
            self.quota_recovery_blocked = f"{QUOTAS_FILE} could not be recovered ({_reason(error)})"
        else:
            self.quota_recovery_blocked = None

    def _restore_tls_files(self, target: int, previous: Mapping[str, Any], names: Iterable[str]) -> list[str]:
        failures = []
        for name in names:
            try:
                old = previous[name]
                if old is None:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(name, dir_fd=target)
                else:
                    _write_at(target, name, old["content"], self.rename_entry, (old["mode"], old["gid"], None))
            except OSError as rollback_error:
                failures.append(f"{name} could not be restored ({rollback_error.strerror})")
        return failures

    def _write_tls_pending(self, target: int, previous: Mapping[str, Any]) -> None:
        """Durable record of the pair before the first replace, so a kill in between is recoverable at start."""
        record = {
            name: None
            if old is None
            else {"content": base64.b64encode(old["content"]).decode("ascii"), "mode": old["mode"], "gid": old["gid"]}
            for name, old in previous.items()
        }
        try:
            _write_at(
                target, TLS_PENDING_FILE, json.dumps(record).encode("ascii"), self.rename_entry, (0o600, None, None)
            )
        except OSError as error:
            message = f"the TLS recovery record could not be written ({_reason(error)})"
            raise RefusedError(message) from error

    def _clear_tls_pending(self, target: int) -> None:
        try:
            os.unlink(TLS_PENDING_FILE, dir_fd=target)
        except FileNotFoundError:
            return
        except OSError as error:
            message = f"the TLS recovery record could not be removed ({_reason(error)})"
            raise RefusedError(message) from error

    def recover_tls(self) -> None:
        """Put the previous pair back after an interrupted install-tls; a failure blocks start-dms and install-tls."""
        try:
            target = os.open(self.paths.tls_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                self._recover_tls_from(target)
            finally:
                os.close(target)
        except (OSError, RefusedError, ValueError, KeyError, TypeError) as error:
            log.exception("recovery of the TLS pair failed")
            self.tls_recovery_blocked = f"the TLS pair could not be recovered ({_reason(error)})"
        else:
            self.tls_recovery_blocked = None

    def _recover_tls_from(self, target: int) -> None:
        try:
            descriptor = os.open(TLS_PENDING_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=target)
        except FileNotFoundError:
            return
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.active_owner
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            ):
                message = f"{TLS_PENDING_FILE} is not a root-owned regular file"
                raise RefusedError(message)
            record = json.loads(stream.read(4 * MAX_TLS_BYTES + 4096))
        previous: dict[str, Any] = {}
        for name in (KEY_FILE, CERT_FILE):
            entry = record[name]
            previous[name] = (
                None
                if entry is None
                else {
                    "content": base64.b64decode(entry["content"], validate=True),
                    "mode": int(entry["mode"]),
                    "gid": int(entry["gid"]),
                }
            )
        failures = self._restore_tls_files(target, previous, (KEY_FILE, CERT_FILE))
        if failures:
            raise RefusedError("; ".join(failures))
        self._clear_tls_pending(target)

    def _require_tls_integrity(self) -> None:
        if self.tls_recovery_blocked is None:
            return
        self.recover_tls()
        if self.tls_recovery_blocked is not None:
            message = f"refused until the TLS pair is proven consistent: {self.tls_recovery_blocked}"
            raise RefusedError(message)

    def _require_quota_integrity(self) -> None:
        """Retry a failed recovery once; the operation goes on only when the file is proven consistent again."""
        if self.quota_recovery_blocked is None:
            return
        self.recover_managed()
        if self.quota_recovery_blocked is not None:
            message = f"refused until the integrity of {QUOTAS_FILE} is proven: {self.quota_recovery_blocked}"
            raise RefusedError(message)

    def _observe_managed(self, directory: int, name: str) -> dict[str, Any]:
        """Owner, mode, size and hash of the installed file; its content never leaves the executor."""
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(descriptor)
            content = os.read(descriptor, MAX_MANAGED_BYTES + 1)
        finally:
            os.close(descriptor)
        return {
            "name": name,
            "owner": info.st_uid,
            "group": info.st_gid,
            "mode": f"{stat.S_IMODE(info.st_mode):04o}",
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def _snapshot_tls_file(self, directory: int, name: str) -> dict[str, Any] | None:
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.active_owner
                or info.st_nlink != 1
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            ):
                message = f"{name} is not a root-owned regular file with one link and no foreign write access"
                raise RefusedError(message)
            if info.st_size > MAX_TLS_BYTES:
                message = f"{name} is larger than {MAX_TLS_BYTES} bytes"
                raise RefusedError(message)
            data = os.read(descriptor, MAX_TLS_BYTES + 1)
            if len(data) > MAX_TLS_BYTES:
                message = f"{name} changed while it was being read"
                raise RefusedError(message)
            return {"content": data, "mode": stat.S_IMODE(info.st_mode), "gid": info.st_gid}
        finally:
            os.close(descriptor)

    def _replace_active(self, staged: Mapping[str, str]) -> list[tuple[str, bytes | None]]:
        """Rename root-owned temporary files into place; on a failure every file already replaced goes back."""
        directory = os.open(self.paths.active, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        done: list[tuple[str, bytes | None]] = []
        try:
            self._require_private_directory(directory)
            for name, text in staged.items():
                previous = _read_at(directory, name)
                _write_at(directory, name, text.encode("ascii"), self.rename_entry)
                done.append((name, previous))
        except BaseException as error:
            failed = self._restore_all(directory, done)
            if failed:
                message = f"the replacement failed and these files could not be restored: {', '.join(failed)}"
                raise RefusedError(message) from error
            raise
        finally:
            os.close(directory)
        return done

    def _restore_all(self, directory: int, done: Sequence[tuple[str, bytes | None]]) -> list[str]:
        """Restore every file; the names that could not be restored come back."""
        return [name for name, previous in reversed(done) if not self._restore(directory, name, previous)]

    # --- runtime handlers (Variant_L) ------------------------------------------------------------------------

    def _run_handlers(
        self, staged: Mapping[str, str], previous: Sequence[tuple[str, bytes | None]]
    ) -> list[dict[str, Any]]:
        """Run the wrapper of each switch that changed after setup; a failed one is answered by the counter wrappers."""
        wanted: list[str] = []
        steps: list[dict[str, Any]] = []
        started = 0
        head = ""
        failure: BaseException | None = None
        try:
            if _lstat(self.paths.setup_marker) is None:
                return []
            wanted = self._wanted_wrappers(staged, dict(previous))
            for wrapper in wanted:
                started += 1
                step = self._measured_step(wrapper)
                steps.append(step)
                if not _step_failed(step):
                    continue
                reason = (
                    f"exit code {step['exit_code']}"
                    if step["exit_code"] != 0
                    else f"deviations: {'; '.join([*step['deviations'], *step['unverified']])}"
                )
                if step["exit_code"] != 0 and step["output"].strip():
                    reason += f" ({step['output'].strip().splitlines()[-1][:200]})"
                head = f"{wrapper} failed with {reason}"
                break
        except BaseException as error:
            # From the first active change on, every exit path puts the previous values back (P2-1).
            log.exception("apply-start-settings was interrupted")
            subject = wanted[started - 1] if started else "the apply"
            head = f"{subject} was interrupted by {type(error).__name__}"
            failure = error
        if not head:
            return steps
        counters, restore = self._roll_back(previous, wanted[:started])
        back = (
            "the previous values are back"
            if not restore["failed_files"]
            else f"the previous values could not be restored for {', '.join(restore['failed_files'])}"
        )
        ran = ", ".join(counter["wrapper"] for counter in counters)
        ran_text = f"{ran} ran" if ran else "no counter wrapper was needed"
        message = f"{head}; {back} and {ran_text}" if not restore["failed_files"] else f"{head}; {back}; {ran_text}"
        if restore["failed_counters"]:
            message += f"; the counter wrapper failed: {', '.join(restore['failed_counters'])}"
        if restore["unverified_counters"]:
            message += f"; the counter wrapper could not be verified: {', '.join(restore['unverified_counters'])}"
        if restore["status"] != "restored":
            message += f" (restore {restore['status']})"
        _log_apply_steps([*steps, *counters])
        if failure is not None and not isinstance(failure, Exception):
            raise failure
        raise RefusedError(message, {"steps": [*steps, *counters], "restore": restore}) from failure

    def _wanted_wrappers(self, staged: Mapping[str, str], before: Mapping[str, bytes | None]) -> list[str]:
        wanted: list[str] = []
        for variable, (wrapper_on, wrapper_off, _program) in HANDLERS.items():
            text = staged.get(variable)
            if text is None:
                continue
            old = before.get(variable)
            if text != (old.decode("ascii") if old is not None else "0"):
                wanted.append(wrapper_on if text == "1" else wrapper_off)
        for wrapper, (defaults, _program) in CONVERGENT.items():
            if any(
                name in staged and staged[name] != _text_of(before.get(name), default)
                for name, default in defaults.items()
            ):
                wanted.append(wrapper)
        return wanted

    def _roll_back(
        self, previous: Sequence[tuple[str, bytes | None]], ran: Sequence[str]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Previous values back, then the counter wrappers; restored only when both held and were measured."""
        failed_files: list[str] = []
        try:
            directory = os.open(self.paths.active, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            log.exception("could not open the active directory for the restore")
            failed_files = [name for name, _ in previous]
        else:
            try:
                failed_files = self._restore_all(directory, previous)
            finally:
                os.close(directory)
        counters: list[dict[str, Any]] = []
        failed_counters: list[str] = []
        unverified_counters: list[str] = []
        for name in reversed(ran):
            counter = COUNTER_WRAPPER[name]
            try:
                step = self._measured_step(counter)
            except Exception as error:
                log.exception("counter wrapper %s could not be measured", counter)
                counters.append(
                    {
                        "wrapper": counter,
                        "exit_code": None,
                        "output": "",
                        "deviations": [],
                        "unverified": [],
                        "error": type(error).__name__,
                    }
                )
                unverified_counters.append(counter)
                continue
            counters.append(step)
            if _step_failed(step):
                failed_counters.append(counter)
        if failed_files or failed_counters:
            status = "partially_restored"
        elif unverified_counters:
            status = "unverified"
        else:
            status = "restored"
        restore = {
            "status": status,
            "failed_files": failed_files,
            "failed_counters": failed_counters,
            "unverified_counters": unverified_counters,
        }
        return counters, restore

    def _capture(self) -> dict[str, Any]:
        return {
            "paths": self.monitor.snapshot(),
            "programs": parse_status(self.supervisor.status()),
            "groups": self.monitor.groups(),
        }

    def _measured_step(self, wrapper: str) -> dict[str, Any]:
        """One wrapper call with the watched state before and after; expected, measured and deviations per step."""
        before = self._capture()
        dms_running = before["programs"].get("mailserver") in _BUSY_STATES
        rspamd = self._active_value(RSPAMD_VARIABLE) == "1"
        srs = self._active_value(SRS_VARIABLE) == "1"
        run = self.wrappers.run(wrapper)
        after = self._capture()
        expected = _expected_effects(wrapper, before, dms_running=dms_running, rspamd=rspamd, srs=srs)
        measured = _measured_effects(before, after)
        return {
            "wrapper": wrapper,
            "exit_code": run.exit_code,
            "output": run.output,
            "dms_running": dms_running,
            "expected": expected,
            "measured": measured,
            "unverified": _unverified_paths(after),
            "deviations": [
                *_deviations(expected, measured, after),
                *(self._postfix_deviations() if wrapper == POSTFIX_WRAPPER and dms_running else []),
            ],
        }

    def _postfix_deviations(self) -> list[str]:
        """The running Postfix against the active TLS_LEVEL and SPOOF_PROTECTION, which the wrapper does not check."""
        values = self.read_postconf()
        if values is None:
            return ["the running Postfix configuration cannot be read"]
        defaults = CONVERGENT[POSTFIX_WRAPPER][0]
        found: list[str] = []
        level = self._active_value("TLS_LEVEL") or defaults["TLS_LEVEL"]
        if values["tls_high_cipherlist"] != TLS_CIPHER_LISTS.get(level):
            found.append(f"TLS_LEVEL is {level} but the running tls_high_cipherlist differs")
        wanted = (self._active_value("SPOOF_PROTECTION") or defaults["SPOOF_PROTECTION"]) == "1"
        checked = "reject_authenticated_sender_login_mismatch" in values["mua_sender_restrictions"]
        if wanted != (bool(values["smtpd_sender_login_maps"]) and checked) or (
            not wanted and (values["smtpd_sender_login_maps"] or checked)
        ):
            found.append(f"SPOOF_PROTECTION is {int(wanted)} but the running sender restrictions differ")
        name = "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME"
        reject = (self._active_value(name) or defaults[name]) == "1"
        if reject != _has_reject_unknown_hostname(values):
            found.append(f"{name} is {int(reject)} but the running sender restrictions differ")
        return found

    def _active_value(self, name: str) -> str | None:
        raw = _read_regular_or_none(self.paths.active / name)
        return None if raw is None else raw.decode("ascii", errors="replace")

    def _require_private_directory(self, directory: int) -> None:
        info = os.fstat(directory)
        if info.st_uid != self.active_owner or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            message = f"{self.paths.active} is not a root-owned directory without group or other write access"
            raise RefusedError(message)

    @staticmethod
    def rename_entry(directory: int, source: str, target: str) -> None:
        os.rename(source, target, src_dir_fd=directory, dst_dir_fd=directory)

    def _restore(self, directory: int, name: str, previous: bytes | None) -> bool:
        try:
            if previous is None:
                os.unlink(name, dir_fd=directory)
            else:
                _write_at(directory, name, previous, self.rename_entry)
        except OSError:
            log.exception("could not restore %s", name)
            return False
        return True


def _reason(error: BaseException) -> str:
    return (error.strerror if isinstance(error, OSError) else None) or str(error) or type(error).__name__


def _text_of(raw: bytes | None, default: str) -> str:
    return default if raw is None else raw.decode("ascii", errors="replace")


def _both(
    first: tuple[bool | None, bool | None], second: tuple[bool | None, bool | None]
) -> tuple[bool | None, bool | None]:
    """Two (on, off) checks as one: on only when both are on, off only when both are off."""
    return first[0] and second[0], first[1] and second[1]


def _has_net_admin() -> bool:
    """CAP_NET_ADMIN (bit 12) in this process; False when the mask cannot be read."""
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
    except OSError:
        return False
    mask = re.search(r"^CapEff:\s*([0-9a-f]+)$", status, re.MULTILINE)
    return mask is not None and bool(int(mask.group(1), 16) >> 12 & 1)


def _socket_open(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(CONNECTION_TIMEOUT)
        try:
            client.connect(str(path))
        except OSError:
            return False
    return True


def _agreed(checks: Mapping[str, tuple[bool | None, bool | None]]) -> bool | None:
    """True when every applicable "on" check holds, False when every applicable "off" check holds, else None."""
    on = [pair[0] for pair in checks.values() if pair[0] is not None]
    off = [pair[1] for pair in checks.values() if pair[1] is not None]
    if on and all(on):
        return True
    if off and all(off):
        return False
    return None


def _has_reject_unknown_hostname(values: Mapping[str, str]) -> bool:
    tokens = (token.strip() for token in values["dms_smtpd_sender_restrictions"].split(","))
    return REJECT_UNKNOWN_HOSTNAME_RESTRICTION in tokens


def _postfix_restrictions() -> str | None:
    """`postconf -h smtpd_recipient_restrictions` of the Postfix configuration; None when it cannot be read."""
    try:
        done = subprocess.run(
            ["/usr/sbin/postconf", "-h", "smtpd_recipient_restrictions"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _quota_text(limit: int | None) -> str | None:
    """The `quota_storage_size` value DMS and `postfix-apply` write for a mailbox limit in bytes."""
    if limit is None:
        return None
    megabytes = limit // 1_000_000
    return f"{megabytes}M" if megabytes else "0"


def postconf_values() -> dict[str, str] | None:
    """`postconf -h` of POSTFIX_PARAMETERS as a mapping; None when it cannot be read or the answer is malformed."""
    try:
        done = subprocess.run(
            [
                "/usr/sbin/postconf",
                "-h",
                "smtpd_sender_login_maps",
                "mua_sender_restrictions",
                "tls_high_cipherlist",
                "postscreen_dnsbl_sites",
                "postscreen_dnsbl_action",
                "postscreen_greet_action",
                "postscreen_bare_newline_action",
                "mailbox_size_limit",
                "virtual_mailbox_limit",
                "relayhost",
                "dms_smtpd_sender_restrictions",
            ],
            capture_output=True,
            text=True,
            timeout=POSTFIX_CONFIGDUMP_TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return _postconf_answer(done, POSTFIX_PARAMETERS)


def srs_values() -> dict[str, str] | None:
    """`postconf -h` of SRS_PARAMETERS as a mapping; None when it cannot be read or the answer is malformed."""
    try:
        done = subprocess.run(
            [
                "/usr/sbin/postconf",
                "-h",
                "sender_canonical_maps",
                "sender_canonical_classes",
                "recipient_canonical_maps",
                "recipient_canonical_classes",
            ],
            capture_output=True,
            text=True,
            timeout=POSTFIX_CONFIGDUMP_TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return _postconf_answer(done, SRS_PARAMETERS)


def _postconf_answer(done: subprocess.CompletedProcess[str], names: Sequence[str]) -> dict[str, str] | None:
    lines = done.stdout.split("\n")[:-1] if done.stdout.endswith("\n") else done.stdout.split("\n")
    if done.returncode != 0 or len(lines) != len(names):
        return None
    return dict(zip(names, lines, strict=True))


def _rspamd_configdump(section: str) -> str | None:
    """`rspamadm configdump <section>`: the configuration Rspamd would load; None when it cannot be read."""
    options: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": RSPAMD_CONFIGDUMP_TIMEOUT,
        "stdin": subprocess.DEVNULL,
    }
    try:
        match section:
            case "greylist":
                done = subprocess.run(["/usr/bin/rspamadm", "configdump", "greylist"], check=False, **options)
            case "settings":
                done = subprocess.run(["/usr/bin/rspamadm", "configdump", "settings"], check=False, **options)
            case _:
                return None
    except OSError, subprocess.TimeoutExpired:
        return None
    return done.stdout if done.returncode == 0 else None


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection((SMTP_HOST, port), timeout=2):
            return True
    except OSError:
        return False


def _read_text(path: Path) -> str | None:
    try:
        return _read_regular(path, 1_000_000).decode("utf-8", errors="replace")
    except OSError:
        return None


REPORTS_FILES = (
    *REPORTS_LOGROTATE_FILES,
    REPORTS_PFLOGSUMM_CRON,
    *REPORTS_LOGWATCH_CRON.values(),
    REPORTS_LOGWATCH_CONF,
)
REPORTS_OWN_ADDRESSES = ("PFLOGSUMM_RECIPIENT", "PFLOGSUMM_SENDER", "LOGWATCH_RECIPIENT", "LOGWATCH_SENDER")
REPORTS_FIELDS = (
    "logrotate_interval",
    "logrotate_count",
    "pflogsumm_trigger",
    "pflogsumm_recipient",
    "pflogsumm_sender",
    "logwatch_interval",
    "logwatch_recipient",
    "logwatch_sender",
    "report_recipient",
    "report_sender",
)


def _agreeing(values: Iterable[Any]) -> Any:
    """The one value all entries share; None for no entry, a missing value or a disagreement."""
    found = set(values)
    return next(iter(found)) if len(found) == 1 else None


def _rotation(texts: Mapping[str, str | None], required: Sequence[str]) -> tuple[Any, Any]:
    """Interval word and rotate count that every present logrotate file shows; each required file must exist."""
    if any(texts[path] is None for path in required):
        return None, None
    present = [texts[path] for path in REPORTS_LOGROTATE_FILES if texts[path] is not None]
    intervals = [m.group(1) if (m := _ROTATE_INTERVAL.search(text)) else None for text in present]
    counts = [int(m.group(1)) if (m := _ROTATE_COUNT.search(text)) else None for text in present]
    return _agreeing(intervals), _agreeing(counts)


def _pflogsumm(texts: Mapping[str, str | None]) -> tuple[Any, list[str] | None, Any]:
    """Trigger, recipients and sender; a trigger is positive only with its proven command line."""
    cron, maillog = texts[REPORTS_PFLOGSUMM_CRON], texts[REPORTS_LOGROTATE_FILES[0]]
    if maillog is None:
        return None, None, None
    blocks = len(_POSTROTATE.findall(maillog))
    if cron is not None and blocks == 0:
        trigger, found = "daily_cron", _PFLOGSUMM_CRON_LINE.search(cron)
    elif cron is None and blocks == 1:
        trigger, found = "logrotate", _PFLOGSUMM_ROTATE_LINE.search(maillog)
    else:
        return ("" if cron is None and blocks == 0 else None), None, None
    if found is None:
        return None, None, None
    return trigger, found.group(2).split(","), found.group(3)


def _logwatch(texts: Mapping[str, str | None]) -> tuple[Any, list[str] | None, Any]:
    """Interval, recipients and sender; MailFrom and Mailer must each appear exactly once."""
    daily, weekly = (texts[REPORTS_LOGWATCH_CRON[name]] for name in ("daily", "weekly"))
    interval = "none" if daily is None and weekly is None else None
    cron = None
    if (daily is None) != (weekly is None):
        interval, cron = ("daily", daily) if daily is not None else ("weekly", weekly)
    found = None if cron is None else _LOGWATCH_CRON_LINE.search(cron)
    conf = texts[REPORTS_LOGWATCH_CONF] or ""
    senders = _LOGWATCH_MAIL_FROM.findall(conf)
    exact = len(senders) == 1 and len(_LOGWATCH_MAILER.findall(conf)) == 1
    return interval, (found.group(1).split(",") if found else None), (senders[0] if exact else None)


def _reports_fields(
    texts: Mapping[str, str | None], unset: frozenset[str], required_rotation: Sequence[str]
) -> dict[str, Any]:
    """The ten report fields; REPORT_* shows only as the address the reports fall back to, and only when they agree."""
    rotation_interval, rotation_count = _rotation(texts, required_rotation)
    trigger, pf_recipient, pf_sender = _pflogsumm(texts)
    interval, lw_recipient, lw_sender = _logwatch(texts)
    pf_active, lw_active = trigger in {"daily_cron", "logrotate"}, interval in {"daily", "weekly"}
    recipients = [
        ",".join(recipient)
        for recipient, active, name in (
            (pf_recipient, pf_active, "PFLOGSUMM_RECIPIENT"),
            (lw_recipient, lw_active, "LOGWATCH_RECIPIENT"),
        )
        if active and name in unset and recipient
    ]
    senders = [
        sender
        for sender, active, name in (
            (pf_sender, pf_active, "PFLOGSUMM_SENDER"),
            (lw_sender, lw_active, "LOGWATCH_SENDER"),
        )
        if active and name in unset and sender
    ]
    return dict(
        zip(
            REPORTS_FIELDS,
            (
                rotation_interval,
                rotation_count,
                trigger,
                pf_recipient if pf_active else None,
                pf_sender if pf_active else None,
                interval,
                lw_recipient,
                lw_sender,
                _agreeing(recipients) if recipients else None,
                _agreeing(senders) if senders else None,
            ),
            strict=True,
        )
    )


def _read_regular_or_none(path: Path) -> bytes | None:
    try:
        return _read_regular(path, MAX_STAGED_BYTES + 1)
    except OSError:
        return None


def _expected_effects(
    wrapper: str, before: Mapping[str, Any], *, dms_running: bool, rspamd: bool, srs: bool = False
) -> dict[str, Any]:
    """Effect_Bound, measured side: the paths a wrapper may change and the program and group states after it."""
    switching_on = wrapper.endswith("-on")
    programs = dict(before["programs"])
    if wrapper in CONVERGENT:
        # The program is restarted only when it is configured; after the restart it has to be RUNNING again.
        if wrapper == SRS_WRAPPER:
            if dms_running:
                programs[WRAPPER_PROGRAM[wrapper]] = "RUNNING" if srs else "STOPPED"
        elif dms_running and (rspamd or wrapper != RSPAMD_WRAPPER):
            programs[WRAPPER_PROGRAM[wrapper]] = "RUNNING"
    elif dms_running:
        programs[WRAPPER_PROGRAM[wrapper]] = "RUNNING" if switching_on else "STOPPED"
    groups: dict[str, list[str]] = {}
    if wrapper.startswith("clamav") and RESIDENT_GROUP in before["groups"]:
        members = set(before["groups"][RESIDENT_GROUP])
        if switching_on and rspamd:
            members.add(RSPAMD_USER)
        elif not switching_on:
            members.discard(RSPAMD_USER)
        groups = {RESIDENT_GROUP: sorted(members)}
    return {"changed_paths": list(EXPECTED_CHANGES[wrapper]), "programs": programs, "groups": groups}


def _measured_effects(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    paths_before, paths_after = before["paths"], after["paths"]
    changed = sorted(
        path for path in paths_before.keys() | paths_after.keys() if paths_before.get(path) != paths_after.get(path)
    )
    groups = {
        name: after["groups"].get(name)
        for name in before["groups"].keys() | after["groups"].keys()
        if before["groups"].get(name) != after["groups"].get(name)
    }
    return {"changed_paths": changed, "programs": dict(after["programs"]), "changed_groups": groups}


def _unverified_paths(after: Mapping[str, Any]) -> list[str]:
    """Watched files too large to hash: their content is unproven, which is not a proven deviation."""
    return [
        f"cannot verify {path}: larger than {MONITORED_FILE_LIMIT} bytes"
        for path, state in sorted(after["paths"].items())
        if ":unchecked:" in state
    ]


def _step_failed(step: Mapping[str, Any]) -> bool:
    """A step passes only with exit code 0, no proven deviation and nothing left unverified."""
    return step["exit_code"] != 0 or bool(step["deviations"]) or bool(step["unverified"])


def _log_apply_steps(steps: Sequence[Mapping[str, Any]]) -> None:
    if not steps:
        return
    failed = sum(1 for step in steps if _step_failed(step))
    log.info("apply-start-settings: %d steps, %d failed", len(steps), failed)
    # The step output is wrapper text of unknown content, so it stays out of the default level.
    log.debug("apply steps: %s", json.dumps(list(steps), sort_keys=True, default=str))


def _deviations(expected: Mapping[str, Any], measured: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    found = [
        f"unexpected change of {path}"
        for path in measured["changed_paths"]
        if not any(fnmatch.fnmatchcase(path, pattern) for pattern in expected["changed_paths"])
    ]
    for program in sorted(expected["programs"].keys() | measured["programs"].keys()):
        want, got = expected["programs"].get(program), measured["programs"].get(program)
        if want != got:
            found.append(f"program {program} is {got}, expected {want}")
    for group, members in measured["changed_groups"].items():
        if group not in expected["groups"]:
            found.append(f"unexpected change of the group {group}")
        elif expected["groups"][group] != members:
            found.append(f"group {group} has the members {members}, expected {expected['groups'][group]}")
    for group, members in expected["groups"].items():
        if after["groups"].get(group) != members and group not in measured["changed_groups"]:
            found.append(f"group {group} has the members {after['groups'].get(group)}, expected {members}")
    return found


def _no_params(params: dict[str, Any]) -> None:
    if params:
        message = "this operation takes no parameters"
        raise RefusedError(message)


def _parse_request(request: object) -> tuple[str, dict[str, Any]]:
    if not isinstance(request, dict) or set(request) - {"operation", "params"}:
        message = "a request is an object with the fields operation and params only"
        raise RefusedError(message)
    operation = request.get("operation")
    params = request.get("params", {})
    if not isinstance(operation, str) or operation not in OPERATION_CATALOG:
        message = f"unknown operation: {str(operation)[:64]!r}"
        raise RefusedError(message)
    if not isinstance(params, dict):
        message = "params must be an object"
        raise RefusedError(message)
    return operation, params


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _read_regular(path: Path, limit: int) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            message = f"{path} is not a regular file"
            raise OSError(message)
        return os.read(descriptor, limit)
    finally:
        os.close(descriptor)


def _read_at(directory: int, name: str, limit: int = MAX_STAGED_BYTES) -> bytes | None:
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        return os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)


def _validated_dkim_key(data: bytes) -> tuple[bytes, bytes]:
    """Normalized PEM of an unencrypted RSA key and its DNS record text, the format DMS writes to `.public.dns.txt`."""
    try:
        key = serialization.load_pem_private_key(data, None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as error:
        message = "the staged DKIM key cannot be read"
        raise RefusedError(message) from error
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size not in DKIM_KEY_BITS:
        message = "the staged DKIM key is not an RSA key of 1024 to 4096 bits"
        raise RefusedError(message)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem, f"v=DKIM1; k=rsa; p={base64.b64encode(der).decode('ascii')}\n".encode("ascii")


def _exists_at(directory: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _spam_value(kind: str, value: object) -> str:
    """One list entry in its canonical lowercase form, or a refusal."""
    if not isinstance(value, str) or not value.isascii() or CONTROL_CHARACTERS.search(value):
        message = f"a {kind} entry is not plain ASCII text"
        raise RefusedError(message)
    text = value.strip().lower()
    try:
        if kind == "ip":
            return str(ipaddress.ip_network(text, strict=True))
        valid = _SPAM_SENDER.fullmatch(text) if kind == "sender" else _DKIM_DOMAIN.fullmatch(text)
    except ValueError as error:
        message = f"{text[:64]!r} is not an IP address or CIDR network"
        raise RefusedError(message) from error
    if not valid:
        message = f"{text[:64]!r} is not a valid {kind} entry"
        raise RefusedError(message)
    return text


def _validated_spam_rules(data: bytes) -> dict[str, dict[str, Any]]:
    """The staged lists as `{list: {"score": number, "entries": [[kind, value], ...]}}`; every entry is validated."""
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        message = "the staged lists are not valid JSON"
        raise RefusedError(message) from error
    if not isinstance(document, dict) or set(document) != set(SPAM_LISTS):
        message = "the staged lists must hold exactly the lists allow and block"
        raise RefusedError(message)
    rules: dict[str, dict[str, Any]] = {}
    total = 0
    for name in SPAM_LISTS:
        block = document[name]
        if not isinstance(block, dict) or set(block) != {"score", "entries"} or not isinstance(block["entries"], list):
            message = f"the list {name} must hold exactly a score and entries"
            raise RefusedError(message)
        score = block["score"]
        if isinstance(score, bool) or not isinstance(score, int | float) or not math.isfinite(score):
            message = f"the score of the list {name} is not a number"
            raise RefusedError(message)
        if abs(score) > SPAM_SCORE_LIMIT:
            message = f"the score of the list {name} is outside -{SPAM_SCORE_LIMIT} to {SPAM_SCORE_LIMIT}"
            raise RefusedError(message)
        seen: set[tuple[str, str]] = set()
        for entry in block["entries"]:
            if not isinstance(entry, dict) or set(entry) != {"kind", "value"} or entry["kind"] not in SPAM_KINDS:
                message = f"an entry of the list {name} must hold exactly a kind of {', '.join(SPAM_KINDS)} and a value"
                raise RefusedError(message)
            pair = (entry["kind"], _spam_value(entry["kind"], entry["value"]))
            if pair in seen:
                message = f"the list {name} holds {pair[1]!r} twice"
                raise RefusedError(message)
            seen.add(pair)
        total += len(seen)
        rules[name] = {"score": score, "entries": sorted(seen)}
    if total > MAX_SPAM_ENTRIES:
        message = f"the lists hold {total} entries, at most {MAX_SPAM_ENTRIES} are allowed"
        raise RefusedError(message)
    return rules


def _spam_files(rules: dict[str, dict[str, Any]], managed_dir: Path) -> dict[str, bytes]:
    """File name below `<managed>/rspamd` to content: the source of truth, six maps and the multimap fragment."""
    maps_path = managed_dir / "rspamd" / SPAM_MAPS_DIR
    files: dict[str, bytes] = {}
    sections: list[str] = []
    for name in SPAM_LISTS:
        score = rules[name]["score"]
        for kind in SPAM_KINDS:
            values = [value for entry_kind, value in rules[name]["entries"] if entry_kind == kind]
            leaf = f"manager-{name}-{kind}.map"
            files[f"{SPAM_MAPS_DIR}/{leaf}"] = "".join(f"{value}\n" for value in values).encode()
            if not values:
                continue
            symbol = f"MANAGER_{name.upper()}_{kind.upper()}"
            match_type, match_filter = {
                "sender": ('"from"', 'filter = "email:addr";\n  '),
                "domain": ('"from"', 'filter = "email:domain";\n  '),
                "ip": ('"ip"', ""),
            }[kind]
            sections.append(
                f'{symbol} {{\n  type = {match_type};\n  {match_filter}map = "{maps_path / leaf}";\n'
                f'  symbol = "{symbol}";\n  score = {score:g};\n  description = "Manager {name} list ({kind})";\n}}\n'
            )
    document = {name: {"score": rules[name]["score"], "entries": rules[name]["entries"]} for name in SPAM_LISTS}
    files[SPAM_LISTS_FILE] = (json.dumps(document, indent=1, sort_keys=True) + "\n").encode()
    header = "# Generated by the DMS manager through the executor; changes are overwritten.\n"
    files[SPAM_FRAGMENT_FILE] = (header + "\n".join(sections)).encode() if sections else b""
    return files


def _validated_training_message(data: bytes) -> None:
    if not data or len(data) > MAX_TRAIN_BYTES:
        message = f"the staged message is empty or larger than {MAX_TRAIN_BYTES} bytes"
        raise RefusedError(message)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        message = "the staged message is not valid UTF-8"
        raise RefusedError(message) from error
    if "\x00" in text:
        message = "the staged message contains a NUL character"
        raise RefusedError(message)


def _run_lists_wrapper() -> WrapperRun:
    try:
        done = subprocess.run(
            ["/opt/dms-image/wrappers/rspamd-lists-apply"],
            check=False,
            capture_output=True,
            text=True,
            timeout=WRAPPER_TIMEOUT,
            cwd="/",
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return WrapperRun(124, f"the lists wrapper timed out after {WRAPPER_TIMEOUT} s")
    return WrapperRun(done.returncode, (done.stdout + done.stderr)[-WRAPPER_OUTPUT_LIMIT:])


def _rspamc(action: str, data: bytes | None = None) -> subprocess.CompletedProcess[bytes] | None:
    """One fixed `rspamc` call against the loopback controller; the action selects the literal argument list."""
    options: dict[str, Any] = {"input": data, "capture_output": True, "timeout": RSPAMC_TIMEOUT}
    try:
        match action:
            case "learn_spam":
                return subprocess.run(
                    ["/usr/bin/rspamc", "-h", "127.0.0.1:11334", "learn_spam"], check=False, **options
                )
            case "learn_ham":
                return subprocess.run(["/usr/bin/rspamc", "-h", "127.0.0.1:11334", "learn_ham"], check=False, **options)
            case "stat":
                return subprocess.run(
                    ["/usr/bin/rspamc", "-h", "127.0.0.1:11334", "-j", "stat"], check=False, **options
                )
    except OSError, subprocess.TimeoutExpired:
        return None
    return None


def _rspamc_learn(verdict: str, data: bytes) -> bool:
    """`rspamc learn_spam|learn_ham` from stdin over the loopback controller; True when Rspamd accepted it."""
    done = _rspamc(f"learn_{verdict}", data)
    return done is not None and done.returncode == 0


def _rspamc_learned() -> tuple[int, int] | None:
    """The learn counters of the BAYES_SPAM and BAYES_HAM statfiles from `rspamc -j stat`, or None when unreadable."""
    done = _rspamc("stat")
    if done is None or done.returncode != 0:
        return None
    try:
        # rspamd writes a bare `nan` for unused scan times; a redis statfile counts its learns as "revision".
        files = json.loads(re.sub(rb"(?<=[\[,:\s])-?nan(?=\s*[,\]}])", b"null", done.stdout))["statfiles"]
        counters = {entry["symbol"]: entry["revision"] for entry in files}
        spam, ham = counters["BAYES_SPAM"], counters["BAYES_HAM"]
    except ValueError, KeyError, TypeError:
        return None
    if all(isinstance(value, int) and not isinstance(value, bool) for value in (spam, ham)):
        return spam, ham
    return None


def _rspamd_ids() -> tuple[int, int]:
    try:
        account = pwd.getpwnam(RSPAMD_USER)
    except KeyError as error:
        message = f"the account {RSPAMD_USER} does not exist"
        raise RefusedError(message) from error
    return account.pw_uid, account.pw_gid


def _reload_rspamd() -> bool:
    """SIGHUP like DMS `_reload_rspamd`; False when Rspamd is not running, which reads the files at its next start."""
    try:
        done = subprocess.run(
            ["/usr/bin/supervisorctl", "-c", "/etc/supervisor/supervisord.conf", "signal", "SIGHUP", "rspamd"],
            check=False,
            capture_output=True,
            text=True,
            timeout=RELOAD_RSPAMD_TIMEOUT,
            cwd="/",
            stdin=subprocess.DEVNULL,
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    return done.returncode == 0


def _validated_pair(chain_bytes: bytes, key_bytes: bytes) -> tuple[bytes, bytes]:
    """Normalized PEM of a readable chain and an unencrypted key that belongs to its first certificate."""
    try:
        chain = x509.load_pem_x509_certificates(chain_bytes)
        key = serialization.load_pem_private_key(key_bytes, None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as error:
        message = "the staged certificate chain or private key cannot be read"
        raise RefusedError(message) from error
    public = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    if chain[0].public_key().public_bytes(*public) != key.public_key().public_bytes(*public):
        message = "the staged private key does not belong to the staged certificate"
        raise RefusedError(message)
    chain_pem = b"".join(item.public_bytes(serialization.Encoding.PEM) for item in chain)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return chain_pem, key_pem


def _write_verified(descriptor: int, data: bytes) -> None:
    inplace.write_all(descriptor, data)
    if os.pread(descriptor, MAX_MANAGED_BYTES + 1, 0) != data:
        message = "the content read back differs from what was written"
        raise OSError(errno.EIO, message)


def _validated_managed_text(name: str, data: bytes) -> str:
    """The staged text of a managed file once it is UTF-8, free of control characters and parses as its format."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        message = f"{name}:{data.count(b'\n', 0, error.start) + 1}: not valid UTF-8"
        raise RefusedError(message) from error
    for number, line in enumerate(text.split("\n"), start=1):
        if CONTROL_CHARACTERS.search(line):
            message = f"{name}:{number}: control character in line"
            raise RefusedError(message)
    try:
        MANAGED_FORMATS[name].parse(text)
    except (ConfigFormatError, ValueError) as error:
        raise RefusedError(str(error)) from error
    return text


def _write_at(
    directory: int,
    name: str,
    data: bytes,
    rename: Callable[[int, str, str], None],
    access: tuple[int, int | None, int | None] = (0o644, None, None),
) -> None:
    """Temporary file in the directory (root-owned 0644 unless access gives mode, group, owner), fsync, rename."""
    mode, group, owner = access
    temporary = f".{name}.{os.getpid()}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            if group is not None or owner is not None:
                os.fchown(stream.fileno(), -1 if owner is None else owner, -1 if group is None else group)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        rename(directory, temporary, name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary, dir_fd=directory)
        raise


# --- socket server -------------------------------------------------------------------------------------------


def peer_uid(connection: socket.socket) -> int:
    """The uid of the process on the other end, from the kernel (SO_PEERCRED)."""
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", credentials)
    return uid


def serve_connection(executor: Executor, connection: socket.socket) -> None:
    """One request per connection; an oversized or malformed request is answered with a refusal, not executed."""
    connection.settimeout(CONNECTION_TIMEOUT)
    started = time.monotonic()
    operation = "unparsed request"
    try:
        uid = peer_uid(connection)
        data = b""
        while b"\n" not in data and len(data) <= MAX_REQUEST_BYTES:
            chunk = connection.recv(4096)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_REQUEST_BYTES:
            answer: dict[str, Any] = {"ok": False, "error": "the request is too large"}
        else:
            try:
                request: object = json.loads(data.split(b"\n", 1)[0])
            except ValueError:
                request = None
            if isinstance(request, dict) and isinstance(request.get("operation"), str):
                operation = request["operation"][:64]
            answer = executor.handle(uid, request)
        connection.sendall(json.dumps(answer).encode() + b"\n")
    except (OSError, TimeoutError) as error:
        log.warning("connection dropped after %.1f s during %r: %s", time.monotonic() - started, operation, error)
    finally:
        connection.close()


def open_socket(paths: Paths, group: int = MANAGER_UID, owner: int = 0) -> socket.socket:
    """Socket 0660 for the manager group inside the root-owned directory; a stale socket file is replaced."""
    info = _lstat(paths.socket)
    if info is not None:
        if not stat.S_ISSOCK(info.st_mode):
            message = f"{paths.socket} exists and is not a socket"
            raise RuntimeError(message)
        paths.socket.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o117)
    try:
        server.bind(str(paths.socket))
    finally:
        os.umask(previous)
    os.chown(paths.socket, owner, group)
    server.listen(8)
    return server


def _terminate(_signal: int, _frame: object) -> None:
    raise SystemExit(0)


def configure_logging(raw: str | None) -> None:
    """Set the root level from DMS_MANAGER_LOG_LEVEL; an invalid value falls back to INFO with a warning."""
    name = (raw or "INFO").strip().upper()
    invalid = name not in LOG_LEVELS
    LineLog("dms-executor").setup("INFO" if invalid else name)
    if invalid:
        log.warning("%s=%r is invalid (allowed: %s); using INFO", LOG_LEVEL_ENV, raw, ", ".join(LOG_LEVELS))


def main() -> int:
    configure_logging(os.environ.get(LOG_LEVEL_ENV))
    paths = Paths(
        managed_dir=Path(os.environ.get("DMS_MANAGER_DMS_MANAGED_DIR", DMS_MANAGED_MOUNT)),
        dms_config_dir=Path(os.environ.get("DMS_MANAGER_DMS_CONFIG_DIR", Path(DMS_MANAGED_MOUNT).parent)),
    )
    executor = Executor(paths)
    executor.recover_managed()
    executor.recover_tls()
    signal.signal(signal.SIGTERM, _terminate)
    server = open_socket(paths)
    log.info("listening on %s", paths.socket)
    try:
        while True:
            connection, _address = server.accept()
            serve_connection(executor, connection)
    except SystemExit, KeyboardInterrupt:
        return 0
    finally:
        server.close()
        with contextlib.suppress(OSError):
            paths.socket.unlink()


if __name__ == "__main__":
    sys.exit(main())
