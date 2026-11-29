#!/usr/bin/env python3
#
# tools/integration-gate/runner/cases/detect.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Operations 1 and 2: DMS release version and active services, observed from the runner."""

import http.client
import imaplib
import os
import re
import smtplib

from runner.core import Case, CaseFailedError, CaseUnsupportedError, Context, Outcome
from runner.mail_probe import (
    HELO_NAME,
    IMAP_PORT,
    IMAPS_PORT,
    RSPAMD_PORT,
    SMTP_OK,
    SMTP_PORT,
    SUBMISSION_PORT,
    SUBMISSIONS_PORT,
    imap_connection,
    tls_context,
)


class EhloRejectedError(smtplib.SMTPException):
    def __init__(self, code: int) -> None:
        super().__init__(f"EHLO answered {code}")


class UnexpectedPingReplyError(http.client.HTTPException):
    def __init__(self, status: int) -> None:
        super().__init__(f"unexpected reply {status}")


class VersionMarkersOnlyError(CaseUnsupportedError):
    def __init__(self, markers: list[str]) -> None:
        super().__init__(
            "DMS version unknown; only historical log markers, not bound to the running "
            f"container: {'; '.join(markers[:3])}"
        )


class WritingLockedError(CaseFailedError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"writing would be locked: {reason}")


class UnlockedDeclarationError(CaseFailedError):
    def __init__(self) -> None:
        super().__init__("a wrong version or digest declaration did not lock writing")


class VersionUnknownError(CaseUnsupportedError):
    def __init__(self, probes: list[str]) -> None:
        super().__init__(f"DMS version unknown. {'. '.join(probes)}")


_PROBE_TIMEOUT = 8.0
_MAX_LOG_BYTES = 2_000_000
# A release marker must name DMS itself; versions of Postfix or Dovecot say nothing about it.
_RELEASE = re.compile(rb"(?i)(?:welcome to docker-mailserver|DMS_RELEASE=)\s*v?(\d+\.\d+\.\d+)")


def _timeout(ctx: Context) -> float:
    return min(ctx.remaining(), _PROBE_TIMEOUT)


def _smtp(ctx: Context, port: int) -> str:
    options = {"local_hostname": HELO_NAME, "timeout": _timeout(ctx)}
    if port == SUBMISSIONS_PORT:
        client = smtplib.SMTP_SSL(ctx.dms_host, port, context=tls_context(ctx), **options)
    else:
        client = smtplib.SMTP(ctx.dms_host, port, **options)
    with client:
        code, hello = client.ehlo()
        if code != SMTP_OK:
            raise EhloRejectedError(code)
        if port == SUBMISSION_PORT:
            client.starttls(context=tls_context(ctx))
            client.ehlo()
        features = ",".join(sorted(client.esmtp_features))
    name = hello.decode(errors="replace").splitlines()[0][:60]
    return f"server name '{name}'; EHLO {features}"


def _imap(ctx: Context, port: int) -> str:
    if port == IMAP_PORT:
        with imap_connection(ctx) as client:
            capabilities = client.capability()[1][0].decode(errors="replace")
    else:
        with imaplib.IMAP4_SSL(ctx.dms_host, port, ssl_context=tls_context(ctx), timeout=_timeout(ctx)) as client:
            capabilities = client.capability()[1][0].decode(errors="replace")
    return f"CAPABILITY {capabilities[:200]}"


def _rspamd(ctx: Context, port: int) -> str:
    connection = http.client.HTTPConnection(ctx.dms_host, port, timeout=_timeout(ctx))
    try:
        connection.request("GET", "/ping")
        response = connection.getresponse()
        body = response.read(64).decode(errors="replace").strip()
    finally:
        connection.close()
    if response.status != http.HTTPStatus.OK or body != "pong":
        raise UnexpectedPingReplyError(response.status)
    return f"GET /ping answered '{body}'"


_SERVICES = (
    ("SMTP", SMTP_PORT, _smtp, True),
    ("Submission", SUBMISSION_PORT, _smtp, True),
    ("Submissions", SUBMISSIONS_PORT, _smtp, False),
    ("IMAP", IMAP_PORT, _imap, True),
    ("IMAPS", IMAPS_PORT, _imap, False),
    ("Rspamd controller", RSPAMD_PORT, _rspamd, False),
)


