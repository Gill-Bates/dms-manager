#!/usr/bin/env python3
#
# app/config/runtime_defaults.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Fixed in-container locations of the productive manager, so the Compose file does not list them one by one.

``DMS_MANAGER_DMS_MANAGED_DIR`` stays the explicit, fail-closed switch to the real adapter: without it nothing
is defaulted and the manager stays simulated. An explicit non-blank value in the environment wins;
a blank one is replaced by the default.
"""

from __future__ import annotations

from collections.abc import Mapping

from app.adapters.v17.start_set import TLS_MOUNT
from app.adapters.version_declaration import SHIPPED_RELEASE

MANAGED_DIR_ENV = "DMS_MANAGER_DMS_MANAGED_DIR"
CONFIG_DIR_ENV = "DMS_MANAGER_DMS_CONFIG_DIR"
TLS_DIR_ENV = "DMS_MANAGER_DMS_TLS_DIR"
HOST_HOSTNAME_FILE_ENV = "DMS_MANAGER_HOST_HOSTNAME_FILE"

PRODUCTIVE_DEFAULTS: Mapping[str, str] = {
    "DMS_MANAGER_DMS_HOST": "127.0.0.1",
    CONFIG_DIR_ENV: SHIPPED_RELEASE.config_root,
    TLS_DIR_ENV: TLS_MOUNT,
    "DMS_MANAGER_DMS_LOG_DIR": "/var/log/mail",
    "DMS_MANAGER_SHOWQ_SOCKET": "/var/mail-state/spool-postfix/public/showq",
    "DMS_MANAGER_QUOTA_MASTER_FILE": "/srv/manager-secrets/quota-master.json",
    "DMS_MANAGER_QUOTA_IMAP_PORT": "993",
    "DMS_MANAGER_RSPAMD_PASSWORD_FILE": "/srv/manager-secrets/rspamd-controller-password",
    HOST_HOSTNAME_FILE_ENV: "/srv/host-hostname",
}


def with_internal_defaults(environ: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``environ``; in productive mode every blank internal location gets its fixed default."""
    resolved = dict(environ)
    if not resolved.get(MANAGED_DIR_ENV, "").strip():
        return resolved
    for name, value in PRODUCTIVE_DEFAULTS.items():
        if not resolved.get(name, "").strip():
            resolved[name] = value
    return resolved
