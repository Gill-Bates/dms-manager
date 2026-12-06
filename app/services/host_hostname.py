#!/usr/bin/env python3
#
# app/services/host_hostname.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The host name of the server, read from the read-only /etc/hostname mount as a wizard suggestion only."""

from __future__ import annotations

import logging
import os
import stat
from typing import TYPE_CHECKING

from app.provisioning.inputs import check_dns_name
from app.runtime_defaults import HOST_HOSTNAME_FILE_ENV, PRODUCTIVE_DEFAULTS

if TYPE_CHECKING:
    from collections.abc import Mapping

_LOGGER = logging.getLogger(__name__)
_MAX_BYTES = 512


class _NotUsableError(ValueError):
    """The host name file is no small regular file."""


def suggested_hostname(environ: Mapping[str, str] | None = None) -> str | None:
    """The host name of this server as a valid FQDN, or None; never raises.

    Docker creates a missing bind-mount source as a directory, so a directory, a missing or an unreadable file,
    an oversized or non-ASCII file and a name the wizard would refuse (including a short name) give None.
    """
    environment = os.environ if environ is None else environ
    path = environment.get(HOST_HOSTNAME_FILE_ENV, "").strip() or PRODUCTIVE_DEFAULTS[HOST_HOSTNAME_FILE_ENV]
    try:
        raw = _read(path)
        name = raw.split(b"\n", 1)[0].decode("ascii").strip().lower()
    except OSError, UnicodeDecodeError, ValueError:
        _LOGGER.debug("No host name suggestion: the host name file is not usable")
        return None
    if check_dns_name(name, "hostname") is not None:
        _LOGGER.debug("No host name suggestion: the host name is not a usable FQDN")
        return None
    return name


def _read(path: str) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise _NotUsableError
        data = os.read(descriptor, _MAX_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(data) > _MAX_BYTES:
        raise _NotUsableError
    return data