def detect_services(ctx: Context) -> Outcome:
    observations, missing = [], []
    for name, port, probe, required in _SERVICES:
        try:
            observations.append(f"{name} {port}: active, {probe(ctx, port)}")
        except (
            OSError,
            smtplib.SMTPException,
            imaplib.IMAP4.error,
            http.client.HTTPException,
        ) as error:
            observations.append(f"{name} {port}: Unknown ({type(error).__name__}: {error})")
            if required:
                missing.append(name)
    if missing:
        raise CaseFailedError("; ".join(observations))
    return Outcome(observations=tuple(observations))


def _log_markers(ctx: Context) -> tuple[list[str], int]:
    found, scanned = [], 0
    for path in sorted(ctx.log_dir.rglob("*")):
        # DMS owns the log volume; its symlinks must not lead the runner elsewhere.
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as handle:
                data = handle.read(_MAX_LOG_BYTES)
        except OSError:
            continue
        scanned += 1
        found.extend(f"{path.relative_to(ctx.log_dir)}: {match[1].decode()}" for match in _RELEASE.finditer(data))
    return found, scanned


# Declared release and its reviewed image digest; a pair not listed here locks writing (13.5).
SUPPORTED_RELEASES = {"17.0.0": "sha256:95c253916e477c3dcd5caadf182978489f40cfdb29d694ca2bc6a0b51915bbe2"}
# Plausibility only: stable markers every supported release shows; they do not pin a release.
_EXPECTED_IMAP = ("IMAP4rev1",)
_EXPECTED_SMTP = ("starttls", "size", "8bitmime")


def declaration_verdict(declared: str, digest: str, imap_caps: str, smtp_features: str) -> str | None:
    """Reason to lock writing, or None if declaration and probes agree."""
    if SUPPORTED_RELEASES.get(declared) != digest:
        return f"declared release/digest pair {declared} is not a reviewed combination"
    missing = [m for m in _EXPECTED_IMAP if m not in imap_caps] + [m for m in _EXPECTED_SMTP if m not in smtp_features]
    return f"behaviour probes miss {missing}" if missing else None


def detect_version(ctx: Context) -> Outcome:
    declared = ctx.dms_version
    digest = os.environ.get("GATE_DMS_DIGEST", "")
    smtp, imap = _smtp(ctx, SMTP_PORT), _imap(ctx, IMAP_PORT)
    lock = declaration_verdict(declared, digest, imap, smtp)
    if lock:
        raise WritingLockedError(lock)
    wrong = declaration_verdict("16.0.1", digest, imap, smtp)
    swapped = declaration_verdict(declared, "sha256:" + "0" * 64, imap, smtp)
    if not (wrong and swapped):
        raise UnlockedDeclarationError
    return Outcome(
        observations=(
            f"operator declaration {declared} with image digest {digest[:19]}... is a reviewed pair",
            "behaviour probes (SMTP EHLO, IMAP CAPABILITY) are plausible for it",
            "a wrong version or a wrong digest in the declaration locks writing",
        ),
        limitations=(
            (
                "residual risk: the probes show plausibility, not the release; a false declaration of a "
                "behaviourally similar image is not detected"
            ),
        ),
    )


CASES = (
    Case(
        operation="1",
        run=detect_version,
        interface="operator declaration (version, image digest) plus SMTP/IMAP behaviour probes",
        permissions="network access to DMS mail ports, read-only log volume",
        security_boundaries="no Docker socket; declaration without a matching reviewed digest locks writing",
        apply_behavior="read only",
        limitations=("the version is declared, not read from DMS; banners identify no release (13.5)",),
    ),
    Case(
        operation="2",
        run=detect_services,
        interface="protocol probes on 25, 587, 465, 143, 993 and 11334",
        permissions="network access to DMS service ports, no credentials",
        security_boundaries="internal network; TLS pinned to the certificate first presented",
        apply_behavior="read only",
        limitations=(
            "an unanswered port is Unknown, not disabled",
            "services without a network interface (for example ClamAV, Fail2ban) stay Unknown",
            "Rspamd is only enabled with GATE_ENABLE_RSPAMD=1",
        ),
    ),
)
