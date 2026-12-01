#!/usr/bin/env python3
#
# app/services/deployment_probe.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Measures the running mail server over the network: SMTP, IMAPS, greeting, certificate and the postmaster login.

Everything here is a measurement. A value that could not be measured is None (unknown), never a guess; the Docker
socket is not used, so the image version and digest are not measured here.
"""

from __future__ import annotations

import re
import secrets
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.adapters.imap_login import ImapLoginConfig, ImapLoginVerifier
from app.provisioning.tls import CERT_FILE
from app.services.onboarding_verification import DeploymentObservation, ProbeTarget
from app.services.tls_probe import SocketTlsProbe, TlsMode, TlsProbe, TlsProbeError, TlsTimeoutError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from app.services.tls_probe import CertificateInfo

SMTP_PORT = 25
IMAP_PORT = 993
DEFAULT_TIMEOUT = 5.0
# Postscreen holds the first contact of a new client for about 6 s before STARTTLS can start.
SMTP_TLS_TIMEOUT = 15.0
_GREETING_LIMIT = 512
_FINAL_GREETING = re.compile(r"^220 (\S+)")


@dataclass(frozen=True)
class ProbeEndpoints:
    host: str
    smtp_port: int = SMTP_PORT
    imap_port: int = IMAP_PORT
    timeout: float = DEFAULT_TIMEOUT
    smtp_tls_timeout: float = SMTP_TLS_TIMEOUT
    tls_dir: Path | None = None


type LoginFactory = Callable[[ImapLoginConfig], Callable[[str, str], bool | None]]


def _default_login(config: ImapLoginConfig) -> Callable[[str, str], bool | None]:
    return ImapLoginVerifier(config).login


def _running(smtp: bool | None, imap: bool | None) -> bool | None:
    """Running when any mail port answers; not running only when both were measured as unreachable."""
    if smtp or imap:
        return True
    return False if smtp is False and imap is False else None


class SocketDeploymentProbe:
    def __init__(
        self,
        endpoints: ProbeEndpoints,
        tls: TlsProbe | None = None,
        login: LoginFactory = _default_login,
    ) -> None:
        self._endpoints = endpoints
        self._tls: TlsProbe = tls or SocketTlsProbe()
        self._login = login

    def __call__(self, target: ProbeTarget) -> DeploymentObservation:
        greeting_host, smtp = self._greeting()
        smtp_cert, _ = self._certificate(
            self._endpoints.smtp_port, TlsMode.SMTP_STARTTLS, self._endpoints.smtp_tls_timeout
        )
        imap_cert, imap = self._certificate(self._endpoints.imap_port, TlsMode.IMPLICIT, self._endpoints.timeout)
        accepted, rejected = self._logins(target) if imap else (None, None)
        running = _running(smtp, imap)
        return DeploymentObservation(
            running=running,
            smtp=smtp,
            imap=imap,
            postmaster_exists=True if accepted else None,
            login_accepted=accepted,
            wrong_login_rejected=rejected,
            smtp_certificate=smtp_cert,
            imap_certificate=imap_cert,
            variables={"OVERRIDE_HOSTNAME": greeting_host},
        )

    def _greeting(self) -> tuple[str | None, bool | None]:
        """The hostname of the final SMTP 220 greeting and whether SMTP answered; (None, None) on a timeout.

        A multi-line "220-" greeting (postscreen's first contact) proves SMTP answers but names no final host.
        """
        try:
            address = (self._endpoints.host, self._endpoints.smtp_port)
            with socket.create_connection(address, self._endpoints.timeout) as raw:
                raw.settimeout(self._endpoints.timeout)
                line = raw.recv(_GREETING_LIMIT).decode("ascii", "replace").strip()
        except TimeoutError:
            return None, None
        except OSError:
            return None, False
        first = line.splitlines()[0] if line else ""
        final = _FINAL_GREETING.match(first)
        if final:
            return final.group(1).lower(), True
        return (None, True) if first.startswith("220-") else (None, False)

    def _certificate(self, port: int, mode: TlsMode, timeout: float) -> tuple[CertificateInfo | None, bool | None]:
        try:
            return self._tls.fetch(self._endpoints.host, port, mode, timeout), True
        except TlsTimeoutError:
            return None, None
        except TlsProbeError:
            return None, False

    def _logins(self, target: ProbeTarget) -> tuple[bool | None, bool | None]:
        """The wizard password must log in and a wrong one must not; no password in memory leaves both unknown."""
        if target.postmaster_password is None:
            return None, None
        ca_file = None
        if target.self_signed and self._endpoints.tls_dir is not None:
            ca_file = self._endpoints.tls_dir / CERT_FILE
        login = self._login(
            ImapLoginConfig(
                self._endpoints.host,
                self._endpoints.imap_port,
                target.hostname,
                ca_file,
                self._endpoints.timeout,
                settle_seconds=0.0,
            )
        )
        accepted = login(target.postmaster_address, target.postmaster_password)
        if not accepted:
            return accepted, None
        wrong = login(target.postmaster_address, secrets.token_urlsafe(24))
        return True, None if wrong is None else wrong is False
